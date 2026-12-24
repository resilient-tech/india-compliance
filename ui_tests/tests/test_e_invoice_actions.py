import json

import frappe
from playwright.sync_api import Request, expect

from india_compliance.gst_india.utils.tests import create_sales_invoice
from ui_tests.base import UITest
from ui_tests.utils import expect_red_button
from ui_tests.utils.e_invoice_e_waybill import (
    E_INVOICE_SETTINGS,
    change_gst_settings,
    create_sales_invoice_with_irn,
    delete_sales_invoice,
)

API_METHOD = "**/api/method/india_compliance.gst_india.utils."
GST_PORTAL_METHOD = "e_invoice.handle_duplicate_irn_using_taxpayer_api"


class TestEInvoiceActions(UITest):
    @classmethod
    def setup_class(cls):
        cls.previous_settings = change_gst_settings(E_INVOICE_SETTINGS)
        cls.invoice = create_sales_invoice_with_irn()
        cls.invoice_without_irn = create_sales_invoice(is_in_state=True)
        frappe.db.commit()  # nosemgrep

    @classmethod
    def teardown_class(cls):
        delete_sales_invoice(cls.invoice)
        delete_sales_invoice(cls.invoice_without_irn)
        change_gst_settings(cls.previous_settings)
        super().teardown_class()

    def test_cancel_irn_is_red(self):
        form = self.open_form("Sales Invoice", self.invoice.name)
        form.open_menu("e-Invoice").get_by_role("menuitem", name="Cancel", exact=True).click()

        dialog = form.get_dialog("Cancel e-Invoice")
        expect_red_button(dialog.get_by_role("button", name="Cancel IRN", exact=True))

    def test_old_duplicate_irn_is_fetched_after_otp(self):
        invoice = self.invoice_without_irn
        irn_data = {"Irn": "a" * 64}
        requests: list[Request] = []

        def reply_from_gst_portal(route):
            requests.append(route.request)
            otp_requested = {"error_type": "otp_requested", "gstin": invoice.company_gstin}
            route.fulfill(json={"message": otp_requested if len(requests) == 1 else None})

        # the portals can't be reached from a test, so answer for them
        self.stub_method(
            "e_invoice.generate_e_invoice",
            {
                "error_code": "2283",
                "irn_data": irn_data,
                "docname": invoice.name,
                "doctype": invoice.doctype,
            },
        )
        self.stub_method("gstr_utils.authenticate_otp", {})
        self.page.route(API_METHOD + GST_PORTAL_METHOD, reply_from_gst_portal)

        # generate
        form = self.open_form(invoice.doctype, invoice.name)
        form.open_menu("e-Invoice").get_by_role("menuitem", name="Generate", exact=True).click()

        # otp
        dialog = form.get_dialog("Enter OTP")
        form.set_field(dialog, "otp", "123456")
        with self.page.expect_request(API_METHOD + GST_PORTAL_METHOD):
            dialog.get_by_role("button", name="Submit", exact=True).click()
        expect(dialog).to_be_hidden()

        # asked again with the same invoice
        assert len(requests) == 2
        for request in requests:
            args = request.post_data_json
            assert (args["doctype"], args["docname"]) == (invoice.doctype, invoice.name)
            assert json.loads(args["irn_data"]) == irn_data

        # the stub hides a wrong name
        frappe.is_whitelisted(frappe.get_attr(f"india_compliance.gst_india.utils.{GST_PORTAL_METHOD}"))

    def stub_method(self, method: str, message) -> None:
        self.page.route(API_METHOD + method, lambda route: route.fulfill(json={"message": message}))
