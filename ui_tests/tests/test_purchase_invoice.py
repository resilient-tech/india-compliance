import frappe
import pytest
from playwright.sync_api import expect

from india_compliance.gst_india.doctype.isd_distribution_invoice.test_isd_distribution_invoice import (
    ISD_ADDRESS,
    make_isd_pi,
    make_pos_restricted_isd_pi,
)
from ui_tests.base import UITest
from ui_tests.utils import dismiss_modals
from ui_tests.utils.transaction import (
    fill_items_table,
    verify_autofilled_values,
    verify_taxes_table,
)


class TestPurchaseInvoice(UITest):
    @classmethod
    def setup_class(cls):
        from india_compliance.gst_india.constants import STATE_NUMBERS

        cls.company = frappe.get_doc("Company", "_Test Indian Registered Company")
        cls.supplier = frappe.get_doc("Supplier", "_Test Registered Supplier")
        cls.item = frappe.get_doc("Item", "_Test Trading Goods 1")
        cls.state = cls.company.gstin[:2]
        cls.place_of_supply = next(
            f"{number}-{name}" for name, number in STATE_NUMBERS.items() if number == cls.state
        )

    def test_in_state_supplier_gets_cgst_and_sgst(self):
        assert self.supplier.gstin[:2] == self.state

        form = self.open_form("Purchase Invoice")
        form.fill_fields(
            {"company": self.company.name, "supplier": self.supplier.name, "bill_no": "UI-TEST-001"}
        )

        fill_items_table(form, [{"item_code": self.item.name, "qty": 1, "rate": 100}])

        verify_autofilled_values(form, {"place_of_supply": self.place_of_supply})

        taxes = [
            {"account_head": f"Input Tax CGST - {self.company.abbr}", "rate": 9},
            {"account_head": f"Input Tax SGST - {self.company.abbr}", "rate": 9},
        ]
        verify_taxes_table(form, taxes)

        form.save()

        assert form.get_status() == "Draft"

        # verifying twice to see if the server changes the rows
        verify_taxes_table(form, taxes)

        # "Expense Head Changed" modal sits over the Submit button.
        dismiss_modals(form)

        form.submit()

        assert form.get_status() == "Unpaid"

    @pytest.fixture
    def reverse_charge_supplier_abroad(self):
        supplier = "_Test Foreign Supplier"
        overseas = frappe.db.get_single_value("GST Settings", "enable_overseas_transactions")
        reverse_charge = frappe.db.get_value("Supplier", supplier, "is_reverse_charge_applicable")

        frappe.db.set_single_value("GST Settings", "enable_overseas_transactions", 1)
        frappe.db.set_value("Supplier", supplier, "is_reverse_charge_applicable", 1)
        frappe.db.commit()  # nosemgrep

        yield supplier

        frappe.db.set_single_value("GST Settings", "enable_overseas_transactions", overseas)
        frappe.db.set_value("Supplier", supplier, "is_reverse_charge_applicable", reverse_charge)
        frappe.db.commit()  # nosemgrep

    def test_goods_from_supplier_abroad_untick_reverse_charge(self, reverse_charge_supplier_abroad):
        form = self.open_form("Purchase Invoice")
        form.fill_fields(
            {
                "company": self.company.name,
                "supplier": reverse_charge_supplier_abroad,
                "bill_no": "UI-TEST-002",
            }
        )
        verify_autofilled_values(form, {"is_reverse_charge": 1})

        fill_items_table(form, [{"item_code": self.item.name, "qty": 1, "rate": 100}])
        verify_autofilled_values(form, {"is_reverse_charge": 0})

        form.save()

        assert form.get_status() == "Draft"

    @pytest.fixture
    def isd_invoices(self):
        invoices = [make_isd_pi(ISD_ADDRESS), make_pos_restricted_isd_pi(ISD_ADDRESS)]
        frappe.db.commit()  # nosemgrep

        yield invoices

        for invoice in invoices:
            invoice.reload()
            invoice.cancel()
            frappe.delete_doc("Purchase Invoice", invoice.name, force=True)
        frappe.db.commit()  # nosemgrep

    def test_pos_restricted_isd_credit_cannot_be_distributed(self, isd_invoices):
        for invoice, buttons in zip(isd_invoices, (1, 0), strict=True):
            form = self.open_form("Purchase Invoice", invoice.name)
            assert form.doc()["is_isd_applicable"] == 1

            # Create > Return / Debit Note shows on both, so the buttons have been drawn
            create_menu = self.page.locator(".page-container:visible .inner-group-button")
            expect(create_menu.locator('[data-label="Return%20%2F%20Debit%20Note"]')).to_have_count(1)
            expect(create_menu.locator('[data-label="ISD%20Distribution%20Invoices"]')).to_have_count(buttons)
