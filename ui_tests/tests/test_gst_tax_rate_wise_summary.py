from ui_tests.base import UITest
from ui_tests.utils.report import CompanyFilterTests


class TestGSTTaxRateWiseSummary(CompanyFilterTests, UITest):
    REPORT = "GST Tax Rate-wise Summary"
