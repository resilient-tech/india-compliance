import frappe
import time_machine
from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
from frappe.core.doctype.file.utils import find_file_by_url
from frappe.tests import IntegrationTestCase

from india_compliance.gst_india.doctype.itc_reversal_and_reclaim.itc_reversal_and_reclaim import (
    create_journal_entry,
    generate_report,
    get_report,
    get_report_context,
    ignore_invoices,
)
from india_compliance.gst_india.utils import get_all_gst_accounts
from india_compliance.gst_india.utils.itc_reversal.engine import (
    ALREADY_RECLAIMED,
    ALREADY_REVERSED,
    RECLAIM_AVAILABLE,
    REVERSAL_REQUIRED,
)
from india_compliance.gst_india.utils.tests import create_purchase_invoice, gstr_3b_filed_on_portal

COMPANY = "_Test Indian Registered Company"
REVERSAL_ACCOUNT = "GST Expense - _TIRC"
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

    def test_post_reversal_and_reclaim_from_the_report(self):
        """Posting from the report leaves out the invoice link, posts twice, or can't post in a filed month."""
        invoice = self.make_invoice()
        self.pay(invoice, 59, "2025-03-01")

        with time_machine.travel("2025-08-05", tick=False):
            [reversal] = self.post("July", REVERSAL_REQUIRED, invoice, "2025-07-31")
            self.assertEqual(
                frappe.db.get_value("Journal Entry", reversal, "user_remark"),
                f"ITC reversed under Rule 37(1) of the CGST Rules, 2017 for Purchase Invoice {invoice.name}, not paid within 180 days of the invoice date, as per ITC Reversal and Reclaim for July 2025",
            )
            self.assertEqual(
                frappe.db.count(
                    "Journal Entry Account", {"parent": reversal, "reference_name": invoice.name}
                ),
                2,
            )
            self.assertEqual(self.summary("July")[ALREADY_REVERSED]["total"], 9)
            self.assertRaises(
                frappe.ValidationError, self.post, "July", REVERSAL_REQUIRED, invoice, "2025-07-31"
            )

        self.pay(invoice, 59, "2025-08-10")

        with time_machine.travel("2025-09-05", tick=False):
            self.assertRaises(
                frappe.ValidationError, self.post, "July", RECLAIM_AVAILABLE, invoice, "2025-07-31"
            )
            with gstr_3b_filed_on_portal(self.gstin, "082025"):
                self.post("August", RECLAIM_AVAILABLE, invoice, "2025-08-31")

            self.assertEqual(self.summary("August")[ALREADY_RECLAIMED]["total"], 9)

    def test_create_journal_entry_rejects_invalid_input(self):
        """Entries post outside the report month, with no invoice, or against a GST, foreign-currency or Payable account."""
        invoice = self.make_invoice()

        with time_machine.travel("2025-07-15", tick=False):
            for posting_date in ("2025-06-30", "2025-07-20"):
                with self.assertRaisesRegex(frappe.ValidationError, "Posting Date must be between"):
                    self.post("July", REVERSAL_REQUIRED, invoice, posting_date)

            with self.assertRaisesRegex(frappe.ValidationError, "Select at least one invoice"):
                create_journal_entry(
                    COMPANY, self.gstin, "July", "2025", REVERSAL_REQUIRED, [], REVERSAL_ACCOUNT, "2025-07-15"
                )

            with self.assertRaisesRegex(frappe.ValidationError, "cannot be a GST account"):
                create_journal_entry(
                    COMPANY,
                    self.gstin,
                    "July",
                    "2025",
                    REVERSAL_REQUIRED,
                    [invoice.name],
                    get_all_gst_accounts(COMPANY)[0],
                    "2025-07-15",
                )

            foreign_account = frappe.get_doc(
                {
                    "doctype": "Account",
                    "account_name": "ITC Reversal USD",
                    "parent_account": frappe.db.get_value(
                        "Account", {"company": COMPANY, "is_group": 1, "root_type": "Expense"}
                    ),
                    "company": COMPANY,
                    "account_currency": "USD",
                }
            ).insert()
            for account in (foreign_account.name, "Creditors - _TIRC"):
                with self.assertRaisesRegex(frappe.ValidationError, "must not be a Receivable or Payable"):
                    create_journal_entry(
                        COMPANY,
                        self.gstin,
                        "July",
                        "2025",
                        REVERSAL_REQUIRED,
                        [invoice.name],
                        account,
                        "2025-07-15",
                    )

    def test_each_invoice_gets_its_own_journal_entry(self):
        """Invoices share one Journal Entry, or an entry's reversal account row ignores the invoice's cost center."""
        cost_center = frappe.get_doc(
            {
                "doctype": "Cost Center",
                "cost_center_name": "ITC Reversal",
                "parent_cost_center": "_Test Indian Registered Company - _TIRC",
                "company": COMPANY,
            }
        ).insert(ignore_if_duplicate=True)
        default_cost_center = frappe.get_cached_value("Company", COMPANY, "cost_center")

        invoices = [self.make_invoice().name for _ in range(2)]
        frappe.db.set_value("Purchase Invoice", invoices[0], "cost_center", cost_center.name)

        with time_machine.travel("2025-08-05", tick=False):
            journal_entries = create_journal_entry(
                COMPANY,
                self.gstin,
                "July",
                "2025",
                REVERSAL_REQUIRED,
                invoices,
                REVERSAL_ACCOUNT,
                "2025-07-31",
            )

        self.assertEqual(len(journal_entries), 2)
        for invoice, journal_entry, expected_cost_center in zip(
            invoices, journal_entries, (cost_center.name, default_cost_center), strict=True
        ):
            rows = frappe.get_all(
                "Journal Entry Account",
                filters={"parent": journal_entry},
                fields=["account", "reference_name", "cost_center", "debit"],
            )
            self.assertEqual(
                {row.reference_name for row in rows if row.account != REVERSAL_ACCOUNT}, {invoice}
            )
            self.assertEqual(
                [(row.cost_center, row.debit) for row in rows if row.account == REVERSAL_ACCOUNT],
                [(expected_cost_center, 18)],
            )

    def test_ignored_invoice_is_left_out_of_reversal(self):
        """An ignored invoice still shows as Reversal Required, can be reversed, or leaves no trail."""
        invoice = self.make_invoice()

        with time_machine.travel("2025-08-05", tick=False):
            self.assertEqual(self.generate("July")[REVERSAL_REQUIRED]["total"], 18)

            ignore_invoices(COMPANY, self.gstin, "July", "2025", [invoice.name])
            self.assertEqual(self.summary("July")[REVERSAL_REQUIRED]["total"], 0)

            report = get_report(COMPANY, self.gstin, "July", "2025", include_ignored=True)["data"]
            self.assertEqual(report["summary"][0]["total"], 18)
            self.assertTrue(report["rows"][0]["is_ignored"])
            self.assertTrue(
                frappe.db.exists(
                    "Version",
                    {
                        "ref_doctype": "Purchase Invoice",
                        "docname": invoice.name,
                        "data": ("like", "%ignore_for_itc_reversal%"),
                    },
                )
            )
            self.assertRaises(
                frappe.ValidationError, self.post, "July", REVERSAL_REQUIRED, invoice, "2025-07-31"
            )

            with gstr_3b_filed_on_portal(self.gstin, "072025"):
                self.assertRaises(
                    frappe.ValidationError,
                    ignore_invoices,
                    COMPANY,
                    self.gstin,
                    "July",
                    "2025",
                    [invoice.name],
                )

    def make_invoice(self):
        with time_machine.travel("2025-01-10", tick=False):
            invoice = create_purchase_invoice(is_in_state=1, bill_date="2025-01-10")

        self.gstin = invoice.company_gstin
        return invoice

    def pay(self, invoice, amount, posting_date):
        with time_machine.travel(posting_date, tick=False):
            payment = get_payment_entry("Purchase Invoice", invoice.name, party_amount=amount)
            payment.reference_no = frappe.generate_hash(length=6)
            payment.reference_date = posting_date
            payment.submit()

        return payment

    def generate(self, month):
        generate_report(COMPANY, self.gstin, month, "2025")
        return self.summary(month)

    def summary(self, month):
        report = get_report(COMPANY, self.gstin, month, "2025")
        return {row["description"]: row for row in report["data"]["summary"]}

    def post(self, month, category, invoice, posting_date):
        return create_journal_entry(
            COMPANY, self.gstin, month, "2025", category, [invoice.name], REVERSAL_ACCOUNT, posting_date
        )
