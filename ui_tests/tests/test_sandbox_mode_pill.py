import re

import frappe
from playwright.sync_api import expect

from india_compliance.gst_india.utils.tests import create_sales_invoice
from ui_tests.base import UITest

PILL_TEXT = "GST APIs in Sandbox Mode"
SIDEBAR = ".page-container:visible .form-sidebar"

# Sales Invoice shows the pill only with e-Waybill or e-Invoice on
SANDBOX_SETTINGS = {"sandbox_mode": 1, "enable_e_waybill": 1}


class TestSandboxModePill(UITest):
    @classmethod
    def setup_class(cls):
        settings = frappe.get_single("GST Settings")
        cls.original_settings = {field: settings.get(field) for field in SANDBOX_SETTINGS}

        # Frappe hides the form sidebar until the document is saved
        cls.invoice = create_sales_invoice(do_not_submit=True)
        # UITest deletes it after the last test
        cls.saved_docs = [("Sales Invoice", cls.invoice.name)]
        frappe.db.commit()  # nosemgrep

    @classmethod
    def teardown_class(cls):
        set_gst_settings(cls.original_settings)
        super().teardown_class()

    def test_sales_invoice_shows_the_pill_that_leads_to_gst_settings(self):
        set_gst_settings(SANDBOX_SETTINGS)
        self.open_form("Sales Invoice", self.invoice.name)

        pill = self.page.locator(SIDEBAR).get_by_role("link", name=PILL_TEXT)
        expect(
            pill, f"No '{PILL_TEXT}' pill in the form sidebar; has Frappe changed the sidebar markup?"
        ).to_be_visible()
        assert not self.page_errors, f"The Sales Invoice form had errors as it loaded: {self.page_errors}"

        pill.click()
        expect(self.page).to_have_url(re.compile(r"/gst-settings"))
        expect(self.page.locator(".page-container:visible .page-title")).to_contain_text("GST Settings")

    def test_sales_invoice_has_no_pill_outside_sandbox_mode(self):
        set_gst_settings({**SANDBOX_SETTINGS, "sandbox_mode": 0})
        self.open_form("Sales Invoice", self.invoice.name)

        sidebar = self.page.locator(SIDEBAR)
        expect(sidebar).to_be_visible()
        expect(sidebar.get_by_role("link", name=PILL_TEXT)).to_have_count(0)


def set_gst_settings(values: dict) -> None:
    settings = frappe.get_single("GST Settings")
    settings.update(values)
    settings.save()
    frappe.db.commit()  # nosemgrep
