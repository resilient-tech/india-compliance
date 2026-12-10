import base64
from datetime import datetime
from io import BytesIO
from typing import ClassVar

import frappe
import pyqrcode
from barcode import Code128
from barcode.writer import ImageWriter
from frappe import scrub
from frappe.utils import flt

from india_compliance.gst_india.constants.e_waybill import (
    DOCUMENT_TYPES,
    SUB_SUPPLY_TYPES,
    SUPPLY_TYPES,
    TRANSPORT_MODES,
    TRANSPORT_TYPES,
)
from india_compliance.gst_india.overrides.transaction import is_inter_state_supply
from india_compliance.gst_india.utils import as_ist, get_items

E_INVOICE_ITEM_FIELDS = {
    "SlNo": "Sr.",
    "PrdDesc": "Product Description",
    "HsnCd": "HSN Code",
    "Qty": "Qty",
    "Unit": "UOM",
    "UnitPrice": "Rate",
    "Discount": "Discount",
    "AssAmt": "Taxable Amount",
    "GstRt": "Tax Rate",
    "CesRt": "Cess Rate",
    "TotItemVal": "Total",
}

E_INVOICE_AMOUNT_FIELDS = {
    "AssVal": "Taxable Value",
    "CgstVal": "CGST",
    "SgstVal": "SGST",
    "IgstVal": "IGST",
    "CesVal": "CESS",
    "Discount": "Discount",
    "OthChrg": "Other Charges",
    "RndOffAmt": "Round Off",
    "TotInvVal": "Total Value",
}


def add_spacing(string, interval):
    """
    Add spaces to string at specified intervals
    (https://stackoverflow.com/a/65979478/4767738)
    """

    string = str(string)
    return " ".join(string[i : i + interval] for i in range(0, len(string), interval))


def get_supply_type(code):
    return SUPPLY_TYPES[code]


def get_sub_supply_type(code):
    code = int(code)

    for sub_supply_type, _code in SUB_SUPPLY_TYPES.items():
        if _code == code:
            return sub_supply_type


def get_transport_mode(code):
    code = int(code)

    for transport_mode, _code in TRANSPORT_MODES.items():
        if _code == code:
            return transport_mode


def get_transport_type(code):
    return TRANSPORT_TYPES[int(code)]


def get_e_waybill_document_type(short_document_type):
    for full_document_type, document_type in DOCUMENT_TYPES.items():
        if short_document_type == document_type:
            return full_document_type


def get_e_waybill_qr_code(e_waybill, gstin, ewaybill_date):
    return get_qr_code(_get_e_waybill_qr_text(e_waybill, gstin, ewaybill_date))


def _get_e_waybill_qr_text(e_waybill, gstin, ewaybill_date):
    parsed = _parse_ewaybill_date(ewaybill_date)
    date_text = parsed.strftime("%d-%m-%Y %H:%M:%S") if parsed else str(ewaybill_date or "")
    return "/".join((str(e_waybill), gstin or "", date_text))


def _parse_ewaybill_date(value):
    """Portal dates are dd/mm/yyyy; parse day-first so 05/10 is Oct 5, not May 10 (#5386)."""
    if isinstance(value, datetime):
        return value

    if not value:
        return None

    for fmt in ("%d/%m/%Y %I:%M:%S %p", "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %I:%M %p", "%d/%m/%Y"):
        try:
            return datetime.strptime(str(value).strip(), fmt)
        except ValueError:
            continue

    return as_ist(value)


def get_qr_code(qr_text, scale=5):
    return pyqrcode.create(qr_text).png_as_base64_str(scale=scale, quiet_zone=1)


def get_ewaybill_barcode(ewaybill):
    stream = BytesIO()
    Code128(str(ewaybill), writer=ImageWriter()).write(
        stream,
        {
            "module_width": 0.5,
            "module_height": 16.0,
            "text_distance": 6,
            "font_size": 12,
        },
    )
    barcode_base64 = base64.b64encode(stream.getbuffer()).decode()
    stream.close()

    return barcode_base64


