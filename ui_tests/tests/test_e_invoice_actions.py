from ui_tests.base import UITest
from ui_tests.utils import expect_red_button
from ui_tests.utils.e_invoice_e_waybill import (
    E_INVOICE_SETTINGS,
    change_gst_settings,
    create_sales_invoice_with_irn,
    delete_sales_invoice,
)


class TestEInvoiceActions(UITest):
    @classmethod
    def setup_class(cls):
        cls.previous_settings = change_gst_settings(E_INVOICE_SETTINGS)
        cls.invoice = create_sales_invoice_with_irn()

    @classmethod
    def teardown_class(cls):
        delete_sales_invoice(cls.invoice)
        change_gst_settings(cls.previous_settings)
        super().teardown_class()

    def test_cancel_irn_is_red(self):
        form = self.open_form("Sales Invoice", self.invoice.name)
        form.open_menu("e-Invoice").get_by_role("menuitem", name="Cancel", exact=True).click()

        dialog = form.get_dialog("Cancel e-Invoice")
        expect_red_button(dialog.get_by_role("button", name="Cancel IRN", exact=True))
