import frappe
from frappe.utils import cint


def execute():
    frappe.db.set_single_value(
        "GST Settings",
        "keep_gst_login_till_api_access_ends",
        cint(frappe.db.get_single_value("GST Settings", "enable_auto_reconciliation")),
    )
