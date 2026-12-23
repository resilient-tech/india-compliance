import frappe
from frappe.tests import IntegrationTestCase

from india_compliance.gst_india.utils.tests import (
    create_purchase_invoice,
    create_sales_invoice,
)
from india_compliance.install import run_post_install_patches


class TestPostInstallPatchQueries(IntegrationTestCase):
    def test_install_marks_old_invoices_out_of_scope(self):
        """Opening and same GSTIN invoices older than the app stay out of the returns."""
        opening = create_sales_invoice(is_in_state=1)
        same_gstin = create_purchase_invoice(is_in_state=1)
        regular = create_sales_invoice(is_in_state=1)

        # as stored before the app was installed
        frappe.db.set_value(
            "Sales Invoice",
            opening.name,
            {"is_opening": "Yes", "is_out_of_scope_of_gst": 0, "out_of_scope_reason": ""},
        )
        frappe.db.set_value("Purchase Invoice", same_gstin.name, "supplier_gstin", same_gstin.company_gstin)

        # patches commit between batches
        frappe.db._disable_transaction_control += 1
        try:
            run_post_install_patches()
        finally:
            frappe.db._disable_transaction_control -= 1

        for invoice, expected in (
            (opening, (1, "Opening Entry")),
            (same_gstin, (1, "Same GSTIN")),
            (regular, (0, "")),
        ):
            is_out_of_scope, reason = frappe.db.get_value(
                invoice.doctype, invoice.name, ["is_out_of_scope_of_gst", "out_of_scope_reason"]
            )
            self.assertEqual((is_out_of_scope, reason or ""), expected)
