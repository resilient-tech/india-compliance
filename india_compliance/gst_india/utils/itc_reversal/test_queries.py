import frappe
import time_machine
from frappe.tests import IntegrationTestCase
from frappe.utils import get_last_day, getdate

from india_compliance.gst_india.utils import get_period
from india_compliance.gst_india.utils.itc_reversal.queries import (
    CLAIM_PERIOD_BASIS,
    get_eligible_itc,
    get_invoices,
)
from india_compliance.gst_india.utils.tests import create_purchase_invoice

COMPANY = "_Test Indian Registered Company"


class TestITCReversalQueries(IntegrationTestCase):
    def tearDown(self):
        frappe.db.rollback()

    def test_invoice_is_in_scope_from_the_month_of_day_181(self):
        """An invoice is picked before its 180 days are over."""
        invoice = self.make_invoice()

        self.assertNotIn(invoice.name, self.invoice_names("June"))
        self.assertIn(invoice.name, self.invoice_names("July"))

    def test_invoices_outside_rule_37_are_left_out(self):
        """Reverse charge, import, PoS-restricted or same-PAN invoices are picked for Rule 37."""
        invoice = self.make_invoice()
        self.assertIn(invoice.name, self.invoice_names("July"))

        for values in (
            {"is_reverse_charge": 1},
            {"itc_classification": "Import Of Goods"},
            {"ineligibility_reason": "ITC restricted due to PoS rules"},
            {"supplier_gstin": f"29{self.gstin[2:12]}2Z1"},
        ):
            frappe.db.savepoint("before_change")
            frappe.db.set_value("Purchase Invoice", invoice.name, values)
            self.assertNotIn(invoice.name, self.invoice_names("July"), values)
            frappe.db.rollback(save_point="before_change")

    def test_claim_period_decides_the_month(self):
        """An invoice whose ITC is claimed in a later month is picked for an earlier one."""
        invoice = self.make_invoice()
        frappe.db.set_value("Purchase Invoice", invoice.name, "itc_claim_period", "092025")

        self.assertNotIn(invoice.name, self.invoice_names("July"))
        self.assertIn(invoice.name, self.invoice_names("September"))

        self.assertIn(invoice.name, self.invoice_names("July", period_basis="Posting Date"))

    def test_ineligible_items_are_left_out_of_eligible_itc(self):
        """ITC of an item marked ineligible is counted as eligible."""
        invoice = self.make_invoice()
        self.assertEqual(sum(get_eligible_itc([invoice.name])[invoice.name].values()), 18)

        frappe.db.set_value("Purchase Invoice Item", invoice.items[0].name, "is_ineligible_for_itc", 1)
        self.assertEqual(sum(get_eligible_itc([invoice.name])[invoice.name].values()), 0)

    def make_invoice(self):
        with time_machine.travel("2025-01-10", tick=False):
            invoice = create_purchase_invoice(is_in_state=1, bill_date="2025-01-10")

        self.gstin = invoice.company_gstin
        return invoice

    def invoice_names(self, month, period_basis=CLAIM_PERIOD_BASIS):
        month_end = get_last_day(getdate(f"2025-{get_period(month)[0]:02d}-01"))
        report = frappe._dict(
            company=COMPANY,
            company_gstin=self.gstin,
            month_end=month_end,
            return_period=get_period(month, "2025"),
        )
        return [invoice.name for invoice in get_invoices(report) if period_basis in invoice.period_bases]
