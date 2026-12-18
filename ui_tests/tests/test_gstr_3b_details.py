from ui_tests.base import UITest
from ui_tests.utils.report import SubSectionFilterTests


class TestGSTR3BDetails(SubSectionFilterTests, UITest):
    REPORT = "GSTR-3B Details"
