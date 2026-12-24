from frappe.tests import IntegrationTestCase

from india_compliance.gst_india.overrides.test_transaction import TransactionTestMixin


class TestTransactionSalesInvoice(TransactionTestMixin, IntegrationTestCase):
    doctype = "Sales Invoice"
