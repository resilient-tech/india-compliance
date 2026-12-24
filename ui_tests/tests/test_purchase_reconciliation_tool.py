import json

import frappe
from frappe.utils import add_days, add_months, get_first_day, get_last_day, getdate
from playwright.sync_api import Request, expect

from india_compliance.gst_india.doctype.purchase_reconciliation_tool.test_purchase_reconciliation_tool import (
    create_gst_inward_supply,
    create_purchase_invoice,
)
from ui_tests.base import UITest

DOCTYPE = "Purchase Reconciliation Tool"
COMPANY = "_Test Indian Registered Company"
GSTIN = "24AAQCA8719H3ZA"
PERIOD = "112031"
FILE_NAME = "ui_test_return.json"
MATCH_GSTIN = "24AAQCA8719H1ZC"
BILL_NO = "UI-NOT-IN-2B"
STATUS = "Matched but Not in 2B"
SUPPLIER_NAME = '12" Pipes <b>Traders</b>'
IMPORT_BILL_NO = "UI-<i>IMPORT</i>"
AMPERSAND_NAME = "UI Pumps & Valves"


def is_upload(request: Request) -> bool:
    return request.method == "POST" and "upload_gstr" in (request.post_data or "")


class TestPurchaseReconciliationTool(UITest):
    @classmethod
    def setup_class(cls):
        cls.from_date = add_months(get_first_day(getdate()), -1)
        cls.to_date = get_last_day(cls.from_date)
        bill_date = add_days(cls.from_date, 10)

        # reported in 2A, not in 2B
        cls.invoice = create_purchase_invoice(bill_no=BILL_NO, bill_date=bill_date, posting_date=bill_date)
        cls.inward_supply = create_gst_inward_supply(
            bill_no=BILL_NO,
            bill_date=bill_date,
            sup_return_period=cls.from_date.strftime("%m%Y"),
            return_period_2b="",
            gen_date_2b=None,
        )

        # no GSTIN: the supplier name takes its place on the screen
        cls.import_supplies = [
            create_gst_inward_supply(
                supplier_name=supplier_name,
                supplier_gstin="",
                bill_no=bill_no,
                bill_date=bill_date,
                classification="IMPG",
                doc_type="Bill of Entry",
                return_period_2b=cls.from_date.strftime("%m%Y"),
                gen_date_2b=cls.to_date,
            )
            for supplier_name, bill_no in ((SUPPLIER_NAME, IMPORT_BILL_NO), (AMPERSAND_NAME, "UI-IMPORT-2"))
        ]

        # match
        frappe.get_doc(
            {
                "doctype": DOCTYPE,
                "company": COMPANY,
                "company_gstin": MATCH_GSTIN,
                "gst_return": "Both GSTR 2A & 2B",
                "from_date": cls.from_date,
                "to_date": cls.to_date,
                "include_ignored": 0,
            }
        ).reconcile()
        frappe.db.commit()  # nosemgrep

    @classmethod
    def teardown_class(cls):
        for inward_supply in (cls.inward_supply, *cls.import_supplies):
            frappe.delete_doc("GST Inward Supply", inward_supply.name, force=True)
        cls.invoice.reload().cancel()
        frappe.delete_doc("Purchase Invoice", cls.invoice.name, force=True)
        for name in frappe.get_all("File", {"file_name": ("like", "ui_test_return%")}, pluck="name"):
            frappe.delete_doc("File", name, force=True, ignore_permissions=True)
        frappe.db.commit()  # nosemgrep
        super().teardown_class()

    def test_matched_invoice_missing_from_2b_can_be_filtered(self):
        self.generate()

        # summary
        status = self.page.locator(".match-status:visible", has_text=STATUS)
        expect(status).to_have_count(1)
        expect(status).to_have_attribute(
            "title", "Matched with what the supplier reported, but not in GSTR-2B yet."
        )

        # filter
        status.click()
        expect(self.page.locator(".match-status:visible")).to_have_text([STATUS])

        # invoices
        self.page.get_by_role("tab", name="Document View").click()
        expect(self.page.locator(".dt-cell:visible", has_text=BILL_NO)).to_have_count(1)
        assert not self.page_errors

    def test_names_and_bill_numbers_are_shown_as_typed(self):
        form = self.generate()

        # suppliers
        self.page.get_by_role("tab", name="Supplier View").click()
        cell = self.page.locator(".dt-cell:visible", has_text="Pipes").first
        expect(cell).to_contain_text(SUPPLIER_NAME)
        row = self.page.locator(".dt-row:visible", has_text="Pipes")
        expect(row.locator(".btn.mail")).to_have_attribute("data-name", SUPPLIER_NAME)

        # invoices
        self.page.get_by_role("tab", name="Document View").click()
        row = self.page.locator(".dt-row:visible", has_text="Pipes")
        expect(row).to_contain_text(SUPPLIER_NAME)
        expect(row).to_contain_text(IMPORT_BILL_NO)

        # detail view
        row.locator(".btn.eye").click()
        dialog = form.get_modals().last
        expect(dialog).to_contain_text(SUPPLIER_NAME)
        expect(dialog.locator('td[data-label="bill_no"]').first).to_have_text(IMPORT_BILL_NO)
        assert not self.page_errors

    def test_supplier_with_an_ampersand_can_be_searched(self):
        self.generate()

        self.page.get_by_role("tab", name="Supplier View").click()
        suppliers = self.page.locator(".dt-scrollable:visible .dt-cell--col-2")
        expect(suppliers).not_to_have_count(1)

        column_filter = self.page.locator(".dt-row-filter:visible .dt-cell--col-2 .dt-filter")
        column_filter.press_sequentially("pumps & v")
        expect(suppliers).to_have_count(1)
        expect(suppliers).to_contain_text(AMPERSAND_NAME)

        # "&" is not searched as "&amp;"
        column_filter.clear()
        column_filter.press_sequentially("amp")
        expect(suppliers.filter(has_text=AMPERSAND_NAME)).to_have_count(0)

    def generate(self):
        form = self.open_form(DOCTYPE, DOCTYPE)

        # one at a time: each one checks the dates again
        for fieldname, value in {
            "company": COMPANY,
            "company_gstin": MATCH_GSTIN,
            "period": "Custom",
            "from_date": str(self.from_date),
            "to_date": str(self.to_date),
            "gst_return": "GSTR 2B",
        }.items():
            self.page.evaluate("([field, value]) => cur_frm.set_value(field, value)", [fieldname, value])
            form.wait_for_load()

        form.click_button("Generate")
        return form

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
