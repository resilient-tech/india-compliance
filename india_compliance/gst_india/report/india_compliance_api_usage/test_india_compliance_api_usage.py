# Copyright (c) 2026, Resilient Tech and contributors
# For license information, please see license.txt

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, getdate

from india_compliance.gst_india.report.india_compliance_api_usage.india_compliance_api_usage import (
    execute,
)


class TestIndiaComplianceAPIUsage(IntegrationTestCase):
    def run_report(self, report_by):
        _columns, data = execute(
            frappe._dict(
                from_date=getdate(),
                to_date=add_to_date(getdate(), days=1),
                report_by=report_by,
            )
        )
        return data

    def test_api_usage_leaves_out_other_services(self):
        report_bys = ("Endpoint", "Date", "Linked Document")
        data_before = {report_by: self.run_report(report_by) for report_by in report_bys}

        frappe.get_doc(
            {
                "doctype": "Integration Request",
                "integration_request_service": "Other App",
                "url": "https://api.example.com/payout",
                "reference_doctype": "Sales Invoice",
                "reference_docname": "OTHER-APP-INVOICE",
            }
        ).insert(ignore_permissions=True, ignore_links=True)

        for report_by in report_bys:
            with self.subTest(report_by=report_by):
                self.assertCountEqual(self.run_report(report_by), data_before[report_by])
