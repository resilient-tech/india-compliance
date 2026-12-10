import frappe
from frappe.utils import cint

from india_compliance.gst_india.doctype.gst_settings.gst_settings import AUTO_REFRESH_AUTHTOKEN_JOB


def execute():
    auto_renew_returns_login = cint(frappe.db.get_single_value("GST Settings", "enable_auto_reconciliation"))

    frappe.db.set_single_value("GST Settings", "auto_renew_returns_login", auto_renew_returns_login)
    frappe.db.set_value(
        "Scheduled Job Type",
        {"method": AUTO_REFRESH_AUTHTOKEN_JOB},
        "stopped",
        cint(not auto_renew_returns_login),
    )
