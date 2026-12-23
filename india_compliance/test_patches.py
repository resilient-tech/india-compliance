import frappe
from frappe.modules.patch_handler import get_patches_from_app
from frappe.tests import IntegrationTestCase

from india_compliance.gst_india.utils.tests import (
    create_purchase_invoice,
    create_sales_invoice,
)
from india_compliance.install import POST_INSTALL_PATCHES, run_post_install_patches


class TestPatches(IntegrationTestCase):
    def test_post_install_patch_exists(self):
        for patch in POST_INSTALL_PATCHES:
            self.assertTrue(frappe.get_attr(f"india_compliance.patches.post_install.{patch}.execute"))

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

    def test_patches_exists(self):
        patches = get_patches_from_app("india_compliance")

        for patch in patches:
            if patch.startswith("execute:"):
                import_path = patch.split("execute:")[1]

                if not import_path.startswith("from"):
                    continue

                components = import_path.split("from")[1].split()
                module = components[0]
                function_name = components[2].replace(";", "").replace(",", "")
                patch_path = module + "." + function_name
            else:
                patch_path = f"{patch.split(maxsplit=1)[0]}.execute"

            frappe.get_attr(patch_path)
