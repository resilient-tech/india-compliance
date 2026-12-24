import frappe
import pytest
from playwright.sync_api import Locator, expect

from ui_tests.base import UITest

DOCTYPE = "GST Invoice Management System"


class TestGSTInvoiceManagementSystem(UITest):
    @classmethod
    def setup_class(cls):
        from india_compliance.gst_india.doctype.purchase_reconciliation_tool.test_purchase_reconciliation_tool import (
            create_gst_inward_supply,
        )
        from india_compliance.gst_india.utils.tests import create_purchase_invoice

        cls.company = frappe.get_doc("Company", "_Test Indian Registered Company")
        cls.saved_docs = []

        # books: CGST and SGST of 540 each
        debit_note = create_purchase_invoice(
            company=cls.company.name,
            bill_no="UI-TEST-CN-001",
            is_in_state=1,
            is_return=1,
            qty=-6,
            rate=1000,
        )
        cls.saved_docs.append((debit_note.doctype, debit_note.name))

        # supplier: CGST and SGST of 900 each
        credit_note = create_gst_inward_supply(
            bill_no="UI-TEST-CN-001",
            bill_date=debit_note.posting_date,
            classification="CDNR",
            doc_type="Credit Note",
            items=[{"taxable_value": 10000, "rate": 18, "cgst": 900, "sgst": 900}],
            previous_ims_action="No Action",
        )
        cls.saved_docs.append((credit_note.doctype, credit_note.name))
        cls.credit_note = credit_note.name

        frappe.db.commit()  # nosemgrep

    @pytest.mark.parametrize(
        "button, declared, remarks",
        [
            ("Use books value (all)", 540, "as per books"),
            ("Use supplier value (all)", 900, ""),
        ],
    )
    def test_button_declares_itc_reduction_for_credit_note(self, button, declared, remarks):
        dialog = self.accept_credit_note()
        expect(dialog.get_by_text("B: 540 · S: 900")).to_have_count(2)

        dialog.get_by_role("button", name=button).click()
        expect(self.cell(dialog, "cgst")).to_have_value(str(declared))

        self.confirm(dialog)
        self.verify_declaration(declared, remarks)

    def test_remarks_needed_below_supplier_value(self):
        dialog = self.accept_credit_note()

        # reduce, no remarks
        dialog.get_by_role("button", name="Use supplier value (all)").click()
        self.cell(dialog, "cgst").fill("500")
        self.cell(dialog, "sgst").fill("500")
        dialog.get_by_role("button", name="Confirm & Apply").click()
        expect(self.page.get_by_text("Add remarks where you reduced")).to_be_visible()
        expect(dialog).to_be_visible()

        # reduce, with remarks
        self.cell(dialog, "remarks").fill("rate difference")
        self.confirm(dialog)
        self.verify_declaration(500, "rate difference")

    def accept_credit_note(self) -> Locator:
        # undo the last test
        frappe.db.set_value(
            "GST Inward Supply",
            self.credit_note,
            {"ims_action": "No Action", "declared_cgst": 0, "declared_sgst": 0, "remarks": ""},
        )
        frappe.db.commit()  # nosemgrep

        # show invoices
        form = self.open_form(DOCTYPE, DOCTYPE)
        form.fill_fields({"company": self.company.name, "company_gstin": self.company.gstin})
        form.click_button("Show Invoices")

        # accept
        self.page.get_by_role("tab", name="Document View").click()
        self.page.locator(f'.btn.eye[data-name="{self.credit_note}"]').click()
        form.get_modals().get_by_role("button", name="Accept").click()

        return form.get_modals().filter(has_text="Declare ITC Reduction")

    def cell(self, dialog: Locator, fieldname: str) -> Locator:
        return dialog.locator(f'input[data-fieldname="{fieldname}"]')

    def confirm(self, dialog: Locator) -> None:
        dialog.get_by_role("button", name="Confirm & Apply").click()
        expect(self.page.get_by_text("Action applied successfully")).to_be_visible()

    def verify_declaration(self, declared: int, remarks: str) -> None:
        credit_note = frappe.get_doc("GST Inward Supply", self.credit_note)

        assert credit_note.ims_action == "Accepted"
        assert credit_note.itc_reduction_required == 1
        assert (credit_note.declared_cgst, credit_note.declared_sgst) == (declared, declared)
        assert (credit_note.remarks or "") == remarks
