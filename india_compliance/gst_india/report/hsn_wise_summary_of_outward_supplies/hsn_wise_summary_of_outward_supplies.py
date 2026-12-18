# Copyright (c) 2016, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt


import json

import frappe
from frappe import _
from frappe.utils import flt, getdate

from india_compliance.gst_india.constants import SERVICE_HSN_PREFIX
from india_compliance.gst_india.utils import get_company_gstin_number
from india_compliance.gst_india.utils.gstr_1 import (
    SubCategory,
    truncate_hsn_description,
)
from india_compliance.gst_india.utils.gstr_1.gstr_1_data import GSTR1Invoices


def execute(filters=None):
    if not filters:
        filters = {}

    validate_filters(filters)
    set_bifurcate_hsn(filters)

    columns = get_columns(filters)
    data = get_hsn_data(filters)

    return columns, data


def validate_filters(filters):
    from_date, to_date = filters.get("from_date"), filters.get("to_date")

    if from_date and to_date and getdate(to_date) < getdate(from_date):
        frappe.throw(_("To Date cannot be less than From Date"))

    filters["company_gstin"] = get_company_gstin_number(
        filters["company"], gstin=filters.get("company_gstin")
    )


def set_bifurcate_hsn(filters):
    # the desk does not send an unticked box; split by period then, as GSTR-1 does
    if filters.get("bifurcate_hsn") is None:
        filters["bifurcate_hsn"] = GSTR1Invoices(filters).is_hsn_bifurcation_needed()


def get_columns(filters):
    company_currency = frappe.get_cached_value("Company", filters.get("company"), "default_currency")

    columns = [
        {
            "fieldname": "hsn_code",
            "label": _("HSN"),
            "fieldtype": "Link",
            "options": "GST HSN Code",
            "width": 100,
        },
        {
            "fieldname": "description",
            "label": _("Description"),
            "fieldtype": "Data",
            "width": 300,
        },
        {
            "fieldname": "uom",
            "label": _("UQC"),
            "fieldtype": "Data",
            "width": 100,
        },
        {
            "fieldname": "quantity",
            "label": _("Total Quantity"),
            "fieldtype": "Float",
            "width": 90,
        },
        {
            "fieldname": "document_value",
            "label": _("Total Value"),
            "fieldtype": "Currency",
            "options": company_currency,
            "width": 120,
        },
        {
            "fieldname": "tax_rate",
            "label": _("Rate"),
            "fieldtype": "Data",
            "width": 120,
        },
        {
            "fieldname": "total_taxable_value",
            "label": _("Taxable Value"),
            "fieldtype": "Currency",
            "options": company_currency,
            "width": 170,
        },
        {
            "fieldname": "total_igst_amount",
            "label": _("Integrated Tax Amount"),
            "fieldtype": "Currency",
            "options": company_currency,
            "width": 170,
        },
        {
            "fieldname": "total_cgst_amount",
            "label": _("Central Tax Amount"),
            "fieldtype": "Currency",
            "options": company_currency,
            "width": 170,
        },
        {
            "fieldname": "total_sgst_amount",
            "label": _("State/UT Tax Amount"),
            "fieldtype": "Currency",
            "options": company_currency,
            "width": 170,
        },
        {
            "fieldname": "total_cess_amount",
            "label": _("Cess Amount"),
            "fieldtype": "Currency",
            "options": company_currency,
            "width": 170,
        },
        {
            "fieldname": "invoice_type",
            "label": _("Invoice Type"),
            "fieldtype": "Data",
            "width": 120,
            "hidden": not filters.get("bifurcate_hsn"),
        },
    ]

    return columns


def get_hsn_data(filters):
    gstr1_invoices = GSTR1Invoices(filters)
    invoices = gstr1_invoices.get_invoices_for_item_wise_summary()

    # filtered after rounding, which is shared across an invoice's items, so totals match the full report
    if hsn_code := filters.get("gst_hsn_code"):
        invoices = [invoice for invoice in invoices if invoice.gst_hsn_code == hsn_code]

    gstr1_invoices.process_invoices(invoices, filters.get("bifurcate_hsn"))

    return process_hsn_data(invoices)


