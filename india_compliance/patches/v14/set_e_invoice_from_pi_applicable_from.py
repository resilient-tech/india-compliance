import frappe

from india_compliance.gst_india.doctype.gst_settings.gst_settings import (
    update_e_invoice_status,
)


def execute():
    settings = frappe.get_single("GST Settings")
    if not settings.enable_e_invoice or settings.e_invoice_from_pi_applicable_from:
        return

    settings.update_dependant_fields()
    frappe.db.set_single_value(
        "GST Settings",
        "e_invoice_from_pi_applicable_from",
        settings.e_invoice_from_pi_applicable_from,
    )
    update_e_invoice_status(doctypes=("Purchase Invoice",))
