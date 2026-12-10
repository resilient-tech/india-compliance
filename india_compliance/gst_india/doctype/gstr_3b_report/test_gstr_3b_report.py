# Copyright (c) 2019, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import json
import re
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase, change_settings
from frappe.utils import add_months, flt, get_month, getdate

from india_compliance.gst_india.doctype.bill_of_entry.bill_of_entry import (
    make_bill_of_entry,
)
from india_compliance.gst_india.doctype.gstr_1.gstr_1 import get_net_gst_liability
from india_compliance.gst_india.doctype.gstr_3b_report.gstr_3b_report import (
    GSTR3BExcelExporter,
    GSTR3BReport,
    download_gstr3b_as_excel,
    get_file_name,
    make_json,
)
from india_compliance.gst_india.doctype.isd_distribution_invoice.test_isd_distribution_invoice import (
    create_recipient_invoice,
    make_ineligible_isd_pi,
    make_isd_pi,
    make_source_item,
    setup_isd_fixtures,
)
from india_compliance.gst_india.overrides.test_transaction import create_cess_accounts
from india_compliance.gst_india.utils import get_gst_accounts_by_type
from india_compliance.gst_india.utils.itc_claim import format_period
from india_compliance.gst_india.utils.tests import (
    append_item,
    create_itc_reclaim_journal_entry,
    create_itc_reversal_journal_entry,
    create_purchase_invoice,
    create_sales_invoice,
    create_transaction,
)


