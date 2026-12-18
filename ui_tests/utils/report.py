from typing import ClassVar

import frappe

COMPANY = "_Test Indian Registered Company"
OTHER_COMPANY = "_Test Indian Unregistered Company"


class CompanyFilterTests:
    """Tests shared by the reports whose Company filter clears Company GSTIN."""

    REPORT: str
    # required filters without a default
    FILTERS: ClassVar[dict] = {}

    def test_company_clears_the_gstin_and_runs_the_report(self):
        filters = {**self.FILTERS, "company": COMPANY, "company_gstin": get_company_gstin()}
        report = self.open_report(self.REPORT, filters)

        report.set_filters({"company": OTHER_COMPANY})
        assert report.get_filter_value("company_gstin") == ""

        # no GSTIN left to clear, so the report runs all the same
        report.set_filters({"company": COMPANY})


def get_company_gstin():
    return frappe.db.get_value("Company", COMPANY, "gstin")
