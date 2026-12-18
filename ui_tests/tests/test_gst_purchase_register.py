from ui_tests.base import UITest
from ui_tests.utils.report import CompanyFilterTests


class TestGSTPurchaseRegister(CompanyFilterTests, UITest):
    REPORT = "GST Purchase Register"
