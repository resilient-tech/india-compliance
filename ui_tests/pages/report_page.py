from playwright.sync_api import Page

from ui_tests.pages.base_page import BasePage

REPORT_RUN = "frappe.desk.query_report.run"

# setup_filters and the run after it chain as promises, so a poll can't land between them
REPORT_SETTLED = """(name) => {
    const report = frappe.query_report;
    return report?.report_name === name && Array.isArray(report.filters) && report.$loading.is(":hidden");
}"""


class ReportPage(BasePage):
    def __init__(self, page: Page, name: str):
        super().__init__(page)
        self.name = name

    def navigate(self) -> "ReportPage":
        self.page.goto(f"/desk/query-report/{self.name}")
        self.wait_for_report()

        return self

    def wait_for_report(self) -> None:
        self.page.wait_for_function(REPORT_SETTLED, arg=self.name, polling=100)
        self.wait_for_load()

    def get_filter_value(self, fieldname: str):
        return self.page.evaluate("(fieldname) => frappe.query_report.get_filter_value(fieldname)", fieldname)

    def set_filters(self, values: dict) -> "ReportPage":
        # frappe throttles refresh, so the run can start after set_filter_value returns
        with self.page.expect_response(lambda response: REPORT_RUN in response.url):
            self.page.evaluate("(values) => frappe.query_report.set_filter_value(values)", values)

        self.wait_for_report()

        return self

    def get_rows(self) -> list[dict]:
        return self.page.evaluate("() => frappe.query_report.data || []")