def get_non_zero_fields(data, fields):
    """Returns a list of fields with non-zero values"""

    if isinstance(data, dict):
        data = [data]

    non_zero_fields = set()

    for row in data:
        for field in fields:
            if field not in non_zero_fields and row.get(field, 0) != 0:
                non_zero_fields.add(field)

    return non_zero_fields


def get_fields_to_display(data, field_map, mandatory_fields=None):
    fields_to_display = get_non_zero_fields(data, field_map)
    if mandatory_fields:
        fields_to_display.update(mandatory_fields)

    return {field: label for field, label in field_map.items() if field in fields_to_display}


def get_e_invoice_item_fields(data):
    return get_fields_to_display(data, E_INVOICE_ITEM_FIELDS, {"GstRt"})


def get_e_invoice_amount_fields(data, doc):
    mandatory_fields = set()
    if is_inter_state_supply(doc):
        mandatory_fields.add("IgstVal")
    else:
        mandatory_fields.update(("CgstVal", "SgstVal"))

    return get_fields_to_display(data, E_INVOICE_AMOUNT_FIELDS, mandatory_fields)


def get_gst_breakup(doc):
    return GSTBreakup(doc).get()


class GSTBreakup:
    """
    Returns GST breakup data for the given document
    Output could contain HSN/SAC wise breakup or Item wise breakup as per the GST Settings

    example output:
    [
        {
            "HSN/SAC": "1234",
            "Taxable Amount": 1000,
            "CGST": {
                "tax_rate": 9,
                "tax_amount": 90
            },
            "SGST": {
                "tax_rate": 9,
                "tax_amount": 90
            }
        }
    ]
    """

    CESS_HEADERS: ClassVar[list[str]] = ["CESS", "CESS Non Advol"]

    def __init__(self, doc):
        self.doc = doc
        self.tax_headers = ["IGST"] if is_inter_state_supply(doc) else ["CGST", "SGST"]
        self.precision = doc.precision("tax_amount", "taxes")

        if self.has_non_zero_cess():
            self.tax_headers += self.CESS_HEADERS

        self.needs_hsn_wise_breakup = self.is_hsn_wise_breakup_needed()
        self.tax_fields = {
            tax_type: (f"{scrub(tax_type)}_rate", f"{scrub(tax_type)}_amount")
            for tax_type in self.tax_headers
        }

    @property
    def _items(self):
        return get_items(self.doc)

    def get(self):
        self.gst_breakup_data = {}

        for item in self._items:
            gst_breakup_row = self.get_default_item_tax_row(item)
            gst_breakup_row["Taxable Amount"] += flt(item.taxable_value, self.precision)

            for tax_type, (rate_field, amount_field) in self.tax_fields.items():
                if tax_type not in gst_breakup_row:
                    gst_breakup_row[tax_type] = {"tax_rate": flt(item.get(rate_field, 0)), "tax_amount": 0}

                gst_breakup_row[tax_type]["tax_amount"] += flt(item.get(amount_field, 0), self.precision)

        return list(self.gst_breakup_data.values())

    def has_non_zero_cess(self):
        if not self._items:
            return False

        cess_amount_fields = [f"{scrub(tax_type)}_amount" for tax_type in self.CESS_HEADERS]

        return any(any(getattr(item, field, 0) != 0 for field in cess_amount_fields) for item in self._items)

    def get_default_item_tax_row(self, item):
        if self.needs_hsn_wise_breakup:
            hsn_code = item.gst_hsn_code
            tax_rates = [item.cgst_rate, item.sgst_rate, item.igst_rate]
            tax_rate = next((rate for rate in tax_rates if rate != 0), 0)

            return self.gst_breakup_data.setdefault(
                (hsn_code, tax_rate), {"HSN/SAC": hsn_code, "Taxable Amount": 0}
            )

        else:
            item_code = item.item_code or item.item_name
            return self.gst_breakup_data.setdefault(item_code, {"Item": item_code, "Taxable Amount": 0})

    def is_hsn_wise_breakup_needed(self):
        if not frappe.get_meta(self.doc.doctype + " Item").has_field("gst_hsn_code"):
            return False

        if not frappe.get_cached_value("GST Settings", None, "hsn_wise_tax_breakup"):
            return False

        return True
