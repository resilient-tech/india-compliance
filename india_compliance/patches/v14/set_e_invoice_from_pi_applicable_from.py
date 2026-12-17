import frappe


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
