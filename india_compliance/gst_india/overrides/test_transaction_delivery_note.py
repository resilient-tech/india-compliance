from frappe.tests import IntegrationTestCase

from india_compliance.gst_india.overrides.test_transaction import TransactionTestMixin


class TestTransactionDeliveryNote(TransactionTestMixin, IntegrationTestCase):
    doctype = "Delivery Note"
