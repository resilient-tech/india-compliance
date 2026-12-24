# Copyright (c) 2026, Resilient Tech and contributors
# For license information, please see license.txt

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import getdate

from india_compliance.gst_india.api_classes.api_url import API_URL, FALLBACK_API_URL
from india_compliance.gst_india.api_classes.base import BASE_URL
from india_compliance.gst_india.report.india_compliance_api_usage.india_compliance_api_usage import (
    execute,
)


class TestIndiaComplianceAPIUsage(FrappeTestCase):
    def run_report(self, report_by):
        _columns, data = execute(
            frappe._dict(
                from_date=getdate(),
                to_date=getdate(),
                report_by=report_by,
            )
        )
        return data

    def test_api_usage_counts_only_india_compliance_requests(self):
        # baseline
        requests_before = sum(row["api_requests_count"] for row in self.run_report("Date"))

        # insert
        for service, url, docname in (
            ("India Compliance API", f"{BASE_URL}/test/api-usage", "IC-USAGE-INVOICE"),
            ("India Compliance API", f"{API_URL}/gst/gstin/24AUTPV8831F1ZZ/usage", "IC-USAGE-INVOICE"),
            (
                "India Compliance API",
                f"{FALLBACK_API_URL}/gst/gstin/24AAUPV7468F1ZW/usage",
                "IC-USAGE-INVOICE",
            ),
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
        endpoints = {row["endpoint"]: row["api_requests_count"] for row in self.run_report("Endpoint")}
        self.assertEqual(endpoints["/test/api-usage"], 1)
        self.assertEqual(endpoints["/gst/gstin/{gstin}/usage"], 2)
        self.assertNotIn("https://api.example.com/payout", endpoints)

        documents = [row["reference_docname"] for row in self.run_report("Linked Document")]
        self.assertIn("IC-USAGE-INVOICE", documents)
        self.assertNotIn("OTHER-APP-INVOICE", documents)

        requests_after = sum(row["api_requests_count"] for row in self.run_report("Date"))
        self.assertEqual(requests_after, requests_before + 3)
