from ui_tests.base import UITest
from ui_tests.utils.report import CompanyFilterTests, SubSectionFilterTests


class TestGSTPurchaseRegister(CompanyFilterTests, SubSectionFilterTests, UITest):
    REPORT = "GST Purchase Register"
