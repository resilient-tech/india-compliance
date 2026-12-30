import frappe
from frappe.tests import IntegrationTestCase

from india_compliance.gst_india.utils.tests import create_transaction


class TestGSTPOSInvoice(IntegrationTestCase):
    def test_print_above_50000_without_customer_address(self):
        invoice = create_transaction(
            doctype="POS Invoice",
            customer="_Test Unregistered Customer",
            is_pos=1,
            rate=60000,
            is_in_state=1,
            do_not_save=1,
        )
        invoice.update({"customer_name": invoice.customer, "status": "Paid"})
        invoice.calculate_taxes_and_totals()
        self.assertFalse(invoice.address_display)

        html = frappe.get_print("POS Invoice", doc=invoice, print_format="GST POS Invoice", no_letterhead=1)
        self.assertIn(invoice.customer_name, html)
