from ui_tests.base import UITest
from ui_tests.utils.report import COMPANY, CompanyFilterTests


class TestGSTSalesRegister(CompanyFilterTests, UITest):
    REPORT = "GST Sales Register"

    def test_invoice_category_sets_the_sub_category_and_runs_the_report(self):
        report = self.open_report(self.REPORT, {"company": COMPANY, "summary_by": "Summary by HSN"})

        report.set_filters({"invoice_category": "B2C (Large)"})
        assert report.get_filter_value("invoice_sub_category") == "B2C (Large)"

        report.set_filters({"invoice_category": "Exports"})
        assert report.get_filter_value("invoice_sub_category") == ""

        # no sub category left to clear, so the report runs all the same
        report.set_filters({"invoice_category": "B2B, SEZ, DE"})
        assert report.get_filter_value("invoice_sub_category") == ""
