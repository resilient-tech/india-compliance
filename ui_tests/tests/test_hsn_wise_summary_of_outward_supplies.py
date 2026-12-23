from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import frappe
import pytest
from frappe.utils import get_system_timezone

from ui_tests.base import UITest
from ui_tests.conftest import USER

REPORT = "HSN-wise-summary of outward supplies"
COMPANY = "_Test Indian Registered Company"

# GSTR-1 splits the HSN summary into B2B and B2C from May 2025
LAST_MONTH_SPLIT = [
    # today, bifurcate_hsn
    ("2025-05-31", 0),
    ("2025-06-01", 1),
]


class TestHSNWiseSummaryOfOutwardSupplies(UITest):
    @classmethod
    def setup_class(cls):
        cls.time_zone = frappe.db.get_value("User", USER, "time_zone") or get_system_timezone()
        cls.gstin = frappe.db.get_value("Company", COMPANY, "gstin")

    # now_date(true) mixes the browser's date with the desk's, so keep both in one zone
    @pytest.fixture
    def browser_context_args(self, browser_context_args: dict) -> dict:
        return {**browser_context_args, "timezone_id": self.time_zone}

    @pytest.mark.parametrize("today, bifurcate_hsn", LAST_MONTH_SPLIT)
    def test_bifurcate_box_follows_the_default_from_date(self, today, bifurcate_hsn):
        noon = datetime.combine(date.fromisoformat(today), time(12), ZoneInfo(self.time_zone))
        self.page.clock.install(time=noon)

        report = self.open_report(REPORT)

        assert report.get_filter_value("bifurcate_hsn") == bifurcate_hsn

    def test_from_date_sets_the_box_and_runs_the_report(self):
        report = self.open_report(
            REPORT,
            {
                "company": COMPANY,
                "company_gstin": self.gstin,
                "from_date": "2026-11-01",
                "to_date": "2026-11-30",
            },
        )
        assert report.get_filter_value("bifurcate_hsn") == 1

        # set_filters fails unless the report runs again, also when the box keeps its value
        report.set_filters({"from_date": "2026-10-01"})
        assert report.get_filter_value("bifurcate_hsn") == 1

        # the load has no run left in flight by now
        report.set_filters({"from_date": "2026-09-01"})
        assert report.get_filter_value("bifurcate_hsn") == 1

        report.set_filters({"from_date": "2025-04-01"})
        assert report.get_filter_value("bifurcate_hsn") == 0
