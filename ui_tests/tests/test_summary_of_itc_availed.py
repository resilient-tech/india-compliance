from ui_tests.base import UITest
from ui_tests.utils.report import CompanyFilterTests


class TestSummaryOfITCAvailed(CompanyFilterTests, UITest):
    REPORT = "Summary of ITC Availed"
