# Copyright (c) 2026, Resilient Tech and contributors
# For license information, please see license.txt

import frappe
import responses
from frappe.tests import IntegrationTestCase
from frappe.utils import getdate

from india_compliance.gst_india.report.e_invoice_summary.e_invoice_summary import execute
from india_compliance.gst_india.utils.e_invoice import generate_e_invoice
from india_compliance.gst_india.utils.test_e_invoice import EInvoiceTestMixin
from india_compliance.gst_india.utils.tests import create_purchase_invoice, create_sales_invoice


class TestEInvoiceSummary(EInvoiceTestMixin, IntegrationTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        frappe.db.set_single_value("GST Settings", "e_invoice_from_pi_applicable_from", "2021-01-01")

    def run_report(self, with_columns=False, **filters):
        columns, data = execute(
            frappe._dict(
                company="_Test Indian Registered Company",
                from_date=getdate(),
                to_date=getdate(),
                **filters,
            )
        )
        return (columns, data) if with_columns else data

    @responses.activate
    def test_generated_invoice_is_reported_with_its_log(self):
        test_data = self.e_invoice_test_data.get("goods_item_with_ewaybill")
        invoice = create_sales_invoice(**test_data.get("kwargs"), qty=1000, is_in_state=True)

        self._mock_e_invoice_response(data=test_data)
        generate_e_invoice(invoice.name)

        row = next(row for row in self.run_report() if row["invoice"] == invoice.name)

        result = test_data.get("response_data").get("result")
        self.assertEqual(row["einvoice_status"], "Generated")
        self.assertEqual(row["irn"], result.get("Irn"))
        self.assertEqual(row["docstatus"], "Submitted")
        self.assertEqual(row["is_return"], "N")
        # comes from the joined e-Invoice Log
        self.assertEqual(row["acknowledgement_number"], str(result.get("AckNo")))

    @responses.activate
    def test_status_filter(self):
        test_data = self.e_invoice_test_data.get("goods_item_with_ewaybill")
        invoice = create_sales_invoice(**test_data.get("kwargs"), qty=1000, is_in_state=True)

        self._mock_e_invoice_response(data=test_data)
        generate_e_invoice(invoice.name)

        rows = self.run_report(status="Generated")
        self.assertIn(invoice.name, {row["invoice"] for row in rows})
        self.assertEqual({"Generated"}, {row["einvoice_status"] for row in rows})

        # the site may hold other cancelled invoices; this one must not be among them
        cancelled = self.run_report(status="Cancelled")
        self.assertNotIn(invoice.name, {row["invoice"] for row in cancelled})
        self.assertLessEqual({row["einvoice_status"] for row in cancelled}, {"Cancelled"})

    @responses.activate
    def test_self_invoice_in_report_and_cards(self):
        sales_invoice = create_sales_invoice(qty=1000, is_in_state=True)
        test_data = self.e_invoice_test_data.rcm_domestic
        self_invoice = create_purchase_invoice(**test_data.get("kwargs"))

        # both voucher types by default, each with its own party
        rows = {(row.voucher_type, row.invoice): row for row in self.run_report(status="Pending")}
        self.assertDocumentEqual(
            {"party": "_Test Unregistered Supplier", "party_type": "Supplier", "einvoice_status": "Pending"},
            rows[("Purchase Invoice", self_invoice.name)],
        )
        self.assertEqual(rows[("Sales Invoice", sales_invoice.name)].party_type, "Customer")

        # one voucher type: Sales Invoice keeps its columns
        columns, rows = self.run_report(with_columns=True, voucher_type="Sales Invoice")
        self.assertEqual(
            [column["fieldname"] for column in columns],
            [
                "posting_date",
                "sales_invoice",
                "einvoice_status",
                "customer",
                "is_return",
                "acknowledgement_number",
                "acknowledged_on",
                "irn",
                "base_grand_total",
                "docstatus",
            ],
        )
        self.assertEqual({"Sales Invoice"}, {row.voucher_type for row in rows})

        rows = self.run_report(voucher_type="Purchase Invoice")
        self.assertIn(self_invoice.name, {row.purchase_invoice for row in rows})
        self.assertEqual({"Purchase Invoice"}, {row.voucher_type for row in rows})

        # a party filter keeps only that party's voucher type
        rows = self.run_report(supplier="_Test Unregistered Supplier")
        self.assertIn(self_invoice.name, {row.invoice for row in rows})
        self.assertEqual({"Purchase Invoice"}, {row.voucher_type for row in rows})
        self.assertEqual(
            {"Sales Invoice"},
            {row.voucher_type for row in self.run_report(customer="_Test Registered Customer")},
        )

        self.assertRaises(frappe.ValidationError, self.run_report, voucher_type="Journal Entry")

        # invoices that need no IRN show only when their status or all invoices are asked for
        purchase_invoice = create_purchase_invoice()
        b2c_invoice = create_sales_invoice(customer="_Test Unregistered Customer")
        not_applicable = {purchase_invoice.name, b2c_invoice.name}
        self.assertFalse(not_applicable & {row.invoice for row in self.run_report()})
        self.assertLessEqual(
            not_applicable, {row.invoice for row in self.run_report(status="Not Applicable")}
        )
        self.assertLessEqual(
            not_applicable | {sales_invoice.name, self_invoice.name},
            {row.invoice for row in self.run_report(show_not_applicable=1)},
        )

        # rows follow the user's permissions: this user may see only the registered supplier
        test_user = frappe.get_doc("User", {"email": "test@example.com"})
        test_user.add_roles("Accounts User")
        self.addCleanup(test_user.remove_roles, "Accounts User")
        self.addCleanup(frappe.clear_cache, user=test_user.name)
        frappe.get_doc(
            {
                "doctype": "User Permission",
                "user": test_user.name,
                "allow": "Supplier",
                "for_value": "_Test Registered Supplier",
            }
        ).insert(ignore_permissions=True)
        frappe.clear_cache(user=test_user.name)

        with self.set_user(test_user.name):
            invoices = {row.invoice for row in self.run_report()}
            self.assertNotIn(self_invoice.name, invoices)
            self.assertIn(sales_invoice.name, invoices)
            self.assertIn(
                purchase_invoice.name, {row.invoice for row in self.run_report(status="Not Applicable")}
            )

        # the card counts both voucher types and opens the report on the counted dates
        card_settings = frappe.get_file_json(
            frappe.get_app_path(
                "india_compliance",
                "gst_india",
                "number_card",
                "pending_e_invoices",
                "pending_e_invoices.json",
            )
        )
        card = frappe.get_attr(card_settings["method"])(card_settings["filters_json"])
        filters = frappe.parse_json(card_settings["filters_json"])
        posting_dates = [
            *frappe.get_all("Sales Invoice", filters, pluck="posting_date"),
            *frappe.get_all("Purchase Invoice", filters, pluck="posting_date"),
        ]
        self.assertEqual(card["value"], len(posting_dates))
        self.assertEqual(card["route"], ["query-report", "e-Invoice Summary"])
        self.assertEqual(
            card["route_options"],
            {"status": "Pending", "from_date": min(posting_dates), "to_date": max(posting_dates)},
        )

        # generated: the self-invoice row reads its log
        self._mock_e_invoice_response(data=test_data)
        generate_e_invoice(self_invoice.name, doctype="Purchase Invoice")
        row = next(
            row
            for row in self.run_report(voucher_type="Purchase Invoice")
            if row.invoice == self_invoice.name
        )
        result = test_data.get("response_data").get("result")
        self.assertDocumentEqual(
            {"einvoice_status": "Generated", "acknowledgement_number": str(result.get("AckNo"))}, row
        )
