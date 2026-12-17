# Copyright (c) 2026, Resilient Tech and contributors
# For license information, please see license.txt

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, flt, getdate

from india_compliance.gst_india.report.gst_balance.gst_balance import execute
from india_compliance.gst_india.utils import get_gst_accounts_by_type
from india_compliance.gst_india.utils.tests import create_sales_invoice

COMPANY = "_Test Indian Registered Company"
COMPANY_GSTIN = "24AAQCA8719H1ZC"
SECOND_GSTIN = "24AAQCA8719H3ZA"  # _Test ISD Recipient-Billing, another address of COMPANY


class TestGSTBalance(IntegrationTestCase):
    def setUp(self):
        frappe.db.delete("Sales Invoice", filters={"company": COMPANY})

        self.output_accounts = get_gst_accounts_by_type(COMPANY, "Output")

    def run_report(self, show_summary=0, company=COMPANY, **filters):
        report_filters = frappe._dict(
            company=company,
            from_date=add_to_date(getdate(), days=-1),
            to_date=getdate(),
            show_summary=show_summary,
        )
        report_filters.update(filters)
        return execute(report_filters)

    def closing_balance(self, account, **filters):
        """Net closing credit for `account`, or 0 if the report has no row for it."""
        row = next(
            (row for row in self.run_report(**filters)[1] if row.get("account") == account),
            None,
        )
        self.assertIsNotNone(row, f"expected a row for {account}")
        return flt(row.get("closing_credit")) - flt(row.get("closing_debit"))

    def summary_balance(self, account, gstin):
        row = next(row for row in self.run_report(show_summary=1)[1] if row.account == account)
        return -flt(row[f"gstin_{gstin}"])

    def test_trial_balance_reports_the_invoice_tax(self):
        cgst_account = self.output_accounts.cgst_account
        before = self.closing_balance(cgst_account)

        create_sales_invoice(is_in_state=1, qty=1, rate=1000)

        self.assertEqual(self.closing_balance(cgst_account) - before, 90)

    def test_summary_mode(self):
        create_sales_invoice(is_in_state=1, qty=1, rate=1000)

        rows = self.run_report(show_summary=1)[1]

        self.assertTrue(rows)

    def test_from_date_checked_only_where_it_is_shown(self):
        from_date = add_to_date(getdate(), days=1)

        self.assertTrue(self.run_report(show_summary=1, from_date=from_date)[1])
        self.assertRaisesRegex(
            frappe.ValidationError, "cannot be greater than", self.run_report, from_date=from_date
        )

    def test_company_without_gst_accounts_returns_no_rows(self):
        for show_summary in (0, 1):
            self.assertEqual(self.run_report(show_summary, company="_Test Foreign Company")[1], [])

    def test_balances_are_split_by_company_gstin(self):
        cgst_account = self.output_accounts.cgst_account
        before = {
            gstin: self.closing_balance(cgst_account, company_gstin=gstin)
            for gstin in (COMPANY_GSTIN, SECOND_GSTIN)
        }
        summary_before = self.summary_balance(cgst_account, SECOND_GSTIN)

        invoice = create_sales_invoice(
            is_in_state=1, qty=1, rate=1000, company_address="_Test ISD Recipient-Billing"
        )
        self.assertEqual(invoice.company_gstin, SECOND_GSTIN)

        self.assertEqual(
            self.closing_balance(cgst_account, company_gstin=SECOND_GSTIN) - before[SECOND_GSTIN], 90
        )
        self.assertEqual(
            self.closing_balance(cgst_account, company_gstin=COMPANY_GSTIN), before[COMPANY_GSTIN]
        )
        self.assertEqual(self.summary_balance(cgst_account, SECOND_GSTIN) - summary_before, 90)

    def test_missing_company_gstin_warns_without_blocking(self):
        cgst_account = self.output_accounts.cgst_account
        before = self.closing_balance(cgst_account)
        filtered_before = self.closing_balance(cgst_account, company_gstin=COMPANY_GSTIN)
        summary_before = self.summary_balance(cgst_account, COMPANY_GSTIN)

        invoice = create_sales_invoice(is_in_state=1, qty=1, rate=1000)
        frappe.db.set_value("GL Entry", {"voucher_no": invoice.name}, "company_gstin", None)

        _columns, data, message = self.run_report()
        self.assertTrue(data)
        self.assertEqual(self.closing_balance(cgst_account) - before, 90)
        self.assertIn("no Company GSTIN", message)

        _columns, data, message = self.run_report(company_gstin=COMPANY_GSTIN)
        self.assertTrue(data)
        self.assertEqual(self.closing_balance(cgst_account, company_gstin=COMPANY_GSTIN), filtered_before)
        self.assertIn("no Company GSTIN", message)

        _columns, data, message = self.run_report(show_summary=1)
        self.assertTrue(data)
        self.assertEqual(self.summary_balance(cgst_account, COMPANY_GSTIN), summary_before)
        self.assertIn("no Company GSTIN", message)

        _columns, data, message = self.run_report(
            from_date=add_to_date(getdate(), days=1), to_date=add_to_date(getdate(), days=1)
        )
        self.assertIn("no Company GSTIN", message)

        _columns, data, message = self.run_report(
            from_date=add_to_date(getdate(), days=-2), to_date=add_to_date(getdate(), days=-1)
        )
        self.assertIsNone(message)
