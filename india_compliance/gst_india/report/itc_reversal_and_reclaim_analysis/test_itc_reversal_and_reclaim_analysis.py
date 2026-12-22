import frappe
import time_machine
from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
from frappe.tests import IntegrationTestCase

from india_compliance.gst_india.report.itc_reversal_and_reclaim_analysis.itc_reversal_and_reclaim_analysis import (
    execute,
)
from india_compliance.gst_india.utils.tests import (
    create_itc_reclaim_journal_entry,
    create_itc_reversal_journal_entry,
    create_purchase_invoice,
)

COMPANY = "_Test Indian Registered Company"


class TestITCReversalAndReclaimAnalysis(IntegrationTestCase):
    def tearDown(self):
        frappe.db.rollback()

    def test_figures_are_as_on_today(self):
        """Entries and payments after an earlier date change the figures, or entries up to today are left out."""
        invoice = self.make_invoice("2025-01-10")
        self.pay(invoice, 59, "2025-03-01")

        row = self.row(invoice, "2025-08-05")
        self.assertEqual(
            (row.reversal_required, row.days_to_itc_due, row.unpaid_now, row.currency), (9, 0, 59, "INR")
        )

        self.link(invoice, create_itc_reversal_journal_entry, "2025-08-05")
        row = self.row(invoice, "2025-08-06")
        self.assertEqual((row.reversal_required, row.already_reversed), (0, 9))

        self.pay(invoice, 59, "2025-08-10")
        self.assertEqual(self.row(invoice, "2025-08-20").reclaim_available, 9)

        self.link(invoice, create_itc_reclaim_journal_entry, "2025-09-05")
        row = self.row(invoice, "2025-09-10")
        self.assertEqual(
            (row.already_reversed, row.already_reclaimed, row.reclaim_available, row.unpaid_now), (9, 9, 0, 0)
        )

        with self.assertRaisesRegex(frappe.ValidationError, "From Date cannot be after To Date"):
            self.row(invoice, "2025-09-10", from_date="2025-02-01", to_date="2025-01-01")

    def test_invoices_paid_in_time_or_under_180_days_are_left_out(self):
        """An invoice paid within 180 days shows, or one not past day 180 shows without being asked for or needs a reversal."""
        paid_in_time = self.make_invoice("2025-01-10")
        self.pay(paid_in_time, 118, "2025-03-01")
        self.assertIsNone(self.row(paid_in_time, "2025-08-05"))

        young = self.make_invoice("2025-07-01")
        whole_year = {"from_date": "2025-01-01", "to_date": "2025-12-31"}
        self.assertIsNone(self.row(young, "2025-08-05", **whole_year))

        row = self.row(young, "2025-08-05", include_invoices_under_180_days=1, **whole_year)
        self.assertEqual((row.reversal_required, row.days_to_itc_due, row.unpaid_now), (0, 146, 118))

        # day 180 (9 July) is the last day to pay; the reversal is due from day 181
        unpaid = self.make_invoice("2025-01-10")
        self.assertIsNone(self.row(unpaid, "2025-07-09"))

        row = self.row(unpaid, "2025-07-09", include_invoices_under_180_days=1)
        self.assertEqual((row.reversal_required, row.days_to_itc_due), (0, 1))

        row = self.row(unpaid, "2025-07-10")
        self.assertEqual((row.reversal_required, row.days_to_itc_due), (18, 0))

    def test_ignored_invoices_show_only_when_asked_for(self):
        """An ignored invoice with an earlier reversal shows without Include Ignored, with no sign it is ignored."""
        invoice = self.make_invoice("2025-01-10")
        self.link(invoice, create_itc_reversal_journal_entry, "2025-07-31")
        frappe.db.set_value("Purchase Invoice", invoice.name, "ignore_for_itc_reversal", 1)
        self.assertIsNone(self.row(invoice, "2025-08-05"))

        row = self.row(invoice, "2025-08-05", include_ignored_invoices=1)
        self.assertEqual((row.is_ignored, row.already_reversed), (1, 9))

    def make_invoice(self, invoice_date):
        with time_machine.travel(invoice_date, tick=False):
            return create_purchase_invoice(is_in_state=1, bill_date=invoice_date)

    def pay(self, invoice, amount, posting_date):
        with time_machine.travel(posting_date, tick=False):
            payment = get_payment_entry("Purchase Invoice", invoice.name, party_amount=amount)
            payment.reference_no = frappe.generate_hash(length=6)
            payment.reference_date = posting_date
            payment.submit()

    def link(self, invoice, create_itc_entry, posting_date):
        with time_machine.travel(posting_date, tick=False):
            entry = create_itc_entry(tax_amount=4.5, company_gstin=invoice.company_gstin, do_not_submit=True)
            if entry.voucher_type == "Reversal Of ITC":
                entry.ineligibility_reason = "Others"

            for row in entry.accounts[1:]:
                row.reference_type = "Purchase Invoice"
                row.reference_name = invoice.name

            entry.submit()

    def row(self, invoice, today, **filters):
        with time_machine.travel(today, tick=False):
            data = execute(
                {
                    "company": COMPANY,
                    "company_gstin": invoice.company_gstin,
                    "from_date": "2025-01-01",
                    "to_date": "2025-01-31",
                    **filters,
                }
            )[1]
        return next((frappe._dict(row) for row in data if row["purchase_invoice"] == invoice.name), None)
