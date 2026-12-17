import json
from urllib.parse import urlencode

from playwright.sync_api import Locator, Page, Response

from ui_tests.pages.base_page import BasePage

REPORT_RUN = "frappe.desk.query_report.run"

# setup_filters and the run after it chain as promises, so a poll can't land between them
REPORT_SETTLED = """(name) => {
    const report = frappe.query_report;
    return report?.report_name === name && Array.isArray(report.filters) && report.$loading.is(":hidden");
}"""

# the desk draws its own total row in place of the server's last row
SHOWN_ROWS = """() => {
    const report = frappe.query_report;
    const rows = report.data || [];
    return report.raw_data?.add_total_row && !report.report_settings.tree ? rows.slice(0, -1) : rows;
}"""


class ReportPage(BasePage):
    def __init__(self, page: Page, name: str, filters: dict | None = None):
        super().__init__(page)
        self.name = name
        self.filters = filters or {}

    def navigate(self) -> "ReportPage":
        # the desk sets filters from the query string before the first run
        query = f"?{urlencode(self.filters)}" if self.filters else ""
        self.page.goto(f"/desk/query-report/{self.name}{query}")
        self.wait_for_report()

        return self

    def wait_for_report(self) -> None:
        self.page.wait_for_function(REPORT_SETTLED, arg=self.name, polling=100)
        self.wait_for_load()

    def get_filter(self, fieldname: str) -> Locator:
        return self.page.locator(
            f'.page-container:visible .page-form .frappe-control[data-fieldname="{fieldname}"]'
        ).first

    def get_filter_value(self, fieldname: str):
        return self.page.evaluate("(fieldname) => frappe.query_report.get_filter_value(fieldname)", fieldname)

    def set_filters(self, values: dict) -> "ReportPage":
        # the desk skips the run when no filter changes, so there is nothing to wait for
        if all(self.get_filter_value(fieldname) == value for fieldname, value in values.items()):
            return self

        # frappe throttles refresh, so the run can start after set_filter_value returns
        with self.page.expect_response(lambda response: REPORT_RUN in response.url) as run:
            self.page.evaluate("(values) => frappe.query_report.set_filter_value(values)", values)

        # a run that raises leaves the loading screen up, so wait_for_report would only time out
        assert run.value.ok, f"{self.name} did not run: {get_server_messages(run.value)}"
        self.wait_for_report()

        return self

    def get_rows(self) -> list[dict]:
        return self.page.evaluate(SHOWN_ROWS)


def get_server_messages(response: Response) -> str:
    # frappe sends a JSON list of JSON objects, each with the message the desk shows
    messages = json.loads(response.json().get("_server_messages") or "[]")
    return "; ".join(json.loads(message)["message"] for message in messages) or response.text()
