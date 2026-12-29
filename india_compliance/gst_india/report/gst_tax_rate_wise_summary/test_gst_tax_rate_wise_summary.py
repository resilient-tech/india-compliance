# Copyright (c) 2026, Resilient Tech and contributors
# For license information, please see license.txt

import frappe
from frappe.tests import IntegrationTestCase, change_settings
from frappe.utils import getdate

from india_compliance.gst_india.doctype.bill_of_entry.bill_of_entry import (
    make_bill_of_entry,
)
from india_compliance.gst_india.report.gst_tax_rate_wise_summary.gst_tax_rate_wise_summary import (
    execute,
)
from india_compliance.gst_india.utils.tests import (
    _append_taxes,
    create_purchase_invoice,
    create_sales_invoice,
)

COMPANY = "_Test Indian Registered Company"


class TestGSTTaxRateWiseSummary(IntegrationTestCase):
    """One row per tax rate, aggregated over the vouchers of the period."""

    def setUp(self):
        for doctype in ("Sales Invoice", "Purchase Invoice", "Bill of Entry"):
            frappe.db.delete(doctype, filters={"company": COMPANY})

    def run_report(self, voucher_type):
        _columns, data = execute(
            frappe._dict(
                company=COMPANY,
                date_range=[getdate(), getdate()],
                voucher_type=voucher_type,
            )
        )
        return data

    def test_sales_invoice_grouped_by_rate(self):
        create_sales_invoice(is_in_state=1, qty=1, rate=1000)

        rows = self.run_report("Sales Invoice")

        self.assertTrue(rows, "expected a row for the invoice just raised")
        row = next(row for row in rows if row.get("tax_rate") == 18.0)
        self.assertEqual(row["taxable_value"], 1000)
        self.assertEqual(row["cgst_amount"], 90)
        self.assertEqual(row["sgst_amount"], 90)

    def test_rows_sorted_by_rate(self):
        # 10% is not a GST rate, but such an invoice can be submitted
        # an invoice older than the app has no GST Treatment
        for rate, treatment in ((18, "Taxable"), (10, "Taxable"), (5, ""), (12, None)):
            invoice = create_sales_invoice(do_not_save=1)
            _append_taxes(invoice, ["CGST", "SGST"], rate=rate / 2)
            invoice.submit()
            frappe.db.set_value("Sales Invoice Item", {"parent": invoice.name}, "gst_treatment", treatment)

        for template in ("Exempted - _TIRC", "Nil-Rated - _TIRC"):
            create_sales_invoice(item_tax_template=template, is_in_state=1)

        rows = self.run_report("Sales Invoice")

        self.assertEqual(
            [row["description"] for row in rows],
            ["5.0 %", "10.0 %", "12.0 %", "18.0 %", "Nil-Rated", "Exempted"],
        )

    def test_purchase_invoice_grouped_by_rate(self):
        create_purchase_invoice(is_in_state=1, qty=1, rate=1000)

        rows = self.run_report("Purchase Invoice")

        row = next(row for row in rows if row.get("tax_rate") == 18.0)
        self.assertEqual(row["taxable_value"], 1000)

    @change_settings("GST Settings", {"enable_overseas_transactions": 1})
    def test_import_counted_once_from_boe(self):
        pi = create_purchase_invoice(supplier="_Test Foreign Supplier", update_stock=1)

        boe = make_bill_of_entry(pi.name)
        boe.items[0].customs_duty = 100
        boe.bill_of_entry_no = "BOE-RATE-001"
        boe.bill_of_entry_date = getdate()
        boe.save()
        boe.submit()

        rows = self.run_report("Purchase Invoice")

        self.assertEqual(
            [(row["tax_rate"], row["taxable_value"], row["igst_amount"]) for row in rows],
            [(18.0, 200.0, 36.0)],
        )

    def test_out_of_scope_invoices_left_out(self):
        for voucher_type, create_invoice in (
            ("Sales Invoice", create_sales_invoice),
            ("Purchase Invoice", create_purchase_invoice),
        ):
            create_invoice(is_in_state=1, qty=1, rate=1000)
            create_invoice(qty=1, rate=500, is_out_of_scope_of_gst=1)

            rows = self.run_report(voucher_type)

            self.assertEqual(sum(row["taxable_value"] for row in rows), 1000)
