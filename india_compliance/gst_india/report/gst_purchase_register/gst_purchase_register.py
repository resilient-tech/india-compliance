# Copyright (c) 2013, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

from erpnext.accounts.report.purchase_register.purchase_register import _execute
from frappe import _


<<<<<<< HEAD
def execute(filters=None):
    return _execute(filters, get_additional_table_columns())
=======
AMOUNT_FIELDS_MAP = {
    "4": {
        "igst_amount": 0,
        "cgst_amount": 0,
        "sgst_amount": 0,
        "total_cess_amount": 0,
    },
    "5": {
        "intra": 0,
        "inter": 0,
    },
}
>>>>>>> ef218dc (fix(gst): show cess in HSN-wise Summary of Inward Supplies)


def get_additional_table_columns():
    return [
        {
            "fieldtype": "Data",
            "label": _("Supplier GSTIN"),
            "fieldname": "supplier_gstin",
            "width": 120,
        },
        {
            "fieldtype": "Data",
            "label": _("Company GSTIN"),
            "fieldname": "company_gstin",
            "width": 120,
        },
        {
            "fieldtype": "Check",
            "label": _("Is Reverse Charge"),
            "fieldname": "is_reverse_charge",
            "width": 120,
        },
<<<<<<< HEAD
=======
        *get_tax_columns(),
    ]


def get_summary_columns(filters):
    company_currency = frappe.get_cached_value("Company", filters.get("company"), "default_currency")

    if filters.sub_section == "4":
        return [
            {
                "fieldname": "igst_amount",
                "label": _("Integrated Tax"),
                "fieldtype": "Currency",
                "options": company_currency,
                "width": 120,
            },
            {
                "fieldname": "cgst_amount",
                "label": _("Central Tax"),
                "fieldtype": "Currency",
                "options": company_currency,
                "width": 120,
            },
            {
                "fieldname": "sgst_amount",
                "label": _("State/UT Tax"),
                "fieldtype": "Currency",
                "options": company_currency,
                "width": 120,
            },
            {
                "fieldname": "total_cess_amount",
                "label": _("Cess Tax"),
                "fieldtype": "Currency",
                "options": company_currency,
                "width": 120,
            },
        ]

    else:
        return [
            {
                "fieldname": "inter",
                "label": _("Inter State"),
                "fieldtype": "Currency",
                "options": company_currency,
                "width": 120,
            },
            {
                "fieldname": "intra",
                "label": _("Intra State"),
                "fieldtype": "Currency",
                "options": company_currency,
                "width": 120,
            },
        ]


def get_invoice_wise_columns():
    return [
>>>>>>> ef218dc (fix(gst): show cess in HSN-wise Summary of Inward Supplies)
        {
            "fieldtype": "Data",
            "label": _("GST Category"),
            "fieldname": "gst_category",
            "width": 120,
        },
<<<<<<< HEAD
=======
        {
            "fieldname": "sgst_amount",
            "label": _("SGST Amount"),
            "fieldtype": "Currency",
            "width": 120,
        },
        {
            "fieldname": "igst_amount",
            "label": _("IGST Amount"),
            "fieldtype": "Currency",
            "width": 120,
        },
        {
            "fieldname": "total_cess_amount",
            "label": _("CESS Amount"),
            "fieldtype": "Currency",
            "width": 120,
        },
        {
            "fieldname": "total_tax",
            "label": _("Total Tax"),
            "fieldtype": "Currency",
            "width": 120,
        },
        {
            "fieldname": "total_amount",
            "label": _("Total Amount"),
            "fieldtype": "Currency",
            "width": 150,
        },
>>>>>>> ef218dc (fix(gst): show cess in HSN-wise Summary of Inward Supplies)
    ]
