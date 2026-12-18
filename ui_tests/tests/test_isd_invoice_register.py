from ui_tests.base import UITest
from ui_tests.utils.report import CompanyFilterTests


class TestISDInvoiceRegister(CompanyFilterTests, UITest):
    REPORT = "ISD Invoice Register"
