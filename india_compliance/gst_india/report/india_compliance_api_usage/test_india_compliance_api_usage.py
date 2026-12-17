# Copyright (c) 2026, Resilient Tech and contributors
# For license information, please see license.txt

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import getdate

from india_compliance.gst_india.report.india_compliance_api_usage.india_compliance_api_usage import (
    execute,
)


class TestIndiaComplianceAPIUsage(IntegrationTestCase):
    def run_report(self, report_by):
        _columns, data = execute(
            frappe._dict(
                from_date=getdate(),
                to_date=getdate(),
                report_by=report_by,
            )
        )
        return data

<<<<<<< HEAD
    def test_api_usage_leaves_out_other_services(self):
        report_bys = ("Endpoint", "Date", "Linked Document")
        data_before = {report_by: self.run_report(report_by) for report_by in report_bys}
=======
    @responses.activate
    def test_api_usage_for_generated_e_invoice(self):
        test_data = self.e_invoice_test_data.get("goods_item_with_ewaybill")
        invoice = create_sales_invoice(**test_data.get("kwargs"), qty=1000, is_in_state=True)

        self._mock_e_invoice_response(data=test_data)
        generate_e_invoice(invoice.name)

        request = frappe.get_doc(
            "Integration Request",
            {"reference_doctype": "Sales Invoice", "reference_docname": invoice.name},
        )

        endpoint = request.url.replace(BASE_URL, "")
        row = next(row for row in self.run_report("Endpoint") if row["endpoint"] == endpoint)
        self.assertGreaterEqual(row["api_requests_count"], 1)

        row = next(row for row in self.run_report("Date") if str(row["date"]) == str(getdate()))
        self.assertGreaterEqual(row["api_requests_count"], 1)

        row = next(
            row for row in self.run_report("Linked Document") if row["reference_docname"] == invoice.name
        )
        self.assertEqual(row["reference_doctype"], "Sales Invoice")
        self.assertGreaterEqual(row["api_requests_count"], 1)

    def test_api_usage_counts_only_india_compliance_requests(self):
        # baseline
        requests_before = sum(row["api_requests_count"] for row in self.run_report("Date"))
>>>>>>> d69ab9c (test(reports): check API Usage still counts India Compliance requests)

        # insert
        for service, url, docname in (
            ("India Compliance API", f"{BASE_URL}/test/api-usage", "IC-USAGE-INVOICE"),
            ("Other App", "https://api.example.com/payout", "OTHER-APP-INVOICE"),
        ):
            frappe.get_doc(
                {
                    "doctype": "Integration Request",
                    "integration_request_service": service,
                    "url": url,
                    "reference_doctype": "Sales Invoice",
                    "reference_docname": docname,
                }
            ).insert(ignore_permissions=True, ignore_links=True)

        # check
        endpoints = [row["endpoint"] for row in self.run_report("Endpoint")]
        self.assertIn("/test/api-usage", endpoints)
        self.assertNotIn("https://api.example.com/payout", endpoints)

        documents = [row["reference_docname"] for row in self.run_report("Linked Document")]
        self.assertIn("IC-USAGE-INVOICE", documents)
        self.assertNotIn("OTHER-APP-INVOICE", documents)

        requests_after = sum(row["api_requests_count"] for row in self.run_report("Date"))
        self.assertEqual(requests_after, requests_before + 1)
