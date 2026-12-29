import frappe
import pytest
from playwright.sync_api import expect

from ui_tests.base import UITest
from ui_tests.utils.transaction import verify_autofilled_values, verify_taxes_table

SEZ_ADDRESS = "_Test Registered Customer-Billing-1"
REGULAR_ADDRESS = "_Test Registered Customer-Billing"


class TestSalesInvoice(UITest):
    @pytest.fixture
    def overseas_transactions(self):
        enabled = frappe.db.get_single_value("GST Settings", "enable_overseas_transactions")
        frappe.db.set_single_value("GST Settings", "enable_overseas_transactions", 1)
        frappe.db.commit()  # nosemgrep

        yield

        frappe.db.set_single_value("GST Settings", "enable_overseas_transactions", enabled)
        frappe.db.commit()  # nosemgrep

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
        expect(export_with_gst).to_be_hidden()
        verify_autofilled_values(form, {"is_export_with_gst": 1})
        verify_taxes_table(form, [{"account_head": f"Output Tax IGST - {company.abbr}", "rate": 18}])

        # clearing it reopens the with / without payment choice
        form.fill_fields({"is_sez_non_authorised_supply": 0})
        expect(export_with_gst).to_be_visible()
        verify_autofilled_values(form, {"is_export_with_gst": 0})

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
