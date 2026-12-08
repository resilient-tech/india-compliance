import frappe
import time_machine
from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
from frappe.core.doctype.file.utils import find_file_by_url
from frappe.tests import IntegrationTestCase

from india_compliance.gst_india.doctype.itc_reversal_and_reclaim.itc_reversal_and_reclaim import (
    ALREADY_RECLAIMED,
    ALREADY_REVERSED,
    RECLAIM_AVAILABLE,
    REVERSAL_REQUIRED,
    create_journal_entry,
    generate_report,
    get_report,
    get_report_context,
    ignore_invoices,
)
from india_compliance.gst_india.utils import get_all_gst_accounts
from india_compliance.gst_india.utils.itc_claim import update_gstr3b_filing_status
from india_compliance.gst_india.utils.tests import (
    create_itc_reversal_journal_entry,
    create_purchase_invoice,
)

COMPANY = "_Test Indian Registered Company"
CONTRA_ACCOUNT = "GST Expense - _TIRC"
USER = "itc-reversal-file@example.com"


class TestITCReversalAndReclaim(IntegrationTestCase):
    def tearDown(self):
        frappe.db.rollback()

    def test_reverse_unpaid_itc_and_reclaim_after_payment(self):
        """Unpaid ITC is not reversed in the month of day 181, or not reclaimed once paid."""
        invoice = self.make_invoice()
        self.pay(invoice, 59, "2025-03-01")

        with time_machine.travel("2025-08-05", tick=False):
            self.assertEqual(self.generate("June")[REVERSAL_REQUIRED]["total"], 0)
            self.assertEqual(self.generate("July")[REVERSAL_REQUIRED]["total"], 9)

            ignore_invoices(COMPANY, self.gstin, "July", "2025", [invoice.name])
            self.assertEqual(self.summary("July")[REVERSAL_REQUIRED]["total"], 0)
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
            frappe.db.set_value("Purchase Invoice", invoice.name, "ignore_for_itc_reversal", 0)

            reversal = self.post("July", REVERSAL_REQUIRED, invoice, "2025-07-31")
            self.assertEqual(
                frappe.db.count(
                    "Journal Entry Account", {"parent": reversal, "reference_name": invoice.name}
                ),
                2,
            )

            july = self.summary("July")
            self.assertEqual(july[REVERSAL_REQUIRED]["total"], 0)
            self.assertEqual(july[ALREADY_REVERSED]["total"], 9)
            self.assertEqual(
                frappe.db.count(
                    "File",
                    {
                        "attached_to_doctype": ("is", "not set"),
                        "attached_to_field": get_report_context(COMPANY, self.gstin, "July", "2025").data_key,
                    },
                ),
                1,
            )
            self.assertRaises(
                frappe.ValidationError, self.post, "July", REVERSAL_REQUIRED, invoice, "2025-07-31"
            )

        self.pay(invoice, 59, "2025-08-10")
        invoice.reload()
        self.assertEqual(invoice.outstanding_amount, 0)

        with time_machine.travel("2025-09-05", tick=False):
            self.assertEqual(self.generate("July")[RECLAIM_AVAILABLE]["total"], 0)
            self.assertRaises(
                frappe.ValidationError, self.post, "July", RECLAIM_AVAILABLE, invoice, "2025-07-31"
            )
            self.assertEqual(self.generate("August")[RECLAIM_AVAILABLE]["total"], 9)

            reclaim = self.post("August", RECLAIM_AVAILABLE, invoice, "2025-08-31")
            august = self.summary("August")
            self.assertEqual(august[RECLAIM_AVAILABLE]["total"], 0)
            self.assertEqual(august[ALREADY_RECLAIMED]["total"], 9)
            self.assertEqual(august[ALREADY_REVERSED]["total"], 0)
            self.assertEqual(self.generate("July")[ALREADY_REVERSED]["total"], 9)

            update_gstr3b_filing_status(self.gstin, "August", 2025, "Filed")
            self.assertEqual(self.generate("August")[ALREADY_RECLAIMED]["total"], 9)
            with self.assertRaisesRegex(frappe.ValidationError, "is filed"):
                self.post("August", RECLAIM_AVAILABLE, invoice, "2025-08-31")
            self.assertRaises(
                frappe.ValidationError, ignore_invoices, COMPANY, self.gstin, "August", "2025", [invoice.name]
            )
            self.assertEqual(get_report(COMPANY, self.gstin, "August", "2025")["filing_status"], "Filed")
            self.assertRaises(frappe.ValidationError, frappe.get_doc("Journal Entry", reclaim).cancel)

    def test_reversal_required_again_when_payment_is_cancelled_after_reclaim(self):
        """Reclaimed ITC is not asked back when the payment behind the reclaim is cancelled."""
        invoice = self.make_invoice()

        with time_machine.travel("2025-08-05", tick=False):
            self.post("July", REVERSAL_REQUIRED, invoice, "2025-07-31")

        payment = self.pay(invoice, 118, "2025-08-10")

        with time_machine.travel("2025-09-05", tick=False):
            self.post("August", RECLAIM_AVAILABLE, invoice, "2025-08-31")
            self.assertEqual(self.generate("July")[REVERSAL_REQUIRED]["total"], 0)
            self.assertEqual(self.generate("August")[REVERSAL_REQUIRED]["total"], 0)

        with time_machine.travel("2025-09-20", tick=False):
            payment.cancel()

        with time_machine.travel("2025-10-05", tick=False):
            self.assertEqual(self.generate("July")[REVERSAL_REQUIRED]["total"], 0)
            self.assertEqual(self.generate("September")[REVERSAL_REQUIRED]["total"], 18)

            self.post("September", REVERSAL_REQUIRED, invoice, "2025-09-30")
            self.assertEqual(self.generate("September")[REVERSAL_REQUIRED]["total"], 0)

    def test_reclaim_after_part_payments_in_paise(self):
        """An invoice paid in paise instalments stays unpaid, so its reversed ITC is never reclaimable."""
        invoice = self.make_invoice()

        with time_machine.travel("2025-07-15", tick=False):
            self.post("July", REVERSAL_REQUIRED, invoice, "2025-07-15")

        self.pay(invoice, 8.04, "2025-08-05")
        self.pay(invoice, 109.96, "2025-08-06")

        with time_machine.travel("2025-09-05", tick=False):
            self.assertEqual(self.generate("August")[RECLAIM_AVAILABLE]["total"], 18)

    def test_rule_42_43_reversal_is_not_reclaimable(self):
        """A linked rules 42 & 43 reversal shows as reclaimable once the invoice is paid."""
        invoice = self.make_invoice()
        self.pay(invoice, 118, "2025-02-01")

        with time_machine.travel("2025-08-05", tick=False):
            reversal = create_itc_reversal_journal_entry(
                tax_amount=4, company_gstin=self.gstin, do_not_submit=True
            )
            for row in reversal.accounts[1:]:
                row.reference_type = "Purchase Invoice"
                row.reference_name = invoice.name
            reversal.submit()

            august = self.generate("August")
            self.assertEqual(august[ALREADY_REVERSED]["total"], 0)
            self.assertEqual(august[RECLAIM_AVAILABLE]["total"], 0)

    def test_create_journal_entry_rejects_invalid_input(self):
        """Entries post outside the report month, for every invoice, or for an unknown month."""
        invoice = self.make_invoice()

        with time_machine.travel("2025-07-15", tick=False):
            for posting_date in ("2025-06-30", "2025-07-20"):
                with self.assertRaisesRegex(frappe.ValidationError, "Posting Date must be between"):
                    self.post("July", REVERSAL_REQUIRED, invoice, posting_date)

            with self.assertRaisesRegex(frappe.ValidationError, "Select at least one invoice"):
                create_journal_entry(
                    COMPANY, self.gstin, "July", "2025", REVERSAL_REQUIRED, [], CONTRA_ACCOUNT, "2025-07-15"
                )

            with self.assertRaisesRegex(frappe.ValidationError, "is not a valid month"):
                self.post("Apr - Jun", REVERSAL_REQUIRED, invoice, "2025-07-15")

            with self.assertRaisesRegex(frappe.ValidationError, "Company is required"):
                get_report_context("", self.gstin, "July", "2025")

            for year in ("", "20xx"):
                with self.assertRaisesRegex(frappe.ValidationError, "is not a valid year"):
                    get_report_context(COMPANY, self.gstin, "July", year)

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

    def test_contra_rows_are_split_by_invoice_cost_center(self):
        """All GST expense lands in the company default cost center, whatever cost center the invoices carry."""
        cost_center = frappe.get_doc(
            {
                "doctype": "Cost Center",
                "cost_center_name": "ITC Reversal",
                "parent_cost_center": "_Test Indian Registered Company - _TIRC",
                "company": COMPANY,
            }
        ).insert(ignore_if_duplicate=True)
        default_cost_center = frappe.get_cached_value("Company", COMPANY, "cost_center")

        invoices = [self.make_invoice().name for _ in range(3)]
        frappe.db.set_value("Purchase Invoice", invoices[0], "cost_center", cost_center.name)
        frappe.db.set_value("Purchase Invoice", invoices[2], "cost_center", default_cost_center)

        with time_machine.travel("2025-08-05", tick=False):
            reversal = create_journal_entry(
                COMPANY, self.gstin, "July", "2025", REVERSAL_REQUIRED, invoices, CONTRA_ACCOUNT, "2025-07-31"
            )

        contra_rows = frappe.get_all(
            "Journal Entry Account",
            filters={"parent": reversal, "account": CONTRA_ACCOUNT},
            fields=["cost_center", "debit"],
            order_by="idx",
        )
        self.assertEqual(
            {row.cost_center: row.debit for row in contra_rows},
            {cost_center.name: 18, default_cost_center: 36},
        )

    def test_reversal_with_over_100_rows_is_submitted(self):
        """A reversal for 50 intra-state invoices has 101 rows and must not be left as a queued draft."""
        invoices = [self.make_invoice().name for _ in range(50)]

        with time_machine.travel("2025-08-05", tick=False):
            reversal = create_journal_entry(
                COMPANY, self.gstin, "July", "2025", REVERSAL_REQUIRED, invoices, CONTRA_ACCOUNT, "2025-07-31"
            )

        self.assertEqual(frappe.db.count("Journal Entry Account", {"parent": reversal}), 101)
        self.assertEqual(frappe.db.get_value("Journal Entry", reversal, "docstatus"), 1)

    def test_same_pan_supplier_invoice_is_left_out(self):
        """An unpaid invoice from the company's own other GSTIN shows as Reversal Required."""
        invoice = self.make_invoice()

        with time_machine.travel("2025-08-05", tick=False):
            self.assertEqual(self.generate("July")[REVERSAL_REQUIRED]["total"], 18)

            frappe.db.set_value(
                "Purchase Invoice", invoice.name, "supplier_gstin", f"29{self.gstin[2:12]}2Z1"
            )
            self.assertEqual(self.generate("July")[REVERSAL_REQUIRED]["total"], 0)

    def test_tds_on_invoice_is_counted_as_paid(self):
        """TDS cut on the invoice is counted as unpaid, so more ITC is reversed than is due."""
        category = frappe.get_doc(
            {
                "doctype": "Tax Withholding Category",
                "name": "ITC Reversal TDS",
                "category_name": "ITC Reversal TDS",
                "rates": [{"from_date": "2024-04-01", "to_date": "2025-03-31", "tax_withholding_rate": 10}],
                "accounts": [{"company": COMPANY, "account": "TDS Payable - _TIRC"}],
            }
        ).insert(ignore_if_duplicate=True)

        with time_machine.travel("2025-01-10", tick=False):
            invoice = create_purchase_invoice(is_in_state=1, bill_date="2025-01-10", do_not_submit=True)
            invoice.apply_tds = 1
            invoice.tax_withholding_category = category.name
            invoice.ignore_tax_withholding_threshold = 1
            for item in invoice.items:
                item.apply_tds = 1
                item.tax_withholding_category = category.name
            invoice.submit()

        self.gstin = invoice.company_gstin
        self.assertEqual(invoice.base_grand_total, 108)

        with time_machine.travel("2025-08-05", tick=False):
            self.assertEqual(self.generate("July")[REVERSAL_REQUIRED]["total"], 16.48)

    def test_rounded_down_invoice_is_reversed_in_full(self):
        """An unpaid invoice whose total was rounded down keeps a few paise of ITC unreversed."""
        with time_machine.travel("2025-01-10", tick=False):
            invoice = create_purchase_invoice(is_in_state=1, bill_date="2025-01-10", rate=100.3)

        self.gstin = invoice.company_gstin
        self.assertEqual((invoice.base_grand_total, invoice.base_rounded_total), (118.36, 118))

        with time_machine.travel("2025-08-05", tick=False):
            self.assertEqual(self.generate("July")[REVERSAL_REQUIRED]["total"], 18.06)

    def test_charges_after_gst_are_part_of_invoice_value(self):
        """Freight added after GST is left out of the invoice value, so a half-paid invoice is over-reversed."""
        with time_machine.travel("2025-01-10", tick=False):
            invoice = create_purchase_invoice(is_in_state=1, bill_date="2025-01-10", do_not_submit=True)
            invoice.append(
                "taxes",
                {
                    "charge_type": "Actual",
                    "category": "Total",
                    "account_head": "Freight and Forwarding Charges - _TIRC",
                    "description": "Freight",
                    "tax_amount": 20,
                },
            )
            invoice.submit()

        self.gstin = invoice.company_gstin
        self.assertEqual(invoice.base_grand_total, 138)
        self.pay(invoice, 69, "2025-03-01")

        with time_machine.travel("2025-08-05", tick=False):
            self.assertEqual(self.generate("July")[REVERSAL_REQUIRED]["total"], 9)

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
            COMPANY, self.gstin, month, "2025", category, [invoice.name], CONTRA_ACCOUNT, posting_date
        )
