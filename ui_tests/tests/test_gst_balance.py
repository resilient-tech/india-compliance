from frappe.utils import add_days
from playwright.sync_api import expect

from india_compliance.gst_india.utils import get_all_gst_accounts
from ui_tests.base import UITest

REPORT = "GST Balance"
COMPANY = "_Test Indian Registered Company"


class TestGSTBalance(UITest):
    @classmethod
    def setup_class(cls):
        cls.gst_accounts = get_all_gst_accounts(COMPANY)

    def test_summary_runs_with_a_to_date_before_the_hidden_from_date(self):
        report = self.open_report(REPORT, {"company": COMPANY})
        from_date_filter = report.get_filter("from_date")
        expect(from_date_filter).to_be_visible()

        report.set_filters({"show_summary": 1})
        expect(from_date_filter).to_be_hidden()

        from_date = report.get_filter_value("from_date")
        report.set_filters({"to_date": add_days(from_date, -1)})

        accounts = [row["account"] for row in report.get_rows()]
        assert accounts == self.gst_accounts