def process_hsn_data(invoices):
    # TODO: This import should be moved to the top of the file once GSTR-1 Report is discontinued.
    from india_compliance.gst_india.utils.gstr_1.gstr_1_json_map import GSTR1BooksData

    precision_fields = (
        "quantity",
        "document_value",
        "tax_rate",
        "total_taxable_value",
        "total_igst_amount",
        "total_cgst_amount",
        "total_sgst_amount",
        "total_cess_amount",
    )

    hsn_summary = GSTR1BooksData({}).prepare_hsn_data(invoices)

    hsn_data = []
    for hsn_key in hsn_summary.values():
        hsn_data.extend(list(hsn_key.values()))

    return [
        {
            **row,
            "uom": map_uom(row["uom"], row),
            "invoice_type": row["document_type"].split("-")[-1].strip(),
            **{field: flt(row[field], 2) for field in precision_fields},
        }
        for row in hsn_data
    ]


@frappe.whitelist()
def get_json(filters: str, report_name: str, data: str):
    frappe.has_permission("Sales Invoice", throw=True)

    filters = json.loads(filters)
    report_data = json.loads(data)
    gstin = get_company_gstin_number(filters["company"], gstin=filters.get("company_gstin"))

    if not filters.get("from_date") or not filters.get("to_date"):
        frappe.throw(_("Please enter From Date and To Date to generate JSON"))

    if filters.get("gst_hsn_code"):
        frappe.throw(_("Clear the HSN/SAC filter to generate JSON. GSTR-1 needs the summary of every HSN."))

    set_bifurcate_hsn(filters)

    date = getdate(filters["to_date"])
    fp = f"{date.month:02d}{date.year}"

    gst_json = {"version": "GST3.1.2", "hash": "hash", "gstin": gstin, "fp": fp}

    gst_json["hsn"] = get_hsn_wise_json_data(report_data, filters)

    return {
        "filename": frappe.scrub(report_name) + ".json",
        "data": gst_json,
    }


def get_hsn_wise_json_data(report_data, filters):
    hsn_b2b = []
    hsn_b2c = []
    hsn_data = []

    for count, hsn in enumerate(report_data, start=1):
        if hsn.get("hsn_code") == "Total":
            continue

        if not hsn.get("hsn_code"):
            frappe.throw(
                _(
                    "GST HSN Code is missing in one or more invoices. Please ensure all invoices include the HSN Code, as it is Mandatory for filing GSTR-1."
                )
            )

        row = {
            "num": count,
            "hsn_sc": hsn.get("hsn_code"),
            "uqc": hsn.get("uom"),
            "qty": hsn.get("quantity"),
            "rt": hsn.get("tax_rate"),
            "txval": hsn.get("total_taxable_value"),
            "iamt": 0.0,
            "camt": 0.0,
            "samt": 0.0,
            "csamt": 0.0,
        }

        if hsn_description := hsn.get("description"):
            row["desc"] = truncate_hsn_description(hsn_description)

        row["iamt"] += hsn.get("total_igst_amount")
        row["camt"] += hsn.get("total_cgst_amount")
        row["samt"] += hsn.get("total_sgst_amount")
        row["csamt"] += hsn.get("total_cess_amount")

        # Bifurcate by B2B and B2C only if the filter is set
        if not filters.get("bifurcate_hsn"):
            hsn_data.append(row)
            continue

        if hsn["document_type"] == SubCategory.HSN_B2B.value:
            hsn_b2b.append(row)
        else:
            hsn_b2c.append(row)

    if filters.get("bifurcate_hsn"):
        return {
            "hsn_b2b": hsn_b2b,
            "hsn_b2c": hsn_b2c,
        }

    return {"data": hsn_data}


def map_uom(uom, data=None):
    uom = uom.upper()

    if "-" in uom:
        if data and (hsn_code := data.get("hsn_code") or "") and hsn_code.startswith(SERVICE_HSN_PREFIX):
            return "NA"

        return uom.split("-")[0]

    return uom
