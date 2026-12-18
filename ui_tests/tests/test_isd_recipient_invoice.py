import frappe
from frappe.utils import add_months, get_first_day, getdate

from india_compliance.gst_india.doctype.isd_distribution_invoice.test_isd_distribution_invoice import (
    ISD_ADDRESS,
    RECIPIENT_ADDRESS,
    create_recipient_invoice,
)
from india_compliance.gst_india.utils.itc_claim import format_period
from ui_tests.base import UITest


class TestISDRecipientInvoice(UITest):
    @classmethod
    def setup_class(cls):
        cls.invoice = create_recipient_invoice(
            posting_date=add_months(get_first_day(getdate()), -1),
            party_address=ISD_ADDRESS,
            company_address=RECIPIENT_ADDRESS,
            source_items=[
                {
                    "item_code": "_Test Service Item",
                    "expense_head": "Cost of Goods Sold - _TIRC",
                    "distributed_cgst": 900,
                    "distributed_sgst": 900,
                    "distributed_expense": 10000,
                }
            ],
            do_not_submit=True,
        )
        frappe.db.commit()  # nosemgrep

    @classmethod
    def teardown_class(cls):
        frappe.delete_doc("ISD Recipient Invoice", cls.invoice.name, force=True)
        frappe.db.commit()  # nosemgrep
        super().teardown_class()

    def test_itc_claim_period_follows_posting_date(self):
        form = self.open_form("ISD Recipient Invoice", self.invoice.name)
        assert form.doc()["itc_claim_period"] == format_period(self.invoice.posting_date)

        # set_value runs the posting_date trigger, whatever the site's date format
        self.page.evaluate("(date) => cur_frm.set_value('posting_date', date)", str(getdate()))
        form.wait_for_load()

        assert form.doc()["itc_claim_period"] == format_period(getdate())
        assert not self.page_errors
