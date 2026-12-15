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

    def test_analysis_for_any_period(self):
        """A period shows an invoice before it is due, or entries and payments from outside the period."""
        with time_machine.travel("2025-01-10", tick=False):
            self.invoice = create_purchase_invoice(is_in_state=1, bill_date="2025-01-10")

        self.pay(59, "2025-03-01")
        self.assertIsNone(self.row("2025-04-01", "2025-06-30"))
        july = self.row("2025-07-01", "2025-07-31")
        self.assertEqual((july.reversal_required, july.currency), (9, "INR"))

        self.link(create_itc_reversal_journal_entry, "2025-07-31")
        july = self.row("2025-07-01", "2025-07-31")
        self.assertEqual((july.reversal_required, july.already_reversed, july.unpaid_now), (0, 9, 59))

        self.pay(59, "2025-08-10")
        self.assertEqual(self.row("2025-07-01", "2025-07-31").reclaim_available, 0)
        self.assertEqual(self.row("2025-08-01", "2025-08-31").reclaim_available, 9)

        self.link(create_itc_reclaim_journal_entry, "2025-08-31")
        august = self.row("2025-08-01", "2025-08-31")
        self.assertEqual((august.already_reversed, august.already_reclaimed), (0, 9))

        quarter = self.row("2025-07-01", "2025-09-30")
        self.assertEqual(
            (
                quarter.already_reversed,
                quarter.already_reclaimed,
                quarter.reclaim_available,
                quarter.unpaid_now,
            ),
            (9, 9, 0, 0),
        )

        with self.assertRaisesRegex(frappe.ValidationError, "From Date cannot be after To Date"):
            self.row("2025-08-01", "2025-07-01")

    def pay(self, amount, posting_date):
        with time_machine.travel(posting_date, tick=False):
            payment = get_payment_entry("Purchase Invoice", self.invoice.name, party_amount=amount)
            payment.reference_no = frappe.generate_hash(length=6)
            payment.reference_date = posting_date
            payment.submit()

    def link(self, create_itc_entry, posting_date):
        with time_machine.travel(posting_date, tick=False):
            entry = create_itc_entry(
                tax_amount=4.5, company_gstin=self.invoice.company_gstin, do_not_submit=True
            )
            if entry.voucher_type == "Reversal Of ITC":
                entry.ineligibility_reason = "Others"

            for row in entry.accounts[1:]:
                row.reference_type = "Purchase Invoice"
                row.reference_name = self.invoice.name

            entry.submit()

    def row(self, from_date, to_date):
        data = execute(
            {
                "company": COMPANY,
                "company_gstin": self.invoice.company_gstin,
                "from_date": from_date,
                "to_date": to_date,
                "period_basis": "ITC Claim Period",
            }
        )[1]
        return next((frappe._dict(row) for row in data if row["purchase_invoice"] == self.invoice.name), None)