class TestGSTR3BReport(IntegrationTestCase):
    COMPANY_ADDRESS = "_Test Indian Registered Company-Billing"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        frappe.db.set_single_value("GST Settings", "enable_overseas_transactions", 1)
        setup_isd_fixtures(cls)

    def setUp(self):
        frappe.set_user("Administrator")
        filters = {"company": "_Test Indian Registered Company"}

        self.maxDiff = None
        for doctype in (
            "Sales Invoice",
            "Purchase Invoice",
            "Payment Entry",
            "Bill of Entry",
            "GSTR 3B Report",
            "Journal Entry",
            "ISD Recipient Invoice",
        ):
            frappe.db.delete(doctype, filters=filters)

    def get_report_output(self):
        return generate_gstr_3b_report()

    def test_gstr_3b_report(self):
        gst_settings = frappe.get_cached_doc("GST Settings")
        gst_settings.round_off_gst_values = 0
        gst_settings.save()

        create_sales_invoices()
        create_purchase_invoices()
        create_itc_reclaim_journal_entry(tax_amount=9, company_gstin="24AAQCA8719H1ZC")

        today = getdate()
        ret_period = f"{today.month:02}{today.year}"

        report = frappe.get_doc(
            {
                "doctype": "GSTR 3B Report",
                "company": "_Test Indian Registered Company",
                "company_gstin": "24AAQCA8719H1ZC",
                "year": today.year,
                "month_or_quarter": get_month(today),
            }
        ).insert()

        output = json.loads(report.json_output)

        self.assertDictEqual(
            output,
            {
                "gstin": "24AAQCA8719H1ZC",
                "ret_period": ret_period,
                # 3.1
                "sup_details": {
                    "isup_rev": {
                        "camt": 9.0,
                        "csamt": 0.0,
                        "iamt": 0.0,
                        "samt": 9.0,
                        "txval": 100.0,
                    },
                    "osup_det": {
                        "camt": 18.0,
                        "csamt": 0.0,
                        "iamt": 73.98,
                        "samt": 18.0,
                        "txval": 732.0,
                    },
                    "osup_nil_exmp": {"txval": 250.0},
                    "osup_nongst": {"txval": 222.0},
                    "osup_zero": {"csamt": 0.0, "iamt": 99.9, "txval": 999.0},
                },
                # 3.1.1
                "eco_dtls": {
                    "eco_sup": {
                        "txval": 0.0,
                        "iamt": 0.0,
                        "camt": 0.0,
                        "samt": 0.0,
                        "csamt": 0.0,
                    },
                    "eco_reg_sup": {"txval": 100.0},
                },
                # 3.2
                "inter_sup": {
                    "comp_details": [{"iamt": 18.0, "pos": "29", "txval": 100.0}],
                    "uin_details": [{"iamt": 36.0, "pos": "29", "txval": 200.0}],
                    "unreg_details": [{"iamt": 19.98, "pos": "06", "txval": 111.0}],
                },
                # 4
                "itc_elg": {
                    "itc_avl": [
                        {
                            "camt": 0.0,
                            "csamt": 0.0,
                            "iamt": 0.0,
                            "samt": 0.0,
                            "ty": "IMPG",
                        },
                        {
                            "camt": 0.0,
                            "csamt": 0.0,
                            "iamt": 0.0,
                            "samt": 0.0,
                            "ty": "IMPS",
                        },
                        {
                            "camt": 9.0,
                            "csamt": 0.0,
                            "iamt": 0.0,
                            "samt": 9.0,
                            "ty": "ISRC",
                        },
                        {
                            "camt": 0.0,
                            "csamt": 0.0,
                            "iamt": 0.0,
                            "samt": 0.0,
                            "ty": "ISD",
                        },
                        {
                            "camt": 49.5,
                            "csamt": 0.0,
                            "iamt": 0.0,
                            "samt": 49.5,
                            "ty": "OTH",
                        },
                    ],
                    "itc_inelg": [
                        {
                            "camt": 9.0,
                            "csamt": 0.0,
                            "iamt": 0.0,
                            "samt": 9.0,
                            "ty": "RUL",
                        },
                        {
                            "camt": 0.0,
                            "csamt": 0.0,
                            "iamt": 36.0,
                            "samt": 0.0,
                            "ty": "OTH",
                        },
                    ],
                    "itc_net": {"camt": 49.5, "csamt": 0.0, "iamt": 0.0, "samt": 49.5},
                    "itc_rev": [
                        {
                            "camt": 9.0,
                            "csamt": 0.0,
                            "iamt": 0.0,
                            "samt": 9.0,
                            "ty": "RUL",
                        },
                        {
                            "camt": 0.0,
                            "csamt": 0.0,
                            "iamt": 0.0,
                            "samt": 0.0,
                            "ty": "OTH",
                        },
                    ],
                },
                # 5
                "inward_sup": {
                    "isup_details": [
                        {"inter": 100.0, "intra": 100.0, "ty": "GST"},
                        {"inter": 300.0, "intra": 200.0, "ty": "NONGST"},
                    ]
                },
            },
        )

        exporter = GSTR3BExcelExporter(output)
        exporter.generate_excel("GSTR-3B-test")

    def test_net_input_gst_balance_from_ledger(self):
        """Input GST accounts show Debit - Credit movement for the period (#5279),
        while the default Output type keeps the GSTR-1 behaviour (Credit - Debit).

        Earlier tests in this class post GST entries for the same company/GSTIN/month
        and only the class as a whole is rolled back, while setUp deletes the invoice
        documents but not their GL entries. So assert the change from balances
        captured before creating the invoices, not absolute totals."""
        today = getdate()
        args = {
            "company": "_Test Indian Registered Company",
            "company_gstin": "24AAQCA8719H1ZC",
            "month_or_quarter": get_month(today),
            "year": today.year,
        }
        # GSTR 3B Report stores quarters as labels (e.g. "Apr - Jun")
        quarters = ("Jan - Mar", "Apr - Jun", "Jul - Sep", "Oct - Dec")
        quarter = quarters[(today.month - 1) // 3]
        quarter_args = {**args, "month_or_quarter": quarter}

        input_before = get_net_gst_liability(**args, account_type="Input")
        output_before = get_net_gst_liability(**args)
        quarter_before = get_net_gst_liability(**quarter_args, account_type="Input")

        create_purchase_invoice(is_in_state=True, rate=100, qty=1)
        create_sales_invoice(is_in_state=True)

        def assert_delta(after, before, tax_type, amount):
            self.assertEqual(
                flt(after[f"total_{tax_type}_amount"] - before[f"total_{tax_type}_amount"]), amount
            )

        input_balance = get_net_gst_liability(**args, account_type="Input")
        assert_delta(input_balance, input_before, "cgst", 9.0)
        assert_delta(input_balance, input_before, "sgst", 9.0)
        assert_delta(input_balance, input_before, "igst", 0.0)
        assert_delta(input_balance, input_before, "cess", 0.0)

        output_balance = get_net_gst_liability(**args)
        assert_delta(output_balance, output_before, "cgst", 9.0)
        assert_delta(output_balance, output_before, "sgst", 9.0)
        assert_delta(output_balance, output_before, "igst", 0.0)
        assert_delta(output_balance, output_before, "cess", 0.0)

        quarter_balance = get_net_gst_liability(**quarter_args, account_type="Input")
        assert_delta(quarter_balance, quarter_before, "cgst", 9.0)
        assert_delta(quarter_balance, quarter_before, "sgst", 9.0)

    def test_net_input_gst_balance_unavailable_without_input_accounts(self):
        """No Input GST accounts configured: returns None instead of throwing,
        so the GSTR 3B Report form can render without the balance panel."""
        today = getdate()
        with patch(
            "india_compliance.gst_india.doctype.gstr_1.gstr_1.get_gst_accounts_by_type",
            return_value=frappe._dict(),
        ):
            balance = get_net_gst_liability(
                company="_Test Indian Registered Company",
                company_gstin="24AAQCA8719H1ZC",
                month_or_quarter=get_month(today),
                year=today.year,
                account_type="Input",
            )

        self.assertIsNone(balance)

    def test_gst_rounding(self):
        gst_settings = frappe.get_cached_doc("GST Settings")
        gst_settings.round_off_gst_values = 1
        gst_settings.save()

        si = create_sales_invoice(
            rate=216,
            is_in_state=True,
            do_not_submit=True,
        )

        # Check for 39 instead of 38.88
        self.assertEqual(si.taxes[0].base_tax_amount_after_discount_amount, 19)

        gst_settings.round_off_gst_values = 1
        gst_settings.save()

    @change_settings(
        "GST Settings",
        {"round_off_gst_values": 0},
    )
    def test_bill_of_entry_impg_itc_in_gstr3b(self):
        """
        A submitted Bill of Entry should contribute IGST to IMPG (Import Of Goods)
        in GSTR-3B table 4A (ITC Available) and table 4C (Net ITC).

        An ineligible BOE (is_ineligible_for_itc=1 on the item) is duplicated:
        once into itc_avl IMPG and once into itc_rev RUL, so its net ITC is zero
        — verifying the is_itc_reversed_for_boe() code path.

        Setup:
          BOE-1 (eligible):
            PI rate=100, customs_duty=100, assessable=200, IGST @18% = 36
          BOE-2 (ineligible):
            PI rate=100, no customs duty, assessable=100, IGST @18% = 18
        """
        pi = create_purchase_invoice(supplier="_Test Foreign Supplier", update_stock=1)
        boe = make_bill_of_entry(pi.name)
        boe.items[0].customs_duty = 100
        boe.bill_of_entry_no = frappe.generate_hash(length=5)
        boe.bill_of_entry_date = getdate()
        boe.append(
            "taxes",
            {
                "charge_type": "Actual",
                "account_head": "Miscellaneous Expenses - _TIRC",
                "tax_amount": 500,
            },
        )
        boe.save()
        boe.submit()

        # Second BOE — item marked ineligible: appears in both itc_avl and itc_rev
        pi2 = create_purchase_invoice(supplier="_Test Foreign Supplier", update_stock=1, rate=100)
        boe2 = make_bill_of_entry(pi2.name)
        boe2.items[0].is_ineligible_for_itc = 1
        boe2.bill_of_entry_no = frappe.generate_hash(length=5)
        boe2.bill_of_entry_date = getdate()
        boe2.save()
        boe2.submit()

        today = getdate()
        report = frappe.get_doc(
            {
                "doctype": "GSTR 3B Report",
                "company": "_Test Indian Registered Company",
                "company_gstin": "24AAQCA8719H1ZC",
                "year": today.year,
                "month_or_quarter": get_month(today),
            }
        ).insert()

        output = json.loads(report.json_output)

        # Table 4A — IMPG: 36 (eligible BOE) + 18 (ineligible BOE avl copy)
        impg = next(d for d in output["itc_elg"]["itc_avl"] if d["ty"] == "IMPG")
        self.assertEqual(impg["iamt"], 54.0)
        self.assertEqual(impg["camt"], 0.0)
        self.assertEqual(impg["samt"], 0.0)
        self.assertEqual(impg["csamt"], 0.0)

        # Table 4B — itc_rev RUL: 18 from ineligible BOE reversal copy
        rul_rev = next(d for d in output["itc_elg"]["itc_rev"] if d["ty"] == "RUL")
        self.assertEqual(rul_rev["iamt"], 18.0)

        # Table 4C — Net ITC: 36 (eligible BOE); ineligible BOE avl+rev cancels to 0
        net_itc = output["itc_elg"]["itc_net"]
        self.assertEqual(net_itc["iamt"], 36.0)

    @change_settings(
        "GST Settings",
        {"round_off_gst_values": 0},
    )
    def test_mixed_item_section_17_5_pi_reverses_only_ineligible_item(self):
        """
        A Purchase Invoice with a mix of eligible and Section-17(5) ineligible items
        must reverse ONLY the ineligible item's tax, not the whole invoice.

        Two items @ rate=100 (CGST 9 + SGST 9 each); item[1] is ineligible:
          - Table 4A (itc_avl OTH): both items availed → CGST 18, SGST 18
          - Table 4B (itc_rev RUL): only ineligible item reversed → CGST 9, SGST 9
          - Table 4C (itc_net): eligible item retained → CGST 9, SGST 9
        """
        pi = create_purchase_invoice(is_in_state=True, rate=100, qty=1, do_not_save=True)
        append_item(
            pi,
            frappe._dict(
                {
                    "doctype": "Purchase Invoice",
                    "item_code": "_Test Trading Goods 1",
                    "qty": 1,
                    "rate": 100,
                }
            ),
        )
        pi.items[1].is_ineligible_for_itc = 1
        pi.save()
        pi.submit()

        output = self.get_report_output()

        # Table 4A — itc_avl OTH: both items availed
        oth_avl = next(d for d in output["itc_elg"]["itc_avl"] if d["ty"] == "OTH")
        self.assertEqual(oth_avl["camt"], 18.0)
        self.assertEqual(oth_avl["samt"], 18.0)
        self.assertEqual(oth_avl["iamt"], 0.0)
        self.assertEqual(oth_avl["csamt"], 0.0)

        # Table 4B — itc_rev RUL: only the ineligible item reversed
        rul_rev = next(d for d in output["itc_elg"]["itc_rev"] if d["ty"] == "RUL")
        self.assertEqual(rul_rev["camt"], 9.0)
        self.assertEqual(rul_rev["samt"], 9.0)

        # Table 4C — itc_net: eligible item's ITC retained
        net_itc = output["itc_elg"]["itc_net"]
        self.assertEqual(net_itc["camt"], 9.0)
        self.assertEqual(net_itc["samt"], 9.0)

    @change_settings(
        "GST Settings",
        {"round_off_gst_values": 0},
    )
    def test_pos_restricted_pi_with_ineligible_item_is_not_reversed_under_section_17_5(self):
        """
        When a Purchase Invoice is PoS-restricted, its ITC is ineligible under the
        PoS rules (Table 4D) and must NOT ALSO be reported as a Section-17(5) reversal
        (Table 4B), even if an item carries is_ineligible_for_itc.
        """
        pi = create_purchase_invoice(
            update_stock=1,
            place_of_supply="27-Maharashtra",
            is_out_state=1,
            supplier_address="_Test Registered Supplier-Billing",
            rate=100,
            qty=1,
            do_not_save=True,
        )
        pi.items[0].is_ineligible_for_itc = 1
        pi.save()
        pi.submit()

        self.assertEqual(pi.ineligibility_reason, "ITC restricted due to PoS rules")

        output = self.get_report_output()

        # Table 4D — itc_inelg OTH: whole invoice reported here (18% IGST on 100 = 18)
        oth_inelg = next(d for d in output["itc_elg"]["itc_inelg"] if d["ty"] == "OTH")
        self.assertEqual(oth_inelg["iamt"], 18.0)

        # Table 4B — itc_rev RUL: nothing reversed under Section 17(5)
        rul_rev = next(d for d in output["itc_elg"]["itc_rev"] if d["ty"] == "RUL")
        self.assertEqual(rul_rev["camt"], 0.0)
        self.assertEqual(rul_rev["samt"], 0.0)
        self.assertEqual(rul_rev["iamt"], 0.0)

        # Not availed either — PoS-restricted ITC never enters Table 4A
        oth_avl = next(d for d in output["itc_elg"]["itc_avl"] if d["ty"] == "OTH")
        self.assertEqual(oth_avl["iamt"], 0.0)

    def test_itc_reversal_journal_entry_is_included_in_gstr_3b(self):
        journal_entry = create_itc_reversal_journal_entry(tax_amount=9, company_gstin="24AAQCA8719H1ZC")

        self.assertEqual(journal_entry.accounts[1].gst_tax_type, "cgst")
        self.assertEqual(journal_entry.accounts[2].gst_tax_type, "sgst")

        today = getdate()

        report = frappe.get_doc(
            {
                "doctype": "GSTR 3B Report",
                "company": "_Test Indian Registered Company",
                "company_gstin": "24AAQCA8719H1ZC",
                "year": today.year,
                "month_or_quarter": get_month(today),
            }
        ).insert()

        output = json.loads(report.json_output)
        itc_reversed = {row["ty"]: row for row in output["itc_elg"]["itc_rev"]}

        self.assertEqual(itc_reversed["RUL"]["camt"], 9.0)
        self.assertEqual(itc_reversed["RUL"]["samt"], 9.0)
        self.assertEqual(output["itc_elg"]["itc_net"]["camt"], -9.0)
        self.assertEqual(output["itc_elg"]["itc_net"]["samt"], -9.0)

    def test_itc_reversal_journal_entry_with_others_is_included_in_gstr_3b(self):
        journal_entry = create_itc_reversal_journal_entry(
            ineligibility_reason="Others", tax_amount=9, company_gstin="24AAQCA8719H1ZC"
        )

        self.assertEqual(journal_entry.accounts[1].gst_tax_type, "cgst")
        self.assertEqual(journal_entry.accounts[2].gst_tax_type, "sgst")

        report = frappe.get_doc(
            {
                "doctype": "GSTR 3B Report",
                "company": "_Test Indian Registered Company",
                "company_gstin": "24AAQCA8719H1ZC",
                "year": getdate().year,
                "month_or_quarter": get_month(getdate()),
            }
        ).insert()

        output = json.loads(report.json_output)
        itc_reversed = {row["ty"]: row for row in output["itc_elg"]["itc_rev"]}

        self.assertEqual(itc_reversed["OTH"]["camt"], 9.0)
        self.assertEqual(itc_reversed["OTH"]["samt"], 9.0)
        self.assertEqual(output["itc_elg"]["itc_net"]["camt"], -9.0)
        self.assertEqual(output["itc_elg"]["itc_net"]["samt"], -9.0)

    def test_gstr_3b_report_includes_boe_in_import_of_goods(self):
        pi = create_purchase_invoice(supplier="_Test Foreign Supplier", update_stock=1)

        boe = make_bill_of_entry(pi.name)
        boe.items[0].customs_duty = 100
        boe.bill_of_entry_no = "BOE-001"
        boe.bill_of_entry_date = getdate()
        boe.save()
        boe.submit()

        today = getdate()

        report = frappe.get_doc(
            {
                "doctype": "GSTR 3B Report",
                "company": "_Test Indian Registered Company",
                "company_gstin": "24AAQCA8719H1ZC",
                "year": today.year,
                "month_or_quarter": get_month(today),
            }
        ).insert()

        output = json.loads(report.json_output)
        itc_available = {row["ty"]: row for row in output.get("itc_elg", {}).get("itc_avl", [])}

        self.assertEqual(itc_available["IMPG"].get("iamt"), 36.0)
        self.assertEqual(itc_available["IMPG"].get("csamt"), 0.0)

    def test_gstr_3b_report_includes_boe_cess_non_advol_in_csamt(self):
        pi = create_purchase_invoice(supplier="_Test Foreign Supplier", update_stock=1)

        boe = make_bill_of_entry(pi.name)
        boe.items[0].customs_duty = 100
        boe.bill_of_entry_no = "BOE-002"
        boe.bill_of_entry_date = getdate()

        create_cess_accounts()
        gst_accounts = get_gst_accounts_by_type(boe.company, "Input")
        boe.append(
            "taxes",
            {
                "charge_type": "On Item Quantity",
                "account_head": gst_accounts.cess_non_advol_account,
                "rate": 20,
                "cost_center": "Main - _TIRC",
                "item_wise_tax_rates": {},
            },
        )

        boe.save()
        boe.submit()

        today = getdate()

        report = frappe.get_doc(
            {
                "doctype": "GSTR 3B Report",
                "company": "_Test Indian Registered Company",
                "company_gstin": "24AAQCA8719H1ZC",
                "year": today.year,
                "month_or_quarter": get_month(today),
            }
        ).insert()

        output = json.loads(report.json_output)
        itc_available = {row["ty"]: row for row in output.get("itc_elg", {}).get("itc_avl", [])}

        self.assertEqual(itc_available["IMPG"].get("iamt"), 36.0)
        self.assertEqual(itc_available["IMPG"].get("csamt"), 20.0)

    def test_itc_from_pi_when_boe_not_applicable(self):
        """When is_boe_applicable=0, ITC should be reported from Purchase Invoice directly"""
        # Use SEZ registered supplier: has GSTIN + itc_classification = Import Of Goods
        # GST taxes on PI → is_boe_applicable auto-set to 0 (no BOE needed)
        pi = create_purchase_invoice(
            supplier="_Test Registered Supplier",
            supplier_address="_Test Registered Supplier-Billing-2",
            update_stock=1,
            is_out_state=True,
            do_not_save=1,
            do_not_submit=1,
        )
        pi.insert()
        pi.submit()

        expected_iamt = sum((item.igst_amount or 0) for item in pi.items)
        self.assertGreater(expected_iamt, 0)

        today = getdate()

        report = frappe.get_doc(
            {
                "doctype": "GSTR 3B Report",
                "company": "_Test Indian Registered Company",
                "company_gstin": "24AAQCA8719H1ZC",
                "year": today.year,
                "month_or_quarter": get_month(today),
            }
        ).insert()

        output = json.loads(report.json_output)
        itc_available = {row["ty"]: row for row in output.get("itc_elg", {}).get("itc_avl", [])}

        # ITC should be reported from Purchase Invoice
        self.assertEqual(itc_available["IMPG"].get("iamt"), expected_iamt)
        self.assertEqual(itc_available["IMPG"].get("csamt"), 0.0)

    def test_multi_item_itc_purchase_invoice_does_not_crash_gstr_3b(self):
        pi = create_purchase_invoice(is_in_state=True, do_not_save=1, do_not_submit=1)
        append_item(
            pi,
            frappe._dict(
                {
                    "doctype": "Purchase Invoice",
                    "item_code": "_Test Trading Goods 1",
                    "qty": 1,
                    "rate": 100,
                }
            ),
        )
        pi.insert()
        pi.submit()

        output = self.get_report_output()
        itc_available = {row["ty"]: row for row in output.get("itc_elg", {}).get("itc_avl", [])}

        self.assertEqual(itc_available["OTH"].get("camt"), 18.0)
        self.assertEqual(itc_available["OTH"].get("samt"), 18.0)
        self.assertEqual(itc_available["OTH"].get("iamt"), 0.0)
        self.assertEqual(itc_available["OTH"].get("csamt"), 0.0)

    def test_itc_from_boe_when_boe_applicable(self):
        """When is_boe_applicable=1, ITC should come from BOE, not from Purchase Invoice"""
        pi = create_purchase_invoice(supplier="_Test Foreign Supplier", update_stock=1)
        # PI auto-defaults is_boe_applicable=1 (no GST charged)
        self.assertEqual(pi.is_boe_applicable, 1)

        boe = make_bill_of_entry(pi.name)
        boe.items[0].customs_duty = 100
        boe.bill_of_entry_no = "BOE-004"
        boe.bill_of_entry_date = getdate()
        boe.save()
        boe.submit()

        today = getdate()

        report = frappe.get_doc(
            {
                "doctype": "GSTR 3B Report",
                "company": "_Test Indian Registered Company",
                "company_gstin": "24AAQCA8719H1ZC",
                "year": today.year,
                "month_or_quarter": get_month(today),
            }
        ).insert()

        output = json.loads(report.json_output)
        itc_available = {row["ty"]: row for row in output.get("itc_elg", {}).get("itc_avl", [])}

        # ITC should come from BOE (customs duty 100 * 36% = 36)
        self.assertEqual(itc_available["IMPG"].get("iamt"), 36.0)
        self.assertEqual(itc_available["IMPG"].get("csamt"), 0.0)

    def test_eco_rc_to_composition_not_double_reported_in_section_3_2(self):
        """
        An eco-operator RC invoice to a Registered Composition customer (inter-state)
        must appear in eco_reg_sup (table 3.1.1) but must NOT be reported again in
        comp_details (section 3.2).
        """
        create_sales_invoice(
            customer="_Test Registered Composition Customer",
            is_reverse_charge=True,
            ecommerce_gstin="29AABCF8078M1C8",
            is_out_state_rcm=True,
        )

        today = getdate()
        report = frappe.get_doc(
            {
                "doctype": "GSTR 3B Report",
                "company": "_Test Indian Registered Company",
                "company_gstin": "24AAQCA8719H1ZC",
                "year": today.year,
                "month_or_quarter": get_month(today),
            }
        ).insert()

        output = json.loads(report.json_output)

        # Taxable value must appear in eco_reg_sup (table 3.1.1)
        self.assertEqual(output["eco_dtls"]["eco_reg_sup"]["txval"], 100.0)

        # Must NOT be double-reported in section 3.2 comp_details
        self.assertEqual(output["inter_sup"]["comp_details"], [])

    def test_reverse_charge_sales_invoice(self):
        create_sales_invoice(
            customer="_Test Registered Customer",
            is_reverse_charge=True,
            item_code="_Test Trading Goods 1",
            rate=121,
            is_in_state_rcm=True,
        )

        output = self.get_report_output()

        self.assertEqual(output["sup_details"]["osup_det"]["txval"], 121.0)
        self.assertEqual(output["sup_details"]["osup_det"]["iamt"], 0.0)
        self.assertEqual(output["sup_details"]["osup_det"]["camt"], 0.0)
        self.assertEqual(output["sup_details"]["osup_det"]["samt"], 0.0)
        self.assertEqual(output["sup_details"]["osup_det"]["csamt"], 0.0)

    def test_inward_reverse_charge_purchase_invoice_updates_isup_rev(self):
        create_purchase_invoice(
            is_in_state_rcm=True,
            supplier="_Test Unregistered Supplier",
            is_reverse_charge=True,
            rate=100,
        )

        output = self.get_report_output()

        self.assertEqual(output["sup_details"]["isup_rev"]["txval"], 100.0)
        self.assertEqual(output["sup_details"]["isup_rev"]["iamt"], 0.0)
        self.assertEqual(output["sup_details"]["isup_rev"]["camt"], 9.0)
        self.assertEqual(output["sup_details"]["isup_rev"]["samt"], 9.0)
        self.assertEqual(output["sup_details"]["isup_rev"]["csamt"], 0.0)

    def test_taxable_sales_invoice(self):
        create_sales_invoice(customer="_Test Registered Customer", is_in_state=True)

        output = self.get_report_output()

        self.assertEqual(output["sup_details"]["osup_det"]["txval"], 100.0)
        self.assertEqual(output["sup_details"]["osup_det"]["camt"], 9.0)
        self.assertEqual(output["sup_details"]["osup_det"]["samt"], 9.0)
        self.assertEqual(output["sup_details"]["osup_det"]["iamt"], 0.0)

    def test_zero_rated_sales_invoice(self):
        create_sales_invoice(
            customer_address="_Test Registered Customer-Billing-1",
            is_export_with_gst=True,
            is_out_state=True,
            rate=555,
        )

        output = self.get_report_output()

        self.assertEqual(output["sup_details"]["osup_zero"]["txval"], 555.0)
        self.assertEqual(output["sup_details"]["osup_zero"]["iamt"], 99.9)
        self.assertEqual(output["sup_details"]["osup_zero"]["csamt"], 0.0)

    def test_nil_rated_sales_invoice(self):
        create_sales_invoice(item_tax_template="Nil-Rated - _TIRC")

        output = self.get_report_output()

        self.assertEqual(output["sup_details"]["osup_nil_exmp"]["txval"], 100.0)

    def test_exempted_sales_invoice(self):
        create_sales_invoice(gst_treatment="Exempted", rate=150)

        output = self.get_report_output()

        self.assertEqual(output["sup_details"]["osup_nil_exmp"]["txval"], 150.0)

        create_sales_invoice(item_code="_Test Non GST Item", rate=222)

        output = self.get_report_output()

        self.assertEqual(output["sup_details"]["osup_nongst"]["txval"], 222.0)

    def test_sales_ecommerce_9_5(self):
        create_sales_invoice(
            customer="_Test Registered Customer",
            is_reverse_charge=True,
            item_code="_Test Trading Goods 1",
            rate=100,
            ecommerce_gstin="29AABCF8078M1C8",
            is_in_state_rcm=True,
        )

        output = self.get_report_output()

        self.assertEqual(output["eco_dtls"]["eco_reg_sup"]["txval"], 100.0)

    def test_payment_entry_advance(self):
        create_advance_payment_entry()

        today = getdate()
        report = frappe.get_doc(
            {
                "doctype": "GSTR 3B Report",
                "company": "_Test Indian Registered Company",
                "company_gstin": "24AAQCA8719H1ZC",
                "year": today.year,
                "month_or_quarter": get_month(today),
            }
        ).insert()

        output = json.loads(report.json_output)

        self.assertEqual(output["sup_details"]["osup_det"]["txval"], 500.0)
        self.assertEqual(output["sup_details"]["osup_det"]["iamt"], 0.0)
        self.assertEqual(output["sup_details"]["osup_det"]["camt"], 45.0)
        self.assertEqual(output["sup_details"]["osup_det"]["samt"], 45.0)
        self.assertEqual(output["sup_details"]["osup_det"]["csamt"], 0.0)

    def test_payment_entry_adjustment(self):
        payment_doc = create_advance_payment_entry()
        create_sales_invoice_against_advance(payment_doc)

        today = getdate()
        report = frappe.get_doc(
            {
                "doctype": "GSTR 3B Report",
                "company": "_Test Indian Registered Company",
                "company_gstin": "24AAQCA8719H1ZC",
                "year": today.year,
                "month_or_quarter": get_month(today),
            }
        ).insert()

        output = json.loads(report.json_output)

        self.assertEqual(output["sup_details"]["osup_det"]["txval"], 500.0)
        self.assertEqual(output["sup_details"]["osup_det"]["iamt"], 0.0)
        self.assertEqual(output["sup_details"]["osup_det"]["camt"], 45.0)
        self.assertEqual(output["sup_details"]["osup_det"]["samt"], 45.0)
        self.assertEqual(output["sup_details"]["osup_det"]["csamt"], 0.0)

    def test_inter_state_advance_payment_entry(self):
        create_advance_payment_entry(
            customer_address="_Test Registered Customer-Billing-1",
            place_of_supply="29-Karnataka",
            is_in_state=0,
            is_out_state=1,
        )

        output = self.get_report_output()

        self.assertEqual(output["sup_details"]["osup_det"]["txval"], 500.0)
        self.assertEqual(output["sup_details"]["osup_det"]["iamt"], 90.0)
        self.assertEqual(output["sup_details"]["osup_det"]["camt"], 0.0)
        self.assertEqual(output["sup_details"]["osup_det"]["samt"], 0.0)

    def test_rcm_outward_liability(self):
        """RCM outward liability uses posting date while ITC uses claim period."""
        today = getdate()
        next_month = add_months(today, 1)
        next_period = format_period(next_month)

        pi = create_purchase_invoice(
            supplier="_Test Unregistered Supplier",
            is_reverse_charge=True,
            is_in_state_rcm=True,
            posting_date=today,
            do_not_submit=True,
        )
        pi.itc_claim_period = next_period
        pi.save()
        pi.submit()

        # -- Report for THIS month (filter_by ITC Claim Period) --
        report_this = frappe.get_doc(
            {
                "doctype": "GSTR 3B Report",
                "company": "_Test Indian Registered Company",
                "company_gstin": "24AAQCA8719H1ZC",
                "year": today.year,
                "month_or_quarter": get_month(today),
                "filter_by": "ITC Claim Period",
            }
        ).insert()
        output = json.loads(report_this.json_output)

        # Outward RCM liability always by posting date → invoice IS included
        self.assertEqual(output["sup_details"]["isup_rev"]["txval"], 100.0)
        # ITC by claim period → invoice is NOT included (deferred to next month)
        itc_section = {r["ty"]: r for r in output["itc_elg"]["itc_avl"]}
        self.assertEqual(itc_section.get("ISRC", {}).get("camt", 0.0), 0.0)
        self.assertEqual(itc_section.get("ISRC", {}).get("samt", 0.0), 0.0)

        # -- Report for NEXT month (filter_by ITC Claim Period) --
        report_next = frappe.get_doc(
            {
                "doctype": "GSTR 3B Report",
                "company": "_Test Indian Registered Company",
                "company_gstin": "24AAQCA8719H1ZC",
                "year": next_month.year,
                "month_or_quarter": get_month(next_month),
                "filter_by": "ITC Claim Period",
            }
        ).insert()
        output = json.loads(report_next.json_output)

        # Outward RCM by posting date → invoice is NOT in next month's liability
        self.assertEqual(output["sup_details"]["isup_rev"]["txval"], 0.0)
        # ITC by claim period → invoice IS in next month's ITC
        itc_section = {r["ty"]: r for r in output["itc_elg"]["itc_avl"]}
        self.assertEqual(itc_section.get("ISRC", {}).get("camt", 0.0), 9.0)
        self.assertEqual(itc_section.get("ISRC", {}).get("samt", 0.0), 9.0)

    def create_report(self, **kwargs):
        today = getdate()
        return frappe.get_doc(
            {
                "doctype": "GSTR 3B Report",
                "company": "_Test Indian Registered Company",
                "company_gstin": "24AAQCA8719H1ZC",
                "year": today.year,
                "month_or_quarter": get_month(today),
                **kwargs,
            }
        )

    def test_duplicate_report_is_not_allowed(self):
        self.create_report().insert()

        self.assertRaisesRegex(
            frappe.ValidationError,
            re.compile(r"already exists"),
            self.create_report().insert,
        )

    def test_generation_failure_is_persisted_and_published(self):
        """
        A failed background job must record its status and notify immediately:
        deferring the event would queue it against the transaction the re-raise
        is about to roll back, so the client would never learn it failed.

        The commit itself is skipped under frappe.flags.in_test, so this asserts
        the write rather than its durability.
        """
        with patch("frappe.enqueue_doc"):
            report = self.create_report(enqueue_report=1).insert()

        with (
            patch.object(GSTR3BReport, "_process_outward_itc", side_effect=Exception("boom")),
            patch("frappe.publish_realtime") as publish_realtime,
        ):
            self.assertRaises(Exception, report.generate)

        publish_realtime.assert_called_once()
        self.assertFalse(publish_realtime.call_args.kwargs["after_commit"])

        self.assertEqual(
            frappe.db.get_value("GSTR 3B Report", report.name, "generation_status"),
            "Failed",
        )

    def test_download_is_rejected_without_document_access(self):
        report = self.create_report().insert()

        test_user = frappe.get_doc("User", {"email": "test@example.com"})
        test_user.add_roles("Accounts User")

        user_permission = frappe.get_doc(
            {
                "doctype": "User Permission",
                "user": test_user.name,
                "allow": "Company",
                "for_value": "_Test Indian Unregistered Company",
            }
        ).insert(ignore_permissions=True)

        # addCleanup so a failing assertion can't leak the permission into other tests
        self.addCleanup(user_permission.delete, ignore_permissions=True)

        with self.set_user(test_user.name):
            self.assertRaises(frappe.PermissionError, make_json, report.name)

    def test_download_is_rejected_before_report_is_generated(self):
        report = self.create_report().insert()
        report.db_set("json_output", "")

        self.assertRaisesRegex(
            frappe.ValidationError,
            re.compile(r"Report data not found"),
            make_json,
            report.name,
        )

    def test_excel_download_uses_shared_file_name(self):
        """Excel export must use the same file name helper as the other downloads."""
        report = self.create_report().insert()
        file_name = get_file_name(report)

        self.assertEqual(file_name, f"GSTR-3B-24AAQCA8719H1ZC-{get_month(getdate())}-{getdate().year}")

        download_gstr3b_as_excel(report.name)

        self.assertEqual(frappe.local.response.filename, f"{file_name}.xlsx")
        self.assertTrue(frappe.local.response.filecontent)

    def test_print_format_renders_generated_report(self):
        """The GSTR-3B print format (used by the PDF download) renders without errors."""
        report = self.create_report().insert()

        html = frappe.get_print("GSTR 3B Report", report.name, print_format="GSTR-3B", no_letterhead=True)

        self.assertIn(report.company_gstin, html)

    def test_file_name_for_quarterly_report(self):
        """Quarterly values contain spaces, which must not leak into the file name."""
        report = self.create_report(month_or_quarter="Apr - Jun")

        self.assertEqual(
            get_file_name(report),
            f"GSTR-3B-24AAQCA8719H1ZC-Apr-Jun-{getdate().year}",
        )

    # ------------------------------------------------------------------ ISD Recipient Invoice
    def create_isd_recipient_invoice(self, ineligible=False, ratio=1.0):
        """An ISD Recipient Invoice booked against an external ISD, on the reporting GSTIN."""
        pi = (make_ineligible_isd_pi if ineligible else make_isd_pi)(self.isd_address.name)

        return create_recipient_invoice(
            company_address=self.COMPANY_ADDRESS,
            party_address=self.isd_address.name,
            external_isd_invoice_number=frappe.generate_hash(length=8),
            is_ineligible_for_itc=1 if ineligible else 0,
            source_items=make_source_item(pi, ratio=ratio),
        )

    @staticmethod
    def itc_row(output, table, ty):
        return next(row for row in output["itc_elg"][table] if row["ty"] == ty)

    def test_isd_recipient_invoice_in_itc_available(self):
        """The credit received lands in table 4(A)(4) under ty "ISD", built from the distributed_*
        heads on the source items (get_base_isd_query), and flows through to net ITC."""
        doc = self.create_isd_recipient_invoice()
        source_row = doc.source_items[0]

        # the source Purchase Invoice and the ISD are both in Gujarat, so the credit stays CGST/SGST
        self.assertTrue(flt(source_row.distributed_cgst))
        self.assertFalse(flt(source_row.distributed_igst))

        output = generate_gstr_3b_report()

        isd = self.itc_row(output, "itc_avl", "ISD")
        self.assertEqual(isd["camt"], flt(source_row.distributed_cgst, 2))
        self.assertEqual(isd["samt"], flt(source_row.distributed_sgst, 2))
        self.assertEqual(isd["iamt"], 0.0)
        self.assertEqual(isd["csamt"], 0.0)

        # nothing to reverse for an eligible invoice, so net ITC carries the full amount
        self.assertEqual(output["itc_elg"]["itc_net"]["camt"], isd["camt"])
        self.assertEqual(output["itc_elg"]["itc_net"]["samt"], isd["samt"])

    def test_ineligible_isd_recipient_invoice_nets_to_zero(self):
        """An ineligible source item is reported twice -- once into 4(A)(4) ISD and once into
        4(B) RUL -- so it cancels out of net ITC. This is the is_itc_reversed_for_isd path."""
        doc = self.create_isd_recipient_invoice(ineligible=True)
        source_row = doc.source_items[0]
        self.assertTrue(doc.is_ineligible_for_itc)

        output = generate_gstr_3b_report()

        isd = self.itc_row(output, "itc_avl", "ISD")
        self.assertEqual(isd["camt"], flt(source_row.distributed_cgst, 2))
        self.assertEqual(isd["samt"], flt(source_row.distributed_sgst, 2))

        rul = self.itc_row(output, "itc_rev", "RUL")
        self.assertEqual(rul["camt"], isd["camt"])
        self.assertEqual(rul["samt"], isd["samt"])

        self.assertEqual(output["itc_elg"]["itc_net"]["camt"], 0.0)
        self.assertEqual(output["itc_elg"]["itc_net"]["samt"], 0.0)

    def test_credit_note_only_period_nets_negative(self):
        """A period whose only ISD activity is a reversal must report negative ITC in 4(A)(4)
        rather than clamping to zero."""
        pi = make_isd_pi(self.isd_address.name)
        doc = create_recipient_invoice(
            company_address=self.COMPANY_ADDRESS,
            party_address=self.isd_address.name,
            external_isd_invoice_number=frappe.generate_hash(length=8),
            is_credit_note=1,
            source_items=make_source_item(pi, is_credit_note=1),
        )
        source_row = doc.source_items[0]
        self.assertLess(flt(source_row.distributed_cgst), 0)

        output = generate_gstr_3b_report()

        isd = self.itc_row(output, "itc_avl", "ISD")
        self.assertLess(isd["camt"], 0)
        self.assertEqual(isd["camt"], flt(source_row.distributed_cgst, 2))
        self.assertEqual(isd["samt"], flt(source_row.distributed_sgst, 2))

        self.assertEqual(output["itc_elg"]["itc_net"]["camt"], isd["camt"])
        self.assertEqual(output["itc_elg"]["itc_net"]["samt"], isd["samt"])


def generate_gstr_3b_report():
    """Generate the current month's GSTR-3B and return its JSON output."""
    today = getdate()
    filters = {
        "company": "_Test Indian Registered Company",
        "company_gstin": "24AAQCA8719H1ZC",
        "year": today.year,
        "month_or_quarter": get_month(today),
    }
    frappe.db.delete("GSTR 3B Report", filters=filters)

    return json.loads(frappe.get_doc({"doctype": "GSTR 3B Report", **filters}).insert().json_output)


def create_sales_invoices():
    create_sales_invoice(is_in_state=True)
    create_sales_invoice(
        customer="_Test Registered Composition Customer",
        is_out_state=True,
    )
    create_sales_invoice(
        customer="_Test Unregistered Customer",
        is_in_state=True,
    )
    # Unregistered Out of state
    create_sales_invoice(
        customer="_Test Unregistered Customer",
        is_out_state=True,
        place_of_supply="06-Haryana",
        rate=111,
    )
    # Same Item Nil-Rated
    create_sales_invoice(item_tax_template="Nil-Rated - _TIRC")
    # Non Gst item
    create_sales_invoice(item_code="_Test Non GST Item", rate=222)
    # Zero Rated
    create_sales_invoice(
        customer_address="_Test Registered Customer-Billing-1",
        is_export_with_gst=False,
        rate=444,
    )
    create_sales_invoice(
        customer_address="_Test Registered Customer-Billing-1",
        is_export_with_gst=True,
        is_out_state=True,
        rate=555,
    )
    # E-commerce reverse charge
    create_sales_invoice(
        customer="_Test Registered Customer",
        is_reverse_charge=True,
        item_code="_Test Trading Goods 1",
        rate=100,
        ecommerce_gstin="29AABCF8078M1C8",
        is_in_state_rcm=True,
    )
    # Reverse Charge Sales
    create_sales_invoice(
        customer="_Test Registered Customer",
        is_reverse_charge=True,
        item_code="_Test Trading Goods 1",
        rate=121,
        is_in_state_rcm=True,
    )
    # Exempted item (same section as Nil-Rated: osup_nil_exmp)
    create_sales_invoice(gst_treatment="Exempted", rate=150)
    # UIN Holders inter-state → osup_det (txval+200, iamt+36) and uin_details (pos=29)
    create_sales_invoice(
        customer_address="_Test Registered Customer-Billing-4",
        is_out_state=True,
        rate=200,
    )


def create_purchase_invoices():
    create_purchase_invoice(is_in_state=True)
    create_purchase_invoice(rate=250, qty=1, is_in_state=True)
    create_purchase_invoice(supplier="_Test Registered Composition Supplier")
    create_purchase_invoice(
        is_in_state_rcm=True,
        supplier="_Test Unregistered Supplier",
        is_reverse_charge=True,
    )
    # Intra-state Nil-Rated purchase → inward_sup GST intra
    create_purchase_invoice(item_code="_Test Nil Rated Item", rate=100)
    # Non-GST purchase → inward_sup NONGST intra
    create_purchase_invoice(item_code="_Test Non GST Item", rate=200)
    # PoS ineligible ITC → itc_inelg OTH iamt=36 (18% IGST on 200, PoS≠company state)
    create_purchase_invoice(
        supplier="_Test Registered InterState Supplier",
        is_out_state=True,
        place_of_supply="29-Karnataka",
        rate=200,
        qty=1,
    )
    # Section 17(5) → itc_avl OTH +9/+9 and itc_rev RUL +9/+9 (net zero change)
    pi = create_purchase_invoice(is_in_state=True, rate=100, qty=1, do_not_save=True)
    pi.items[0].is_ineligible_for_itc = 1
    pi.save()
    pi.submit()
    # Inter-state Non-GST purchase → inward_sup NONGST inter=300
    create_purchase_invoice(
        item_code="_Test Non GST Item",
        rate=300,
        supplier="_Test Registered InterState Supplier",
        is_out_state=True,
    )


def create_advance_payment_entry(do_not_submit=False, **kwargs):
    payment_doc = create_transaction(
        **{
            "doctype": "Payment Entry",
            "payment_type": "Receive",
            "mode_of_payment": "Cash",
            "company_address": "_Test Indian Registered Company-Billing",
            "party_type": "Customer",
            "party": "_Test Registered Customer",
            "customer_address": "_Test Registered Customer-Billing",
            "paid_to": "Cash - _TIRC",
            "paid_amount": 500,
            "is_in_state": 1,
            "do_not_save": True,
            **kwargs,
        }
    )

    payment_doc.setup_party_account_field()
    payment_doc.set_missing_values()
    payment_doc.set_exchange_rate()
    payment_doc.received_amount = payment_doc.paid_amount / payment_doc.target_exchange_rate
    payment_doc.save()

    if not do_not_submit:
        payment_doc.submit()

    return payment_doc


def create_sales_invoice_against_advance(payment_doc):
    invoice_doc = create_transaction(
        doctype="Sales Invoice",
        customer="_Test Registered Customer",
        is_in_state=1,
        do_not_submit=True,
    )

    invoice_doc.set_advances()
    for row in invoice_doc.advances:
        row.allocated_amount = invoice_doc.net_total if row.reference_name == payment_doc.name else 0

    invoice_doc.submit()
    return invoice_doc
