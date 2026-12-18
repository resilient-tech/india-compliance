from ui_tests.base import UITest
from ui_tests.utils.report import CompanyFilterTests


class TestGSTAccountWiseSummary(CompanyFilterTests, UITest):
    REPORT = "GST Account-wise Summary"
