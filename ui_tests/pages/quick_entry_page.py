from urllib.parse import quote

from playwright.sync_api import Locator, Page, expect

from ui_tests.pages.base_page import BasePage


class QuickEntryPage(BasePage):
    def __init__(self, page: Page, doctype: str):
        super().__init__(page)
        self.doctype = doctype
        self.dialog = page.locator(".modal:visible").filter(
            has=page.locator(".modal-title", has_text=f"New {doctype}")
        )

    def open_from_link(self, fieldname: str, name: str) -> "QuickEntryPage":
        input_ = self.control(self.page, fieldname, "input")
        dropdown = input_.locator("xpath=..").get_by_role("listbox")

        input_.click()
        input_.press_sequentially(name, delay=50)
        dropdown.get_by_role("option").filter(has_text=f"Create a new {self.doctype}").click()
        self.dialog.wait_for()
        self.wait_for_load()

        return self

    def fill_fields(self, values: dict) -> "QuickEntryPage":
        for fieldname, value in values.items():
            self.set_field(self.dialog, fieldname, value)
            self.wait_for_load()

        return self

    def field(self, fieldname: str) -> Locator:
        return self.control(self.dialog, fieldname, ":is(input, select)")

    def save(self) -> str:
        # Frappe 16 saves through frappe.client.save, Frappe develop through the v2 document api
        save_urls = ("frappe.client.save", f"/api/v2/document/{quote(self.doctype)}")

        with self.page.expect_response(
            lambda response: (
                response.request.method == "POST" and any(url in response.url for url in save_urls)
            )
        ) as saved:
            self.dialog.get_by_role("button", name="Save", exact=True).click()

        assert saved.value.status == 200, f"{saved.value.url}: {saved.value.text()}"

        expect(self.dialog).to_be_hidden()
        self.wait_for_load()

        # the v2 api replies in data, frappe.client.save in message
        reply = saved.value.json()
        return (reply.get("data") or reply["message"])["name"]
