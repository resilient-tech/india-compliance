from unittest.mock import patch

import frappe
import time_machine
from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
from frappe.core.doctype.file.utils import find_file_by_url
from frappe.permissions import add_user_permission
from frappe.tests import IntegrationTestCase

from india_compliance.gst_india.doctype.itc_reversal_and_reclaim.itc_reversal_and_reclaim import (
    create_journal_entry,
    divide_among_tax_rows,
    generate_report,
    get_report,
    get_report_context,
    ignore_invoices,
    make_journal_entry,
    post_in_batches,
)
from india_compliance.gst_india.utils import get_all_gst_accounts, get_gst_accounts_by_type
from india_compliance.gst_india.utils.itc_reversal.engine import (
    ALREADY_RECLAIMED,
    ALREADY_REVERSED,
    RECLAIM_AVAILABLE,
    REVERSAL_REQUIRED,
)
from india_compliance.gst_india.utils.tests import create_purchase_invoice, gstr_3b_filed_on_portal

TOOL = "india_compliance.gst_india.doctype.itc_reversal_and_reclaim.itc_reversal_and_reclaim"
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
        user = self.make_user()

        data_key = get_report_context(COMPANY, self.gstin, "September", "2025").data_key
        with self.set_user(user):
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
        with self.set_user(user):
            self.assertIsNone(find_file_by_url(report_file.file_url))

    def test_companies_sharing_a_gstin_keep_their_own_report(self):
        """One company's saved invoices are shown to, or overwritten by, another company with the same GSTIN."""
        self.make_invoice()
        other_company = "_Test Indian Unregistered Company"
        frappe.db.set_value("Company", other_company, "gstin", self.gstin)

        with time_machine.travel("2025-10-05", tick=False):
            self.generate("September")

        self.assertNotIn("data", get_report(other_company, self.gstin, "September", "2025"))

    def test_post_reversal_and_reclaim_from_the_report(self):
        """Posting from the report leaves out the invoice link, posts twice, or can't post in a filed month."""
        invoice = self.make_invoice()
        self.pay(invoice, 59, "2025-03-01")

        with time_machine.travel("2025-08-05", tick=False):
            [reversal] = self.post("July", REVERSAL_REQUIRED, invoice, "2025-07-31")["journal_entries"]
            self.assertEqual(
                frappe.db.get_value("Journal Entry", reversal, "remark"),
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
                [reclaim] = self.post("August", RECLAIM_AVAILABLE, invoice, "2025-08-31")["journal_entries"]

            self.assertEqual(self.summary("August")[ALREADY_RECLAIMED]["total"], 9)
            self.assertEqual(
                set(frappe.get_all("GL Entry", {"voucher_no": reclaim}, pluck="remarks")),
                {
                    f"ITC reclaimed under Rule 37(2) of the CGST Rules, 2017 for Purchase Invoice {invoice.name}, paid to the supplier after the reversal, as per ITC Reversal and Reclaim for August 2025"
                },
            )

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

    def test_post_needs_read_access_to_each_invoice(self):
        """An Accounts User can't post, or posts for an invoice of a supplier they can't see."""
        invoice, hidden_invoice = self.make_invoice(), self.make_invoice()
        user = self.make_user()

        with time_machine.travel("2025-08-05", tick=False):
            with self.set_user(user):
                [reversal] = self.post("July", REVERSAL_REQUIRED, invoice, "2025-07-31")["journal_entries"]
            self.assertEqual(frappe.db.get_value("Journal Entry", reversal, "owner"), user)

            add_user_permission("Supplier", "_Test Registered InterState Supplier", user)
            with self.set_user(user), self.assertRaises(frappe.PermissionError):
                self.post("July", REVERSAL_REQUIRED, hidden_invoice, "2025-07-31")

    def test_large_selection_posts_in_the_background(self):
        """A large selection posts in the request, leaves the saved report stale, or can be posted twice."""
        invoice, other_invoice = self.make_invoice(), self.make_invoice()
        args = (
            COMPANY,
            self.gstin,
            "July",
            "2025",
            REVERSAL_REQUIRED,
            [invoice.name, other_invoice.name],
            REVERSAL_ACCOUNT,
            "2025-07-31",
        )

        with (
            patch(f"{TOOL}.BACKGROUND_POSTING_ABOVE", 1),
            patch.object(frappe.db, "commit"),
            time_machine.travel("2025-08-05", tick=False),
        ):
            self.assertEqual(self.generate("July")[REVERSAL_REQUIRED]["total"], 36)

            # queued jobs run at once in tests
            self.assertEqual(create_journal_entry(*args), {"is_enqueued": True})
            for name in (invoice.name, other_invoice.name):
                self.assertTrue(frappe.db.exists("Journal Entry Account", {"reference_name": name}))

            summary = self.summary("July")
            self.assertEqual(summary[REVERSAL_REQUIRED]["total"], 0)
            self.assertEqual(summary[ALREADY_REVERSED]["total"], 36)

            with patch(f"{TOOL}.is_job_enqueued", lambda job_id: "posting" in job_id):
                self.assertEqual(
                    get_report(COMPANY, self.gstin, "July", "2025"),
                    {"filing_status": "Not Filed", "posting_status": "In Process"},
                )
                # the done event's reload must not hit the job that is still finishing
                report = get_report(COMPANY, self.gstin, "July", "2025", ignore_running=True)
                summary = {row["description"]: row for row in report["data"]["summary"]}
                self.assertEqual(summary[ALREADY_REVERSED]["total"], 36)
                with self.assertRaisesRegex(frappe.ValidationError, "already being created"):
                    create_journal_entry(*args)

    def test_background_posting_skips_a_failed_invoice(self):
        """One failed invoice undoes the rest of its batch or stops the invoices after it."""
        invoices = [self.make_invoice().name for _ in range(3)]
        calls = []

        def fail_first(*args):
            calls.append(args)
            if len(calls) == 1:
                frappe.throw("Account is frozen")
            return make_journal_entry(*args)

        with (
            patch(f"{TOOL}.POSTING_BATCH_SIZE", 2),
            patch(f"{TOOL}.make_journal_entry", fail_first),
            patch.object(frappe.db, "commit"),
            time_machine.travel("2025-08-05", tick=False),
        ):
            report = get_report_context(COMPANY, self.gstin, "July", "2025")
            result = post_in_batches(report, REVERSAL_REQUIRED, invoices, REVERSAL_ACCOUNT, "2025-07-31")

        self.assertEqual(result, {"journal_entries": 2, "failed_invoices": 1})
        failed_invoice = calls[0][2]["purchase_invoice"]
        self.assertEqual(
            set(
                frappe.get_all(
                    "Journal Entry Account",
                    filters={"reference_name": ("in", invoices), "docstatus": 1},
                    pluck="reference_name",
                )
            ),
            set(invoices) - {failed_invoice},
        )

    def test_rounding_never_gives_a_tax_row_a_negative_part(self):
        """Rounding each part alone pushes the last tax row below zero."""
        tax_rows = [
            frappe._dict(base_tax_amount_after_discount_amount=weight, cost_center=name)
            for name, weight in (("a", 1), ("b", 1), ("c", 1), ("d", 0.0001))
        ]
        parts = divide_among_tax_rows(0.05, tax_rows, ("cost_center",))

        self.assertTrue(all(part >= 0 for part in parts.values()))
        self.assertAlmostEqual(sum(parts.values()), 0.05)

    def test_each_invoice_gets_its_own_journal_entry(self):
        """Invoices share one Journal Entry, or its rows ignore or misallocate the invoice's GST tax row dimensions."""
        cost_center = frappe.get_doc(
            {
                "doctype": "Cost Center",
                "cost_center_name": "ITC Reversal",
                "parent_cost_center": "_Test Indian Registered Company - _TIRC",
                "company": COMPANY,
            }
        ).insert(ignore_if_duplicate=True)
        project = frappe.get_doc(
            {"doctype": "Project", "project_name": "ITC Reversal Test", "company": COMPANY}
        ).insert()
        main = frappe.get_cached_value("Company", COMPANY, "cost_center")
        gst_accounts = get_gst_accounts_by_type(COMPANY, "Input")
        cgst, sgst = gst_accounts.cgst_account, gst_accounts.sgst_account

        invoices = [self.make_invoice().name for _ in range(4)]
        # (account, cost center, project, tax amount) per tax row; the third invoice sets only
        # the header, the fourth splits each account across two rows
        tax_rows = (
            [(cgst, cost_center.name, project.name, 9), (sgst, cost_center.name, project.name, 9)],
            [(cgst, cost_center.name, None, 9), (sgst, main, None, 9)],
            [(cgst, main, None, 9), (sgst, main, None, 9)],
            [
                (cgst, cost_center.name, None, 6),
                (cgst, main, None, 3),
                (sgst, cost_center.name, None, 6),
                (sgst, main, None, 3),
            ],
        )
        for invoice, rows in zip(invoices, tax_rows, strict=True):
            self.set_tax_rows(invoice, rows)
        frappe.db.set_value("Purchase Invoice", invoices[2], "cost_center", cost_center.name)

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
            )["journal_entries"]

        self.assertEqual(len(journal_entries), 4)
        expected_reversal_rows = (
            [(cost_center.name, project.name, 18)],
            [(cost_center.name, None, 9), (main, None, 9)],
            [(main, None, 18)],
            [(cost_center.name, None, 12), (main, None, 6)],
        )
        for invoice, journal_entry, expected_gst_rows, expected in zip(
            invoices, journal_entries, tax_rows, expected_reversal_rows, strict=True
        ):
            rows = frappe.get_all(
                "Journal Entry Account",
                filters={"parent": journal_entry},
                fields=["account", "reference_name", "cost_center", "project", "credit", "debit"],
            )
            gst_rows = [row for row in rows if row.account != REVERSAL_ACCOUNT]
            self.assertEqual({row.reference_name for row in gst_rows}, {invoice})
            self.assertEqual(
                sorted((row.account, row.cost_center, row.project, row.credit) for row in gst_rows),
                sorted(expected_gst_rows),
            )
            self.assertEqual(
                sorted(
                    (row.cost_center, row.project, row.debit)
                    for row in rows
                    if row.account == REVERSAL_ACCOUNT
                ),
                sorted(expected),
            )

    def test_tax_row_whose_share_rounds_to_zero_gets_no_row(self):
        """A paisa split across two tax rows adds a zero row, and ERPNext rejects the entry."""
        cost_center = frappe.get_doc(
            {
                "doctype": "Cost Center",
                "cost_center_name": "ITC Reversal",
                "parent_cost_center": "_Test Indian Registered Company - _TIRC",
                "company": COMPANY,
            }
        ).insert(ignore_if_duplicate=True)
        main = frappe.get_cached_value("Company", COMPANY, "cost_center")
        gst_accounts = get_gst_accounts_by_type(COMPANY, "Input")
        cgst, sgst = gst_accounts.cgst_account, gst_accounts.sgst_account

        invoice = self.make_invoice()
        self.set_tax_rows(
            invoice.name,
            [
                (cgst, cost_center.name, None, 6),
                (cgst, main, None, 3),
                (sgst, cost_center.name, None, 6),
                (sgst, main, None, 3),
            ],
        )
        # ₹0.13 unpaid leaves ₹0.01 each of CGST and SGST to reverse, all on the larger row
        self.pay(invoice, 117.87, "2025-03-01")

        with time_machine.travel("2025-08-05", tick=False):
            [reversal] = self.post("July", REVERSAL_REQUIRED, invoice, "2025-07-31")["journal_entries"]

        rows = frappe.get_all(
            "Journal Entry Account",
            filters={"parent": reversal},
            fields=["account", "cost_center", "credit", "debit"],
        )
        self.assertEqual(
            sorted((row.account, row.cost_center, row.credit or row.debit) for row in rows),
            sorted(
                [
                    (cgst, cost_center.name, 0.01),
                    (sgst, cost_center.name, 0.01),
                    (REVERSAL_ACCOUNT, cost_center.name, 0.02),
                ]
            ),
        )

    def test_ignored_invoice_is_left_out_of_reversal(self):
        """An ignored invoice still shows as Reversal Required, leaves no trail, or can be reversed alone or with others."""
        invoice = self.make_invoice()

        with time_machine.travel("2025-08-05", tick=False):
            self.assertEqual(self.generate("July")[REVERSAL_REQUIRED]["total"], 18)

            with gstr_3b_filed_on_portal(self.gstin, "072025"):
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
            with self.assertRaisesRegex(frappe.ValidationError, f"Ignored for ITC reversal: {invoice.name}"):
                self.post("July", REVERSAL_REQUIRED, invoice, "2025-07-31")

            other_invoice = self.make_invoice()
            with self.assertRaisesRegex(frappe.ValidationError, f"Ignored for ITC reversal: {invoice.name}"):
                create_journal_entry(
                    COMPANY,
                    self.gstin,
                    "July",
                    "2025",
                    REVERSAL_REQUIRED,
                    [invoice.name, other_invoice.name],
                    REVERSAL_ACCOUNT,
                    "2025-07-31",
                )
            self.assertFalse(
                frappe.db.exists("Journal Entry Account", {"reference_name": other_invoice.name})
            )

    def test_ignore_needs_write_access_to_each_invoice(self):
        """A user ignores an invoice of a supplier they can't see."""
        invoice = self.make_invoice()
        user = self.make_user()
        add_user_permission("Supplier", "_Test Registered InterState Supplier", user)

        with self.set_user(user), self.assertRaises(frappe.PermissionError):
            ignore_invoices(COMPANY, self.gstin, "July", "2025", [invoice.name])

        self.assertFalse(frappe.db.get_value("Purchase Invoice", invoice.name, "ignore_for_itc_reversal"))

    def test_ignored_invoice_is_left_out_of_reclaim(self):
        """An ignored invoice still shows as Reclaim Available or can be reclaimed."""
        invoice = self.make_invoice()
        self.pay(invoice, 59, "2025-03-01")

        with time_machine.travel("2025-08-05", tick=False):
            self.post("July", REVERSAL_REQUIRED, invoice, "2025-07-31")

        self.pay(invoice, 59, "2025-08-10")

        with time_machine.travel("2025-09-05", tick=False):
            self.assertEqual(self.generate("August")[RECLAIM_AVAILABLE]["total"], 9)

            ignore_invoices(COMPANY, self.gstin, "August", "2025", [invoice.name])
            self.assertEqual(self.summary("August")[RECLAIM_AVAILABLE]["total"], 0)
            with self.assertRaisesRegex(frappe.ValidationError, f"Ignored for ITC reversal: {invoice.name}"):
                self.post("August", RECLAIM_AVAILABLE, invoice, "2025-08-31")

    def set_tax_rows(self, invoice, rows):
        # (account, cost center, project, tax amount) per row; a second row for an account is added
        seen = set()
        for index, (account, cost_center, project, amount) in enumerate(rows):
            values = {
                "cost_center": cost_center,
                "project": project,
                "base_tax_amount_after_discount_amount": amount,
            }
            if account not in seen:
                frappe.db.set_value(
                    "Purchase Taxes and Charges", {"parent": invoice, "account_head": account}, values
                )
                seen.add(account)
                continue

            frappe.get_doc(
                {
                    "doctype": "Purchase Taxes and Charges",
                    "parent": invoice,
                    "parenttype": "Purchase Invoice",
                    "parentfield": "taxes",
                    "idx": 10 + index,
                    "charge_type": "Actual",
                    "category": "Total",
                    "add_deduct_tax": "Add",
                    "account_head": account,
                    "description": account,
                    **values,
                }
            ).db_insert()

    def make_user(self):
        if user := frappe.db.exists("User", {"email": USER}):
            return user

        return (
            frappe.get_doc(
                {
                    "doctype": "User",
                    "email": USER,
                    "first_name": "ITC File",
                    "send_welcome_email": 0,
                    "roles": [{"role": "Accounts User"}],
                }
            )
            .insert(ignore_permissions=True)
            .name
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
