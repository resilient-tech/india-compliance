# Copyright (c) 2025, Resilient Tech and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.query_builder.functions import Coalesce, NullIf

AMOUNT_FIELDS = (
    "taxable_value",
    "cgst_amount",
    "sgst_amount",
    "igst_amount",
    "cess_amount",
)

VOUCHER_TYPE_MAP = {
    "Sales Invoice": {
        "doctypes": ("Sales Invoice",),
        "gstin_field": "billing_address_gstin",
        "is_reverse_charge": 0,
    },
    "Purchase Invoice": {
        "doctypes": ("Purchase Invoice", "Bill of Entry"),
        "gstin_field": "supplier_gstin",
        "is_reverse_charge": 0,
    },
    "Purchase Reverse Charge": {
        "doctypes": ("Purchase Invoice",),
        "gstin_field": "supplier_gstin",
        "is_reverse_charge": 1,
    },
    "Sales Reverse Charge": {
        "doctypes": ("Sales Invoice",),
        "gstin_field": "billing_address_gstin",
        "is_reverse_charge": 1,
    },
}


def execute(filters: dict | None = None):
    filters = frappe._dict(filters or {})
    filters.from_date, filters.to_date = filters.date_range

    columns = get_columns(filters)
    data = get_data(filters)

    return columns, data


def get_columns(filters):
    company_currency = frappe.get_cached_value("Company", filters.get("company"), "default_currency")

    return [
        {
            "label": _("Description"),
            "fieldname": "description",
            "fieldtype": "Data",
            "width": 250,
        },
        {
            "fieldname": "taxable_value",
            "label": _("Taxable Value"),
            "fieldtype": "Currency",
            "options": company_currency,
            "width": 170,
        },
        {
            "fieldname": "cgst_amount",
            "label": _("CGST Amount"),
            "fieldtype": "Currency",
            "options": company_currency,
            "width": 170,
        },
        {
            "fieldname": "sgst_amount",
            "label": _("SGST Amount"),
            "fieldtype": "Currency",
            "options": company_currency,
            "width": 170,
        },
        {
            "fieldname": "igst_amount",
            "label": _("IGST Amount"),
            "fieldtype": "Currency",
            "options": company_currency,
            "width": 170,
        },
        {
            "fieldname": "cess_amount",
            "label": _("CESS Amount"),
            "fieldtype": "Currency",
            "options": company_currency,
            "width": 170,
        },
    ]


def get_data(filters):
    filters.update(VOUCHER_TYPE_MAP.get(filters.voucher_type))
    data = []

    for doctype in filters.doctypes:
        data.extend(get_doctype_wise_data(filters, doctype))

    return process_data(data)


def process_data(data):
    invoice_wise_data = {}

    for invoice in data:
        # Determine the key field
        key_field = "tax_rate" if invoice.get("gst_treatment") == "Taxable" else "gst_treatment"
        key_value = invoice.get(key_field)

        if key_value not in invoice_wise_data:
            invoice_wise_data[key_value] = invoice
        else:
            for field in AMOUNT_FIELDS:
                invoice_wise_data[key_value][field] += invoice[field]

        # Set description based on key field
        invoice_wise_data[key_value]["description"] = (
            f"{key_value} %" if key_field == "tax_rate" else key_value
        )

    # tax rates first, then Nil-Rated, Exempted etc. in the order of the GST Treatment dropdown
    treatments = frappe.get_meta("Sales Invoice Item").get_field("gst_treatment").options.split("\n")
    rates = sorted(key for key in invoice_wise_data if key not in treatments)
    other_treatments = [key for key in treatments if key in invoice_wise_data]

    return [invoice_wise_data[key] for key in (*rates, *other_treatments)]


def get_doctype_wise_data(filters, doctype):
    doc = frappe.qb.DocType(doctype)
    doc_item = frappe.qb.DocType(f"{doctype} Item")

    query = (
        frappe.qb.from_(doc)
        .join(doc_item)
        .on(doc.name == doc_item.parent)
        .select(
            doc_item.taxable_value.as_("taxable_value"),
            doc_item.cgst_amount.as_("cgst_amount"),
            doc_item.sgst_amount.as_("sgst_amount"),
            doc_item.igst_amount.as_("igst_amount"),
            (doc_item.cess_amount + doc_item.cess_non_advol_amount).as_("cess_amount"),
            # invoices older than the app can have no GST Treatment
            Coalesce(NullIf(doc_item.gst_treatment, ""), "Taxable").as_("gst_treatment"),
            (doc_item.igst_rate + doc_item.cgst_rate + doc_item.sgst_rate).as_("tax_rate"),
        )
        .where(
            (doc.docstatus == 1)
            & (doc.posting_date[filters.from_date : filters.to_date])
            & (doc.company == filters.company)
        )
    )

    if doctype != "Bill of Entry":
        query = query.where(
            (doc.is_reverse_charge == filters.is_reverse_charge) & (doc.is_out_of_scope_of_gst == 0)
        )

    if doctype == "Purchase Invoice":
        # counted from its Bill of Entry
        query = query.where(doc.is_boe_applicable == 0)

    if filters.get("company_gstin"):
        query = query.where(doc.company_gstin == filters.company_gstin)

    return query.run(as_dict=True)
