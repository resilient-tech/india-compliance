import re

import frappe
from playwright.sync_api import expect

from ui_tests.base import UITest
from ui_tests.pages.account_page import AccountPage

COMPANY = "_Test Indian Registered Company"
EMAIL = "someone@example.com"


class TestIndiaComplianceAccount(UITest):
    @classmethod
    def setup_class(cls):
        cls.gstin = frappe.db.get_value("Company", COMPANY, "gstin")

    def test_sign_up_moves_to_the_mail_sent_page_and_back(self):
        account = AccountPage(self.page)
        account.stub_gsp("auth/is_eligible_for_free_trial", True)
        account.stub_gsp("auth/signup", {"session": {"id": "ui-test-session", "email": EMAIL}})
        # keeps the session out of the site
        account.stub_method("set_auth_session", None)

        # sign up
        account.open_signed_out()
        email = self.page.get_by_placeholder("Email")
        gstin = self.page.get_by_placeholder("GSTIN")
        expect(gstin, "The account page did not show its sign-up form").to_be_visible()
        assert not self.page_errors, f"The account page had errors as it mounted: {self.page_errors}"

        email.fill(EMAIL)
        gstin.fill(self.gstin)
        self.page.get_by_role("button", name="Start Free Trial").click()

        # mail sent
        expect(self.page).to_have_url(re.compile(r"/india-compliance-account/mail-sent"))
        heading = self.page.get_by_role("heading", name="Verify your email")
        expect(
            heading, "The URL moved to mail-sent, but the page still shows the sign-up form"
        ).to_be_visible()
        expect(self.page.get_by_text(EMAIL)).to_be_visible()

        # change email
        self.page.get_by_role("button", name="Change Email").click()
        expect(self.page).to_have_url(re.compile(r"/india-compliance-account/authentication"))
        expect(gstin).to_be_visible()

    def test_user_can_log_out_when_the_key_was_replaced(self):
        account = AccountPage(self.page)
        account.stub_gsp(
            "account.get_subscription_details", "Forbidden", status=403, error={"type": "unauthorized"}
        )

        # error
        account.open_signed_in()
        expect(self.page.get_by_text("Your API key no longer works")).to_be_visible()
        # its button, not Escape: that does nothing while the message is still opening
        self.page.locator(".modal.show .btn-modal-close").first.click()

        # log out
        self.page.get_by_text("Logout", exact=True).click()
        self.page.get_by_role("button", name="Yes").click()
        expect(self.page).to_have_url(re.compile(r"/india-compliance-account/authentication"))
        expect(self.page.get_by_placeholder("Email")).to_be_visible()

    def test_sign_in_page_opens_when_the_key_is_not_the_main_one(self):
        account = AccountPage(self.page)
        account.stub_gsp("account.get_subscription_details", status=400, exc_type="InvalidAuthorizationToken")

        account.open_signed_in()
        expect(self.page).to_have_url(re.compile(r"/india-compliance-account/authentication"))
        expect(self.page.get_by_placeholder("Email")).to_be_visible()
