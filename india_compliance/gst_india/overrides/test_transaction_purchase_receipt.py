from frappe.tests import IntegrationTestCase

from india_compliance.gst_india.overrides.test_transaction import TransactionTestMixin


class TestTransactionPurchaseReceipt(TransactionTestMixin, IntegrationTestCase):
    doctype = "Purchase Receipt"
