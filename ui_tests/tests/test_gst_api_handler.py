import frappe
from playwright.sync_api import expect

from ui_tests.base import UITest

COMPANY = "_Test Indian Registered Company"
REQUEST_OTP = "**/api/method/india_compliance.gst_india.utils.gstr_utils.request_otp"


class TestGSTAPIHandler(UITest):
    @classmethod
    def setup_class(cls):
        cls.gstin = frappe.db.get_value("Company", COMPANY, "gstin")

    def test_resend_otp_works_once(self):
        desk = self.open_desk()
        # the site asks the portal to send the OTP again; answer for it here
        self.page.route(REQUEST_OTP, lambda route: route.fulfill(json={"message": None}))

        # what a taxpayer API call does when the portal asks for an OTP
        self.page.evaluate("(gstin) => { india_compliance.authenticate_otp(gstin); }", self.gstin)

        resend = desk.get_dialog("Enter OTP").get_by_role("button", name="Resend OTP", exact=True)
        resend.click()
        expect(resend).to_be_disabled()
