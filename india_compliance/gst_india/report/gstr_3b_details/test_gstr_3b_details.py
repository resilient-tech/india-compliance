# Copyright (c) 2026, Resilient Tech and contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt, get_first_day, get_last_day, get_month, getdate

from india_compliance.gst_india.doctype.gstr_3b_report.test_gstr_3b_report import (
    generate_gstr_3b_report,
)
from india_compliance.gst_india.doctype.isd_distribution_invoice.test_isd_distribution_invoice import (
    create_recipient_invoice,
    make_isd_pi,
    make_source_item,
    setup_isd_fixtures,
)
from india_compliance.gst_india.report.gst_purchase_register_beta.gst_purchase_register_beta import (
    execute as run_purchase_register,
)
from india_compliance.gst_india.report.gstr_3b_details.gstr_3b_details import (
    execute as run_gstr3b_details,
)
from india_compliance.gst_india.utils.tests import (
    create_itc_reclaim_journal_entry,
    create_purchase_invoice,
)


class TestGSTR3BDetails(FrappeTestCase):
    COMPANY_ADDRESS = "_Test Indian Registered Company-Billing"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        setup_isd_fixtures(cls)

    def setUp(self):
        frappe.set_user("Administrator")
        filters = {"company": "_Test Indian Registered Company"}

        for doctype in (
            "Purchase Invoice",
            "Journal Entry",
            "Bill of Entry",
        ):
            frappe.db.delete(doctype, filters=filters)

        frappe.db.set_single_value("GST Settings", "enable_overseas_transactions", 1)

    def get_details(self, sub_section: str, invoice_sub_category=None):
        today = getdate()
        return run_gstr3b_details(
            {
                "company": "_Test Indian Registered Company",
                "company_gstin": "24AAQCA8719H1ZC",
                "year": today.year,
                "month_or_quarter": get_month(today),
                "sub_section": sub_section,
                "invoice_sub_category": invoice_sub_category,
            }
        )

    def test_inward_nil_non_gst_report_includes_sez_services(self):
        pi = create_purchase_invoice(
            supplier="_Test Registered Supplier",
            do_not_save=1,
            do_not_submit=1,
            item_code="_Test Service Item",
        )
        pi.gst_category = "SEZ"
        pi.insert()
        pi.submit()

        _, rows = self.get_details("5")

        self.assertIn(pi.name, [row["voucher_no"] for row in rows])

    def test_inward_nil_non_gst_report_excludes_overseas_import_services(self):
        pi = create_purchase_invoice(
            supplier="_Test Foreign Supplier",
            do_not_save=1,
            do_not_submit=1,
            item_code="_Test Service Item",
        )
        pi.insert()
        pi.submit()

        self.assertEqual(pi.itc_classification, "Import Of Service")

        _, rows = self.get_details("5")

        self.assertNotIn(pi.name, [row["voucher_no"] for row in rows])

    def test_itc_details_report_includes_itc_reclaim_entries(self):
        journal_entry = create_itc_reclaim_journal_entry(
            posting_date=getdate(), tax_amount=9, company_gstin="24AAQCA8719H1ZC"
        )

        _, data = self.get_details("4")
        rows = [item for item in data if item["voucher_no"] == journal_entry.name]

        self.assertCountEqual(
            [row["invoice_sub_category"] for row in rows], ["All Other ITC", "Reclaim of ITC Reversal"]
        )
        for row in rows:
            self.assertEqual(row["cgst_amount"], 9.0)
            self.assertEqual(row["sgst_amount"], 9.0)

        for sub_category in ("All Other ITC", "Reclaim of ITC Reversal"):
            _, filtered_rows = self.get_details("4", invoice_sub_category=[sub_category])
            self.assertIn(journal_entry.name, [row["voucher_no"] for row in filtered_rows], msg=sub_category)

    def test_itc_details_report_includes_pos_restricted_itc(self):
        purchase_invoice = create_purchase_invoice(
            posting_date=getdate(),
            update_stock=1,
            place_of_supply="27-Maharashtra",
            is_out_state=1,
            supplier_address="_Test Registered Supplier-Billing",
        )
        self.assertEqual(purchase_invoice.ineligibility_reason, "ITC restricted due to PoS rules")

        _, data = self.get_details("4")
        row = next((item for item in data if item["voucher_no"] == purchase_invoice.name), None)

        self.assertIsNotNone(row)
        self.assertEqual(row["invoice_sub_category"], "ITC restricted due to PoS rules")
        self.assertGreater(row["igst_amount"], 0)

    def create_section_4_documents(self):
        # PoS-restricted Purchase Invoice ("ITC restricted due to PoS rules")
        create_purchase_invoice(
            posting_date=getdate(),
            update_stock=1,
            place_of_supply="27-Maharashtra",
            is_out_state=1,
            supplier_address="_Test Registered Supplier-Billing",
        )
        # ITC Reclaim Journal Entry ("Reclaim of ITC Reversal")
        create_itc_reclaim_journal_entry(
            posting_date=getdate(), tax_amount=9, company_gstin="24AAQCA8719H1ZC"
        )

    def test_invoice_sub_category_filter_narrows_rows(self):
        self.create_section_4_documents()

        _, all_rows = self.get_details("4")
        _, reclaim_rows = self.get_details("4", invoice_sub_category=["Reclaim of ITC Reversal"])

        self.assertTrue(len(reclaim_rows) < len(all_rows))
        self.assertTrue(all(row["invoice_sub_category"] == "Reclaim of ITC Reversal" for row in reclaim_rows))

    def test_details_totals_match_purchase_register(self):
        # A mix of inward documents across Section-4 sub-categories.
        self.create_section_4_documents()

        _, details_rows = self.get_details("4")
        _, register_rows = self.get_purchase_register("4")

        amount_fields = ("igst_amount", "cgst_amount", "sgst_amount", "total_cess_amount")
        for field in amount_fields:
            self.assertEqual(
                sum(row.get(field, 0) or 0 for row in details_rows),
                sum(row.get(field, 0) or 0 for row in register_rows),
                msg=f"{field} total differs between GSTR-3B Details and GST Purchase Register",
            )

        _, overview_rows = self.get_purchase_register("4", summary_by="Overview")
        net_itc_row = next(row for row in overview_rows if row["description"] == "Net ITC Available")
        itc_net = generate_gstr_3b_report()["itc_elg"]["itc_net"]

        for field, json_key in (
            ("igst_amount", "iamt"),
            ("cgst_amount", "camt"),
            ("sgst_amount", "samt"),
            ("total_cess_amount", "csamt"),
        ):
            self.assertEqual(flt(net_itc_row[field], 2), itc_net[json_key], msg=field)

    def get_purchase_register(self, sub_section: str, summary_by: str = "Summary by Invoice"):
        today = getdate()
        return run_purchase_register(
            frappe._dict(
                {
                    "company": "_Test Indian Registered Company",
                    "company_gstin": "24AAQCA8719H1ZC",
                    "date_range": [get_first_day(today), get_last_day(today)],
                    "filter_by": "ITC Claim Period",
                    "summary_by": summary_by,
                    "sub_section": sub_section,
                }
            )
        )

    def test_itc_details_report_includes_isd_recipient_invoices(self):
        """4(A)(4) is the only 3B row an ISD Recipient Invoice reaches, so if the drill-down misses
        it the summary reports credit the details cannot account for."""
        doc = create_recipient_invoice(
            company_address=self.COMPANY_ADDRESS,
            party_address=self.isd_address.name,
            external_isd_invoice_number=frappe.generate_hash(length=8),
            source_items=make_source_item(make_isd_pi(self.isd_address.name)),
        )
        source_row = doc.source_items[0]

        _, data = self.get_details("4")
        row = next((item for item in data if item["voucher_no"] == doc.name), None)

        self.assertIsNotNone(row)
        self.assertEqual(row["invoice_sub_category"], "Input Service Distributor")
        self.assertEqual(row["cgst_amount"], flt(source_row.distributed_cgst, 2))
        self.assertEqual(row["sgst_amount"], flt(source_row.distributed_sgst, 2))
