import frappe
import time_machine
from frappe.core.doctype.file.utils import find_file_by_url
from frappe.tests import IntegrationTestCase

from india_compliance.gst_india.doctype.itc_reversal_and_reclaim.itc_reversal_and_reclaim import (
    generate_report,
    get_report,
    get_report_context,
)
from india_compliance.gst_india.utils.itc_reversal.engine import REVERSAL_REQUIRED
from india_compliance.gst_india.utils.tests import create_purchase_invoice, gstr_3b_filed_on_portal

COMPANY = "_Test Indian Registered Company"
USER = "itc-reversal-file@example.com"


class TestITCReversalAndReclaim(IntegrationTestCase):
    def tearDown(self):
        frappe.db.rollback()

    def test_report_is_saved_once_per_month(self):
        """A regenerated report adds a second file or keeps the old figures."""
        invoice = self.make_invoice()

        with time_machine.travel("2025-08-05", tick=False):
            self.assertEqual(self.generate("July")[REVERSAL_REQUIRED]["total"], 18)

            frappe.db.set_value("Purchase Invoice", invoice.name, "is_reverse_charge", 1)
            self.assertEqual(self.generate("July")[REVERSAL_REQUIRED]["total"], 0)

        data_key = get_report_context(COMPANY, self.gstin, "July", "2025").data_key
        self.assertEqual(
            frappe.db.count(
                "File", {"attached_to_doctype": ("is", "not set"), "attached_to_field": data_key}
            ),
            1,
        )

    def test_period_basis_is_applied_when_the_report_is_read(self):
        """Switching the ITC month basis needs a second report, or shows invoices of the other basis."""
        invoice = self.make_invoice()
        frappe.db.set_value("Purchase Invoice", invoice.name, "itc_claim_period", "092025")

        with time_machine.travel("2025-08-05", tick=False):
            self.assertEqual(self.generate("July")[REVERSAL_REQUIRED]["total"], 0)

            report = get_report(COMPANY, self.gstin, "July", "2025", "Posting Date")["data"]
            self.assertEqual(report["summary"][0]["total"], 18)

    def test_quarter_covers_its_three_months(self):
        """A quarterly filer's report covers only one month, or files under the wrong return period."""
        self.make_invoice()

        report = get_report_context(COMPANY, self.gstin, "Jul - Sep", "2025")
        self.assertEqual(
            (str(report.month_start), str(report.month_end), report.return_period),
            ("2025-07-01", "2025-09-30", "092025"),
        )

        with time_machine.travel("2025-10-05", tick=False):
            self.assertEqual(self.generate("Jul - Sep")[REVERSAL_REQUIRED]["total"], 18)

        with gstr_3b_filed_on_portal(self.gstin, "092025"):
            self.assertEqual(get_report(COMPANY, self.gstin, "Jul - Sep", "2025")["filing_status"], "Filed")

    def test_report_shows_the_filing_status(self):
        """A month whose GSTR-3B is filed shows as Not Filed."""
        self.make_invoice()
        self.assertEqual(get_report(COMPANY, self.gstin, "August", "2025")["filing_status"], "Not Filed")

        with gstr_3b_filed_on_portal(self.gstin, "082025"):
            self.assertEqual(get_report(COMPANY, self.gstin, "August", "2025")["filing_status"], "Filed")

    def test_report_context_rejects_invalid_input(self):
        """A report is built for a missing company, another company's GSTIN, or an unknown month or year."""
        self.make_invoice()

        with self.assertRaisesRegex(frappe.ValidationError, "Company is required"):
            get_report_context("", self.gstin, "July", "2025")

        with self.assertRaisesRegex(frappe.ValidationError, "is not a GSTIN of Company"):
            get_report_context(COMPANY, "29AAACC1206D1ZI", "July", "2025")

        with self.assertRaisesRegex(frappe.ValidationError, "is not a valid month or quarter"):
            get_report_context(COMPANY, self.gstin, "Q2", "2025")

        for year in ("", "20xx"):
            with self.assertRaisesRegex(frappe.ValidationError, "is not a valid year"):
                get_report_context(COMPANY, self.gstin, "July", year)

        with self.assertRaisesRegex(frappe.ValidationError, "is not a valid ITC month basis"):
            get_report_context(COMPANY, self.gstin, "July", "2025", "Bill Date")

    def test_report_file_is_kept_from_other_users(self):
        """Another user's file with the report's key is overwritten, or the report file is readable by them."""
        self.make_invoice()
        if not frappe.db.exists("User", USER):
            frappe.get_doc(
                {
                    "doctype": "User",
                    "email": USER,
                    "first_name": "ITC File",
                    "send_welcome_email": 0,
                    "roles": [{"role": "Accounts User"}],
                }
            ).insert(ignore_permissions=True)

        data_key = get_report_context(COMPANY, self.gstin, "September", "2025").data_key
        with self.set_user(USER):
            planted_file = frappe.get_doc(
                {
                    "doctype": "File",
                    "file_name": "planted.txt",
                    "attached_to_field": data_key,
                    "is_private": 1,
                    "content": "x",
                }
            ).insert()

        with time_machine.travel("2025-10-05", tick=False):
            self.generate("September")

        planted_file.reload()
        self.assertEqual(planted_file.get_content(), "x")

        report_file = frappe.get_doc("File", {"attached_to_field": data_key, "owner": "Administrator"})
        with self.set_user(USER):
            self.assertIsNone(find_file_by_url(report_file.file_url))

    def test_companies_sharing_a_gstin_keep_their_own_report(self):
        """One company's saved invoices are shown to, or overwritten by, another company with the same GSTIN."""
        self.make_invoice()
        other_company = "_Test Indian Unregistered Company"
        frappe.db.set_value("Company", other_company, "gstin", self.gstin)

        with time_machine.travel("2025-10-05", tick=False):
            self.generate("September")

        self.assertNotIn("data", get_report(other_company, self.gstin, "September", "2025"))

    def make_invoice(self):
        with time_machine.travel("2025-01-10", tick=False):
            invoice = create_purchase_invoice(is_in_state=1, bill_date="2025-01-10")

        self.gstin = invoice.company_gstin
        return invoice

    def generate(self, month):
        generate_report(COMPANY, self.gstin, month, "2025")
        report = get_report(COMPANY, self.gstin, month, "2025")
        return {row["description"]: row for row in report["data"]["summary"]}
