from typing import ClassVar

import frappe

COMPANY = "_Test Indian Registered Company"
OTHER_COMPANY = "_Test Indian Unregistered Company"


class SubSectionFilterTests:
    """Tests shared by the reports whose Sub Section filter clears Invoice Sub Category."""

    REPORT: str

    def test_sub_section_runs_the_report(self):
        report = self.open_report(self.REPORT, {"company": COMPANY, "company_gstin": get_company_gstin()})

        # set_filters fails unless the report runs again, also with no sub category to clear
        report.set_filters({"sub_section": "5"})

        # the load has no run left in flight by now
        report.set_filters({"sub_section": "4"})

        report.set_filters({"invoice_sub_category": ["Nil-Rated"]})
        report.set_filters({"sub_section": "5"})
        assert report.get_filter_value("invoice_sub_category") == []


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
