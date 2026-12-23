from datetime import date, datetime, time
from typing import ClassVar
from zoneinfo import ZoneInfo

import frappe
import pytest
from frappe.utils import get_system_timezone

from ui_tests.base import UITest
from ui_tests.conftest import USER
from ui_tests.utils.report import CompanyFilterTests

REPORT = "GST Job Work Stock Movement"

# Law: Rule 45(3) CGST Rules; ITC-04 half years run April to September and October to March
LAST_HALF_YEAR = [
    # today, from date, to date
    ("2026-01-01", "2025-04-01", "2025-09-30"),
    ("2026-03-31", "2025-04-01", "2025-09-30"),
    ("2026-04-01", "2025-10-01", "2026-03-31"),
    ("2026-09-30", "2025-10-01", "2026-03-31"),
    ("2026-10-01", "2026-04-01", "2026-09-30"),
    ("2026-12-31", "2026-04-01", "2026-09-30"),
]


class TestGSTJobWorkStockMovement(CompanyFilterTests, UITest):
    REPORT = REPORT
    FILTERS: ClassVar[dict] = {"category": "Sent for Job Work (Table 4)"}

    @classmethod
    def setup_class(cls):
        # frappe.datetime.now_date() reads today in the user's time zone, else the system's
        cls.time_zone = frappe.db.get_value("User", USER, "time_zone") or get_system_timezone()

    # now_date(true) mixes the browser's date with the desk's, so keep both in one zone
    @pytest.fixture
    def browser_context_args(self, browser_context_args: dict) -> dict:
        return {**browser_context_args, "timezone_id": self.time_zone}

    @pytest.mark.parametrize("today, from_date, to_date", LAST_HALF_YEAR)
    def test_dates_default_to_the_last_half_year(self, today, from_date, to_date):
        # noon, so the running clock stays on that day
        noon = datetime.combine(date.fromisoformat(today), time(12), ZoneInfo(self.time_zone))
        self.page.clock.install(time=noon)

        report = self.open_report(REPORT)

        # the values Export JSON sends, whatever the site's date format
        dates = (report.get_filter_value("from_date"), report.get_filter_value("to_date"))
        assert dates == (from_date, to_date)
