import frappe
import pytest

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
