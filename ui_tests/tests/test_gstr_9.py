import re

import frappe
from playwright.sync_api import expect

from india_compliance.gst_india.doctype.gstr_9.gstr_9 import get_log_name
from india_compliance.gst_india.utils.gstr_9.test_gstr_9_books import (
    COMPANY,
    COMPANY_GSTIN,
    YEAR,
    make_fiscal_years,
)
from india_compliance.gst_india.utils.tests import create_purchase_invoice
from ui_tests.base import UITest
from ui_tests.pages.form_page import FormPage

# the year runs in a background job, month by month
GENERATE_SECONDS = 40

# hands the page a realtime message as if the server had sent it
FIRE_REALTIME = (
    """([event, message]) => frappe.realtime.socket.listeners(event).forEach((on) => on(message))"""
)


class TestGSTR9(UITest):
    @classmethod
    def setup_class(cls):
        make_fiscal_years()
        cls.delete_log()
        # 6B inputs, which 8B adds up too
        cls.purchase = create_purchase_invoice(
            posting_date="2024-06-10", set_posting_time=1, itc_claim_period="062024"
        )
        frappe.db.commit()  # nosemgrep

    @classmethod
    def teardown_class(cls):
        cls.purchase.reload()
        cls.purchase.cancel()
        frappe.delete_doc("Purchase Invoice", cls.purchase.name, force=True)
        cls.delete_log()
        super().teardown_class()

    @staticmethod
    def delete_log():
        frappe.delete_doc_if_exists("GST Return Log", get_log_name(COMPANY_GSTIN, YEAR), force=True)

    def test_summary_row_titles_its_documents_and_progress_follows_the_selection(self):
        form = FormPage(self.page, "GSTR-9")
        self.page.goto("/desk/gstr-9")
        form.wait_for_load()
        form.fill_fields({"company": COMPANY, "company_gstin": COMPANY_GSTIN, "year": YEAR})
        assert form.doc()["filter_by"] == "ITC Claim Period"

        form.click_button("Generate")
        self.wait_for_generated()

        # CI runs no socket.io server, so the page hears of the run's end from the test
        if not self.page.evaluate("() => frappe.realtime.socket.connected"):
            self.fire(
                "gstr9_generated",
                {"company_gstin": COMPANY_GSTIN, "year": YEAR, "filter_by": "ITC Claim Period"},
            )

        # 8B adds up the same rows as 6B: the title names the row clicked, not the first total that matches
        row_8b = self.page.locator(".dt-row", has=self.page.get_by_text(re.compile(r"^8B$")))
        row_8b.locator("a.description").click()
        expect(self.page.locator(".tab-title-text:visible")).to_have_text("8B: ITC as per 6(B)")

        # a run of another Filter By leaves the page alone; a run of the one shown locks Generate
        primary = form.page.locator(".page-container:visible .primary-action")
        message = {"company_gstin": COMPANY_GSTIN, "year": YEAR, "completed": 3}

        self.fire("gstr9_progress", {**message, "filter_by": "Posting Date"})
        expect(primary).to_have_text("Regenerate")
        expect(primary).to_be_enabled()

        self.fire("gstr9_progress", {**message, "filter_by": "ITC Claim Period"})
        expect(primary).to_have_text("Generating...")
        expect(primary).to_be_disabled()

    def wait_for_generated(self):
        log_name = get_log_name(COMPANY_GSTIN, YEAR)
        for _ in range(GENERATE_SECONDS * 2):
            if frappe.db.get_value("GST Return Log", log_name, "generation_status") == "Generated":
                return
            self.page.wait_for_timeout(500)

        raise AssertionError(f"{log_name} was not generated in {GENERATE_SECONDS} seconds")

    def fire(self, event, message):
        self.page.evaluate(FIRE_REALTIME, [event, message])
