import frappe
from frappe.utils import cint


def execute():
    frappe.db.set_single_value(
        "GST Settings",
        "auto_renew_returns_login",
        cint(frappe.db.get_single_value("GST Settings", "enable_auto_reconciliation")),
    )
