import frappe
from frappe.utils import add_months, get_first_day, getdate
from playwright.sync_api import expect

from india_compliance.gst_india.doctype.purchase_reconciliation_tool.test_purchase_reconciliation_tool import (
    create_gst_inward_supply,
)
from ui_tests.base import UITest

DOCTYPE = "GST Invoice Management System"
SUPPLIER_NAME = '12" Pipes <b>Traders</b>'
BILL_NO = "UI-<i>IMS</i>"


class TestGSTInvoiceManagementSystem(UITest):
    @classmethod
    def setup_class(cls):
        cls.bill_date = add_months(get_first_day(getdate()), -1)
        cls.inward_supply = create_gst_inward_supply(
            supplier_name=SUPPLIER_NAME,
            supplier_gstin="24AAACP4526D1Z1",
            bill_no=BILL_NO,
            bill_date=cls.bill_date,
            previous_ims_action="No Action",
            return_period_2b="",
            gen_date_2b=None,
        )
        frappe.db.commit()  # nosemgrep

    @classmethod
    def teardown_class(cls):
        frappe.delete_doc("GST Inward Supply", cls.inward_supply.name, force=True)
        frappe.db.commit()  # nosemgrep
        super().teardown_class()

    def test_names_and_bill_numbers_are_shown_as_typed(self):
        form = self.open_form(DOCTYPE, DOCTYPE)

        # one at a time: each one loads the options of the next
        for fieldname, value in {
            "company": self.inward_supply.company,
            "company_gstin": self.inward_supply.company_gstin,
            "period": self.bill_date.strftime("%m%Y"),
        }.items():
            self.page.evaluate("([field, value]) => cur_frm.set_value(field, value)", [fieldname, value])
            form.wait_for_load()

        form.click_button("Show Invoices")

        # invoices
        self.page.get_by_role("tab", name="Document View").click()
        row = self.page.locator(".dt-row:visible", has_text="Pipes")
        expect(row).to_contain_text(SUPPLIER_NAME)
        expect(row).to_contain_text(BILL_NO)

        # detail view
        row.locator(".btn.eye").click()
        dialog = form.get_modals().last
        expect(dialog).to_contain_text(SUPPLIER_NAME)
        expect(dialog.locator('td[data-label="bill_no"]').first).to_have_text(BILL_NO)
        assert not self.page_errors
