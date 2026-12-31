import frappe
import pytest
from playwright.sync_api import expect

from ui_tests.base import UITest
from ui_tests.pages.base_page import SAVE_METHOD
from ui_tests.utils.e_invoice_e_waybill import change_gst_settings
from ui_tests.utils.transaction import verify_autofilled_values, verify_taxes_table

SEZ_ADDRESS = "_Test Registered Customer-Billing-1"
REGULAR_ADDRESS = "_Test Registered Customer-Billing"
OUT_STATE_REGULAR_ADDRESS = "_Test Registered Customer-Billing-3"


class TestSalesInvoice(UITest):
    @pytest.fixture
    def overseas_transactions(self):
        previous = change_gst_settings({"enable_overseas_transactions": 1})
        yield
        change_gst_settings(previous)

    def test_sez_non_authorised_supply_pays_gst(self, overseas_transactions):
        company = frappe.get_doc("Company", "_Test Indian Registered Company")
        not_authorised = self.page.locator('.frappe-control[data-fieldname="is_sez_non_authorised_supply"]')
        export_with_gst = self.page.locator('.frappe-control[data-fieldname="is_export_with_gst"]')
        # the address sits on another tab
        set_address = "(address) => cur_frm.set_value('customer_address', address)"

        form = self.open_form("Sales Invoice")
        form.fill_fields({"company": company.name, "customer": "_Test Registered Customer"})
        self.page.evaluate(set_address, SEZ_ADDRESS)
        # the item row opens on Barcode in a Sales Invoice
        set_item_value = "([field, value]) => frappe.model.set_value('Sales Invoice Item', cur_frm.doc.items[0].name, field, value)"
        self.page.evaluate(set_item_value, ["item_code", "_Test Trading Goods 1"])
        verify_autofilled_values(form, {"gst_category": "SEZ"})
        self.page.evaluate(set_item_value, ["rate", 100])

        expect(not_authorised).to_be_visible()
        expect(export_with_gst).to_be_visible()

        # ticking it brings in GST
        form.fill_fields({"is_sez_non_authorised_supply": 1})
        verify_autofilled_values(form, {"is_export_with_gst": 1})
        # frappe draws a read-only tick this way
        expect(export_with_gst.locator("input.disabled-selected")).to_be_visible()
        verify_taxes_table(form, [{"account_head": f"Output Tax IGST - {company.abbr}", "rate": 18}])

        # clearing it unlocks the with / without payment choice
        form.fill_fields({"is_sez_non_authorised_supply": 0})
        expect(export_with_gst.locator("input:visible")).to_be_enabled()
        verify_autofilled_values(form, {"is_export_with_gst": 1})

        form.fill_fields({"is_sez_non_authorised_supply": 1})
        form.save()

        # a customer outside SEZ clears both
        self.page.evaluate(set_address, REGULAR_ADDRESS)
        verify_autofilled_values(
            form,
            {
                "gst_category": "Registered Regular",
                "is_sez_non_authorised_supply": 0,
                "is_export_with_gst": 0,
            },
        )
        expect(not_authorised).to_be_hidden()

        # after submit the ticks stay, so a corrected address can be saved
        self.page.evaluate(set_address, SEZ_ADDRESS)
        verify_autofilled_values(form, {"gst_category": "SEZ"})
        form.fill_fields({"is_sez_non_authorised_supply": 1})
        verify_taxes_table(form, [{"account_head": f"Output Tax IGST - {company.abbr}", "rate": 18}])
        form.save()
        form.submit()
        self.page.wait_for_function("() => cur_frm.doc.docstatus === 1")

        self.page.evaluate("() => cur_frm.reload_doc()")
        form.wait_for_load()
        self.page.evaluate(set_address, OUT_STATE_REGULAR_ADDRESS)
        verify_autofilled_values(form, {"gst_category": "Registered Regular"})
        with self.page.expect_response(lambda response: SAVE_METHOD in response.url) as updated:
            form.control_button("Update").click()

        assert updated.value.status == 200, updated.value.text()
