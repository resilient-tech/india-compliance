import json

import frappe
from playwright.sync_api import Request, expect

from ui_tests.base import UITest

DOCTYPE = "Purchase Reconciliation Tool"
COMPANY = "_Test Indian Registered Company"
GSTIN = "24AAQCA8719H3ZA"
PERIOD = "112031"
FILE_NAME = "ui_test_return.json"


def is_upload(request: Request) -> bool:
    return request.method == "POST" and "upload_gstr" in (request.post_data or "")


class TestPurchaseReconciliationTool(UITest):
    def test_upload_sends_the_gstin_picked_and_the_period_in_the_file(self):
        dialog = self.open_upload_dialog()
        self.form.set_field(dialog, "company_gstin", GSTIN)
        self.attach(dialog, {"data": {"gstin": GSTIN, "rtnprd": PERIOD}})
        expect(dialog.locator('[data-fieldname="upload_period"]')).to_contain_text(PERIOD)

        # the server tests cover the save, so keep it off the site
        self.page.route(
            "**/api/**",
            lambda route: route.fulfill(json={}) if is_upload(route.request) else route.fallback(),
        )
        with self.page.expect_request(is_upload) as upload:
            dialog.get_by_role("button", name="Upload", exact=True).click()

        args = upload.value.post_data_json["args"]
        args = json.loads(args) if isinstance(args, str) else args
        assert (args.get("company_gstin"), args.get("period")) == (GSTIN, PERIOD)

    def test_gstr_1_file_attached_as_2a_is_refused(self):
        dialog = self.open_upload_dialog()
        self.form.set_field(dialog, "return_type", "GSTR2a")
        self.attach(dialog, {"gstin": GSTIN, "fp": PERIOD, "b2b": [{"ctin": GSTIN, "inv": []}]})

        expect(self.form.get_modals().last).to_contain_text("File Uploaded is not for GSTR2a")
        expect(dialog.locator('[data-fieldname="upload_period"]')).not_to_contain_text(PERIOD)

    def open_upload_dialog(self):
        # the button is Upload only when the API is off
        desk = self.open_desk()
        self.page.evaluate("() => { gst_settings.enable_api = 0; }")
        self.page.evaluate("(doctype) => { frappe.set_route('Form', doctype); }", DOCTYPE)
        self.page.wait_for_function("(doctype) => window.cur_frm?.doctype === doctype", arg=DOCTYPE)
        desk.wait_for_load()

        self.form = desk
        desk.click_button("Upload 2A/2B")
        return desk.get_dialog("Upload Data")

    def attach(self, dialog, content: dict) -> None:
        dialog.get_by_role("button", name="Attach", exact=True).click()
        uploader = self.form.get_modals().filter(has=self.page.locator(".file-uploader"))
        uploader.locator('input[type="file"]').set_input_files(
            {"name": FILE_NAME, "mimeType": "application/json", "buffer": json.dumps(content).encode()}
        )
        uploader.get_by_role("button", name="Upload", exact=True).click()

    @classmethod
    def teardown_class(cls):
        super().teardown_class()
        for name in frappe.get_all("File", {"file_name": ("like", "ui_test_return%")}, pluck="name"):
            frappe.delete_doc("File", name, force=True, ignore_permissions=True)
        frappe.db.commit()  # nosemgrep
