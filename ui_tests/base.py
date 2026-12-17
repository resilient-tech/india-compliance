import frappe
import pytest
from playwright.sync_api import Page, Response, expect

from ui_tests.pages.base_page import SAVE_METHOD, TIMEOUT, BasePage
from ui_tests.pages.form_page import FormPage
from ui_tests.pages.report_page import ReportPage

GSP_URL = "https://asp.resilient.tech/**"

# how long every expect() waits before failing
expect.set_options(timeout=TIMEOUT)


class UITest:
    @pytest.fixture(autouse=True)
    def prepare_page(self, page: Page):
        # before each test
        self.page = page
        page.set_default_timeout(TIMEOUT)
        page.route(GSP_URL, lambda route: route.abort("failed"))

        console: list[str] = []
        page.on("console", lambda message: console.append(f"[{message.type}] {message.text}"))
        page.on("pageerror", lambda error: console.append(f"[pageerror] {error.message}"))

        responses: list[Response] = []
        page.on("response", lambda response: responses.append(response))

        yield  # the test runs here

        # after each test
        if console:
            print("\n--- browser console ---")
            print("\n".join(console))

        self._record_saved_docs(responses)

    def open_form(self, doctype: str, name: str | None = None) -> FormPage:
        return FormPage(self.page, doctype, name).navigate()

    def open_desk(self, route: str = "") -> BasePage:
        desk = BasePage(self.page)
        self.page.goto(f"/desk/{route}")
        desk.wait_for_load()

        return desk

    def open_report(self, name: str, filters: dict | None = None) -> ReportPage:
        return ReportPage(self.page, name, filters).navigate()

    def _record_saved_docs(self, responses: list[Response]) -> None:
        cls = type(self)
        if "saved_docs" not in cls.__dict__:
            cls.saved_docs = []

        for response in responses:
            if SAVE_METHOD in response.url and response.ok:
                doc = response.json()["docs"][0]
                cls.saved_docs.append((doc["doctype"], doc["name"]))

    @classmethod
    def teardown_class(cls):
        saved = cls.__dict__.get("saved_docs", [])

        for doctype, name in reversed(dict.fromkeys(saved)):
            try:
                doc = frappe.get_doc(doctype, name)
                if doc.docstatus == 1:
                    doc.cancel()

                frappe.delete_doc(doctype, name, force=True, ignore_permissions=True, delete_permanently=True)
            except Exception as error:
                print(f"could not clean up {doctype} {name}: {error}")

        frappe.db.commit()  # nosemgrep
