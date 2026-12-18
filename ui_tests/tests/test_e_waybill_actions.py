from playwright.sync_api import expect

from ui_tests.base import UITest
from ui_tests.utils import expect_red_button
from ui_tests.utils.e_invoice_e_waybill import (
    E_WAYBILL_SETTINGS,
    change_gst_settings,
    create_sales_invoice_with_e_waybill,
    delete_sales_invoice,
)


class TestEWaybillActions(UITest):
    @classmethod
    def setup_class(cls):
        cls.previous_settings = change_gst_settings(E_WAYBILL_SETTINGS)
        # the portal extends validity only from 8 hours before it ends, and cancels within 24 hours
        cls.invoice = create_sales_invoice_with_e_waybill(valid_for_hours=24)

    @classmethod
    def teardown_class(cls):
        delete_sales_invoice(cls.invoice)
        change_gst_settings(cls.previous_settings)
        super().teardown_class()

    def test_cancel_is_red(self):
        form = self.open_form("Sales Invoice", self.invoice.name)

        # menu
        menu = form.open_menu("e-Waybill")
        cancel = menu.get_by_role("menuitem", name="Cancel", exact=True)
        expect(cancel).to_have_attribute("data-theme", "red")
        # a divider sets the cancel actions apart from the rest
        expect(menu.get_by_role("group").last.get_by_role("menuitem")).to_have_text(
            ["Cancel", "Mark as Cancelled"]
        )

        # dialog
        cancel.click()
        dialog = form.get_dialog("Cancel e-Waybill")
        expect_red_button(dialog.get_by_role("button", name="Cancel", exact=True))

    def test_extend_validity_waits_for_the_portal_window(self):
        form = self.open_form("Sales Invoice", self.invoice.name)
        form.open_menu("e-Waybill").get_by_role("menuitem", name="Extend Validity").click()

        dialog = form.get_dialog("Extend Validity")
        expect(dialog.get_by_role("button", name="Extend", exact=True)).to_be_disabled()
        expect(dialog.get_by_role("button", name="Schedule", exact=True)).to_be_enabled()
