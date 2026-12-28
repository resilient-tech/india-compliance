import frappe
import time_machine
from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
from frappe.tests import IntegrationTestCase
from frappe.utils import get_last_day, getdate

from india_compliance.gst_india.utils import get_gst_accounts_by_type, get_period
from india_compliance.gst_india.utils.itc_reversal.engine import (
    ALREADY_RECLAIMED,
    ALREADY_REVERSED,
    RECLAIM_AVAILABLE,
    REVERSAL_REQUIRED,
    get_invoice_rows,
    get_rows_for_period_basis,
    get_summary,
)
from india_compliance.gst_india.utils.itc_reversal.queries import CLAIM_PERIOD_BASIS
from india_compliance.gst_india.utils.tests import (
    create_itc_reclaim_journal_entry,
    create_itc_reversal_journal_entry,
    create_purchase_invoice,
)

COMPANY = "_Test Indian Registered Company"


class TestITCReversalEngine(IntegrationTestCase):
    def tearDown(self):
        frappe.db.rollback()

    def test_reverse_unpaid_itc_and_reclaim_after_payment(self):
        """Unpaid ITC is not reversed in the month of day 181, or not reclaimed once paid."""
        invoice = self.make_invoice()
        self.pay(invoice, 59, "2025-03-01")

        self.assertEqual(self.summary("June")[REVERSAL_REQUIRED]["total"], 0)
        self.assertEqual(self.summary("July")[REVERSAL_REQUIRED]["total"], 9)

        self.link(create_itc_reversal_journal_entry, invoice, 4.5, "2025-07-31")
        july = self.summary("July")
        self.assertEqual(july[REVERSAL_REQUIRED]["total"], 0)
        self.assertEqual(july[ALREADY_REVERSED]["total"], 9)

        self.pay(invoice, 59, "2025-08-10")
        self.assertEqual(self.summary("July")[RECLAIM_AVAILABLE]["total"], 0)
        self.assertEqual(self.summary("August")[RECLAIM_AVAILABLE]["total"], 9)

        self.link(create_itc_reclaim_journal_entry, invoice, 4.5, "2025-08-31")
        august = self.summary("August")
        self.assertEqual(august[RECLAIM_AVAILABLE]["total"], 0)
        self.assertEqual(august[ALREADY_RECLAIMED]["total"], 9)
        self.assertEqual(august[ALREADY_REVERSED]["total"], 0)
        self.assertEqual(self.summary("July")[ALREADY_REVERSED]["total"], 9)

    def test_reversal_required_again_when_payment_is_cancelled_after_reclaim(self):
        """Reclaimed ITC is not asked back when its payment is cancelled, or a later payment hides that."""
        invoice = self.make_invoice()
        self.link(create_itc_reversal_journal_entry, invoice, 9, "2025-07-31")
        payment = self.pay(invoice, 118, "2025-08-10")
        self.link(create_itc_reclaim_journal_entry, invoice, 9, "2025-08-31")

        self.assertEqual(self.summary("July")[REVERSAL_REQUIRED]["total"], 0)
        self.assertEqual(self.summary("August")[REVERSAL_REQUIRED]["total"], 0)

        with time_machine.travel("2025-09-20", tick=False):
            payment.cancel()

        self.assertEqual(self.summary("July")[REVERSAL_REQUIRED]["total"], 0)
        self.assertEqual(self.summary("September")[REVERSAL_REQUIRED]["total"], 18)

        self.pay(invoice, 118, "2025-10-05")
        self.assertEqual(self.summary("September")[REVERSAL_REQUIRED]["total"], 18)

        self.link(create_itc_reversal_journal_entry, invoice, 9, "2025-09-30")
        self.assertEqual(self.summary("September")[REVERSAL_REQUIRED]["total"], 0)
        self.assertEqual(self.summary("October")[RECLAIM_AVAILABLE]["total"], 18)

    def test_invoice_paid_when_booked_after_day_180_is_reversed(self):
        """An Is Paid invoice booked after day 180 counts as paid by day 180, so nothing is reversed."""
        with time_machine.travel("2025-08-01", tick=False):
            invoice = create_purchase_invoice(
                is_in_state=1,
                bill_date="2025-01-10",
                is_paid=1,
                cash_bank_account="Cash - _TIRC",
                paid_amount=118,
            )

        self.gstin = invoice.company_gstin
        self.assertEqual(self.summary("August")[REVERSAL_REQUIRED]["total"], 18)

        self.link(create_itc_reversal_journal_entry, invoice, 9, "2025-08-31")
        self.assertEqual(self.summary("August")[RECLAIM_AVAILABLE]["total"], 18)

    def test_paid_share_is_reclaimed_in_the_month_of_payment(self):
        """A half-paid invoice gets no reclaim, or gets it in the month before the payment."""
        invoice = self.make_invoice()
        self.link(create_itc_reversal_journal_entry, invoice, 9, "2025-07-31")
        self.pay(invoice, 59, "2025-08-10")

        self.assertEqual(self.summary("July")[RECLAIM_AVAILABLE]["total"], 0)
        self.assertEqual(self.summary("August")[RECLAIM_AVAILABLE]["total"], 9)

        self.link(create_itc_reclaim_journal_entry, invoice, 4.5, "2025-08-31")
        self.assertEqual(self.summary("August")[RECLAIM_AVAILABLE]["total"], 0)
        self.assertEqual(self.summary("August")[REVERSAL_REQUIRED]["total"], 0)

        self.pay(invoice, 59, "2025-09-05")
        self.assertEqual(self.summary("September")[RECLAIM_AVAILABLE]["total"], 9)

    def test_reclaim_after_part_payments_in_paise(self):
        """An invoice paid in paise instalments stays unpaid, so its reversed ITC is never reclaimable."""
        invoice = self.make_invoice()
        self.link(create_itc_reversal_journal_entry, invoice, 9, "2025-07-15")
        self.pay(invoice, 8.04, "2025-08-05")
        self.pay(invoice, 109.96, "2025-08-06")

        self.assertEqual(self.summary("August")[RECLAIM_AVAILABLE]["total"], 18)

    def test_rule_42_43_reversal_is_not_reclaimable(self):
        """A linked rules 42 & 43 reversal shows as reclaimable once the invoice is paid."""
        invoice = self.make_invoice()
        self.pay(invoice, 118, "2025-02-01")
        self.link(
            create_itc_reversal_journal_entry,
            invoice,
            4,
            "2025-08-05",
            reversal_type="As per rules 42 & 43 of CGST Rules",
        )

        august = self.summary("August")
        self.assertEqual(august[ALREADY_REVERSED]["total"], 0)
        self.assertEqual(august[RECLAIM_AVAILABLE]["total"], 0)

    def test_rule_37_applies_to_itc_left_after_rule_42_43_reversal(self):
        """A rules 42 & 43 reversal counts towards Rule 37, so the unpaid share of the ITC still held is not reversed."""
        invoice = self.make_invoice()
        self.pay(invoice, 59, "2025-03-01")
        self.link(
            create_itc_reversal_journal_entry,
            invoice,
            3,
            "2025-02-10",
            reversal_type="As per rules 42 & 43 of CGST Rules",
        )

        # (18 - 6) x half unpaid
        self.assertEqual(self.summary("July")[REVERSAL_REQUIRED]["total"], 6)

        self.link(create_itc_reversal_journal_entry, invoice, 6, "2025-07-31")
        self.assertEqual(self.summary("July")[REVERSAL_REQUIRED]["total"], 0)
        self.assertEqual(self.summary("August")[RECLAIM_AVAILABLE]["total"], 6)

    def test_tax_heads_that_cancel_out_are_still_shown(self):
        """An entry moving +4.5 CGST and -4.5 SGST nets to zero and drops out of the summary."""
        invoice = self.make_invoice()
        self.pay(invoice, 59, "2025-03-01")
        self.link(create_itc_reversal_journal_entry, invoice, 4.5, "2025-07-31")
        self.pay(invoice, 59, "2025-08-10")

        gst_accounts = get_gst_accounts_by_type(COMPANY, "Input")
        with time_machine.travel("2025-08-20", tick=False):
            create_itc_reclaim_journal_entry(
                company_gstin=self.gstin,
                accounts=[
                    {
                        "account": gst_accounts.cgst_account,
                        "debit_in_account_currency": 4.5,
                        "reference_type": "Purchase Invoice",
                        "reference_name": invoice.name,
                    },
                    {
                        "account": gst_accounts.sgst_account,
                        "credit_in_account_currency": 4.5,
                        "reference_type": "Purchase Invoice",
                        "reference_name": invoice.name,
                    },
                ],
            )

        reclaimed = self.summary("August")[ALREADY_RECLAIMED]
        self.assertEqual(
            (reclaimed["no_of_invoices"], reclaimed["cgst"], reclaimed["sgst"], reclaimed["total"]),
            (1, 4.5, -4.5, 0),
        )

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
        self.assertEqual(self.summary("July")[REVERSAL_REQUIRED]["total"], 16.48)

    def test_rounded_down_invoice_is_reversed_in_full(self):
        """An unpaid invoice whose total was rounded down keeps a few paise of ITC unreversed."""
        with time_machine.travel("2025-01-10", tick=False):
            invoice = create_purchase_invoice(is_in_state=1, bill_date="2025-01-10", rate=100.3)

        self.gstin = invoice.company_gstin
        self.assertEqual((invoice.base_grand_total, invoice.base_rounded_total), (118.36, 118))
        self.assertEqual(self.summary("July")[REVERSAL_REQUIRED]["total"], 18.06)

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
        self.assertEqual(self.summary("July")[REVERSAL_REQUIRED]["total"], 9)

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

    def link(self, create_itc_entry, invoice, tax_amount, posting_date, reversal_type="Others"):
        with time_machine.travel(posting_date, tick=False):
            entry = create_itc_entry(tax_amount=tax_amount, company_gstin=self.gstin, do_not_submit=True)
            if entry.voucher_type == "Reversal Of ITC":
                entry.ineligibility_reason = reversal_type

            for row in entry.accounts[1:]:
                row.reference_type = "Purchase Invoice"
                row.reference_name = invoice.name

            entry.submit()

    def summary(self, month):
        month_start = getdate(f"2025-{get_period(month)[0]:02d}-01")
        report = frappe._dict(
            company=COMPANY,
            company_gstin=self.gstin,
            month_start=month_start,
            month_end=get_last_day(month_start),
            return_period=get_period(month, "2025"),
        )
        rows = get_rows_for_period_basis(get_invoice_rows(report), CLAIM_PERIOD_BASIS)
        return {row["description"]: row for row in get_summary(rows)}
