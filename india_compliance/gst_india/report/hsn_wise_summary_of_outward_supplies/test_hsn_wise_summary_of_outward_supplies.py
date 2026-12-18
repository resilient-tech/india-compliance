# Copyright (c) 2021, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import json
import re
from unittest import TestCase

import frappe
from frappe.tests.utils import change_settings

from india_compliance.gst_india.report.hsn_wise_summary_of_outward_supplies.hsn_wise_summary_of_outward_supplies import (
    execute as run_report,
)
from india_compliance.gst_india.report.hsn_wise_summary_of_outward_supplies.hsn_wise_summary_of_outward_supplies import (
    get_hsn_wise_json_data,
    get_json,
)
from india_compliance.gst_india.utils.tests import append_item, create_sales_invoice


class TestHSNWiseSummaryReport(TestCase):
    @classmethod
    def setUpClass(cls):
        pass

    @classmethod
    def tearDownClass(cls):
        frappe.db.rollback()

    def setUp(self):
        frappe.db.delete("Sales Invoice", filters={"company": "_Test Indian Registered Company"})

    def test_gstin_not_belonging_to_company_throws(self):
        filters = {
            "company": "_Test Indian Registered Company",
            "company_gstin": "29AABCT1332L1ZA",
            "from_date": frappe.utils.getdate(),
            "to_date": frappe.utils.getdate(),
        }

        self.assertRaisesRegex(frappe.ValidationError, "does not belong to", run_report, filters)

    def test_report_without_company_gstin_throws(self):
        filters = {
            "company": "_Test Indian Registered Company",
            "from_date": frappe.utils.getdate(),
            "to_date": frappe.utils.getdate(),
        }

        self.assertRaisesRegex(frappe.ValidationError, "Please select Company GSTIN", run_report, filters)

    def test_hsn_summary_for_invoice_with_duplicate_items(self):
        si_one = create_sales_invoice(do_not_save=1, is_in_state=True, gst_hsn_code="61149090")
        append_item(si_one, frappe._dict(gst_hsn_code="61149090", uom="Box"))
        append_item(si_one, frappe._dict(gst_hsn_code="61149090", uom="Litre"))
        si_one.submit()

        si_two = create_sales_invoice(do_not_save=1, is_in_state=True, gst_hsn_code="61149090")
        append_item(si_two, frappe._dict(gst_hsn_code="61149090", uom="Box"))
        append_item(si_two, frappe._dict(gst_hsn_code="61149090", uom="Litre"))

        si_two.submit()

        _, data = run_report(
            filters=frappe._dict(
                {
                    "company": "_Test Indian Registered Company",
                    "company_gstin": si_one.company_gstin,
                    "from_date": si_one.posting_date,
                    "to_date": si_one.posting_date,
                }
            )
        )

        filtered_rows = [row for row in data if row["hsn_code"] == "61149090"]
        self.assertTrue(filtered_rows)

        hsn_row = filtered_rows[0]
        self.assertEqual(hsn_row["quantity"], 2.0)
        self.assertEqual(hsn_row["total_taxable_value"], 200)
        self.assertEqual(hsn_row["document_value"], 236)  # 2 * 1.18 * 100

    def test_hsn_filter_shows_only_that_hsn(self):
        invoice = create_sales_invoice(do_not_save=1, is_in_state=True, gst_hsn_code="61149090")
        append_item(invoice, frappe._dict(gst_hsn_code="999900", rate=50))
        invoice.submit()

        filters = frappe._dict(
            company="_Test Indian Registered Company",
            company_gstin=invoice.company_gstin,
            from_date=invoice.posting_date,
            to_date=invoice.posting_date,
        )
        _, all_rows = run_report(filters)
        filters.gst_hsn_code = "61149090"
        _, filtered_rows = run_report(filters)

        self.assertEqual({row["hsn_code"] for row in all_rows}, {"61149090", "999900"})
        self.assertEqual(filtered_rows, [row for row in all_rows if row["hsn_code"] == "61149090"])

        hsn_json = get_json(
            json.dumps(filters, default=str),
            "HSN-wise-summary of outward supplies",
            json.dumps(filtered_rows),
        )
        self.assertEqual([row["hsn_sc"] for row in hsn_json["data"]["hsn"]["data"]], ["61149090"])

    def test_json_matches_report_for_bifurcate_box(self):
        invoice = create_sales_invoice(is_in_state=True, gst_hsn_code="61149090")
        create_sales_invoice(
            customer="_Test Unregistered Customer", is_in_state=True, gst_hsn_code="61149090"
        )

        cases = (
            # the desk sends no bifurcate_hsn while the box is unticked
            ({}, ["HSN Summary"], {"data": ["61149090"]}),
            ({"bifurcate_hsn": 1}, ["B2B", "B2C"], {"hsn_b2b": ["61149090"], "hsn_b2c": ["61149090"]}),
        )
        for box, invoice_types, json_sections in cases:
            with self.subTest(box=box):
                filters = frappe._dict(
                    company="_Test Indian Registered Company",
                    company_gstin=invoice.company_gstin,
                    from_date=invoice.posting_date,
                    to_date=invoice.posting_date,
                    **box,
                )
                sent_filters = json.dumps(filters, default=str)

                columns, data = run_report(filters)
                invoice_type = next(column for column in columns if column["fieldname"] == "invoice_type")
                self.assertEqual(invoice_type["hidden"], not box)
                self.assertEqual(sorted(row["invoice_type"] for row in data), invoice_types)

                hsn_json = get_json(sent_filters, "HSN-wise-summary of outward supplies", json.dumps(data))
                self.assertEqual(
                    {
                        section: [row["hsn_sc"] for row in rows]
                        for section, rows in hsn_json["data"]["hsn"].items()
                    },
                    json_sections,
                )

    @change_settings("GST Settings", {"validate_hsn_code": 0})
    def test_json_upload_for_missing_hsn_code(self):
        frappe.db.set_value(
            "Item", "_Test Trading Goods 1", "gst_hsn_code", ""
        )  # Avoid fetching of hsn code from item
        si = create_sales_invoice()

        filters = frappe._dict(
            {
                "company": "_Test Indian Registered Company",
                "company_gstin": si.company_gstin,
                "from_date": si.posting_date,
                "to_date": si.posting_date,
            }
        )

        _, data = run_report(filters)

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(GST HSN Code is missing in one or more invoices*)"),
            get_hsn_wise_json_data,
            report_data=data,
            filters=filters,
        )
