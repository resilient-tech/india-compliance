# Copyright (c) 2022, Resilient Tech and Contributors
# See license.txt

import datetime
import json
from unittest.mock import patch

import frappe
from frappe.core.doctype.communication.email import make
from frappe.tests import IntegrationTestCase, change_settings
from frappe.tests.utils import make_test_objects
from frappe.utils import formatdate, getdate

from india_compliance.gst_india.doctype.bill_of_entry.bill_of_entry import (
    make_bill_of_entry,
)
from india_compliance.gst_india.doctype.gstr_import_log.gstr_import_log import (
    create_import_log,
)
from india_compliance.gst_india.doctype.isd_distribution_invoice.test_isd_distribution_invoice import (
    create_recipient_invoice,
    make_isd_pi,
    make_source_item,
    setup_isd_fixtures,
)
from india_compliance.gst_india.doctype.purchase_reconciliation_tool.purchase_reconciliation_tool import (
    AutoReconcile,
    BuildExcel,
    generate_excel_attachment,
    get_date_range_and_check_missing_documents,
)
from india_compliance.gst_india.utils import get_data_file_path
from india_compliance.gst_india.utils.gstr_2 import save_gstr_2a, save_gstr_2b
from india_compliance.gst_india.utils.itc_claim import (
    ITC_CLAIM_PERIOD_DEFERRED,
    format_period,
)
from india_compliance.gst_india.utils.tests import (
    create_purchase_invoice as _create_purchase_invoice,
)
from india_compliance.gst_india.utils.tests import gstr_3b_filed_on_portal

IGNORE_TEST_RECORD_DEPENDENCIES = ["Company"]

PURCHASE_INVOICE_DEFAULT_ARGS = {
    "bill_no": "BILL-23-00001",
    "bill_date": "2023-12-11",
    "qty": 10,
    "rate": 1000,
    "is_in_state": 1,
    "posting_date": "2023-12-11",
    "set_posting_time": 1,
}
INWARD_SUPPLY_DEFAULT_ARGS = {
    "company": "_Test Indian Registered Company",
    "company_gstin": "24AAQCA8719H1ZC",
    "supplier_name": "_Test Registered Supplier",
    "bill_no": "BILL-23-00001",
    "bill_date": "2023-12-11",
    "classification": "B2B",
    "doc_type": "Invoice",
    "supply_type": "Regular",
    "place_of_supply": "24-Gujarat",
    "supplier_gstin": "24AABCR6898M1ZN",
    "items": [{"taxable_value": 10000, "rate": 18, "sgst": 900, "cgst": 900}],
    "document_value": 11800,
    "itc_availability": "Yes",
    "return_period_2b": "122023",
    "gen_date_2b": "2023-12-11",
}
BILL_OF_ENTRY_DEFAULT_ARGS = {
    "supplier": "_Test Foreign Supplier",
    "supplier_gstin": "",
    "gst_category": "Overseas",
    "is_in_state": 0,
    "posting_date": "2023-12-11",
    "set_posting_time": 1,
}


class TestPurchaseReconciliationTool(IntegrationTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        # create 2023-2024 fiscal year. ignore_if_duplicate only covers a clash on the name, and
        # Fiscal Year rejects any overlap: a site carrying ERPNext's calendar-year fixtures
        # already covers these dates, so there is nothing to create.
        if not frappe.db.exists(
            "Fiscal Year",
            {"year_start_date": ("<=", "2024-03-31"), "year_end_date": (">=", "2023-04-01")},
        ):
            frappe.new_doc("Fiscal Year").update(
                {
                    "year_start_date": "2023-04-01",
                    "year_end_date": "2024-03-31",
                    "year": "2023-2024",
                }
            ).insert()

        cls.test_data = frappe.get_file_json(
            frappe.get_app_path(
                "india_compliance",
                "gst_india",
                "data",
                "test_purchase_reconciliation_tool.json",
            )
        )

        cls.create_test_data()
        setup_isd_fixtures(cls)

    def setUp(self):
        recipients = frappe.get_all(
            "ISD Recipient Invoice", filters={"company": "_Test Indian Registered Company"}, pluck="name"
        )
        if recipients:
            frappe.db.delete("ISD Source Item", {"parent": ("in", recipients)})
            frappe.db.delete("ISD Recipient Invoice", {"name": ("in", recipients)})

    def test_purchase_reconciliation_tool(self):
        blank_gstin = create_purchase_invoice(
            bill_no="BLANK-GSTIN-001", bill_date="2023-12-11", posting_date="2023-12-11"
        )
        frappe.db.set_value("Purchase Invoice", blank_gstin.name, "company_gstin", "")

        purchase_reconciliation_tool = frappe.get_doc("Purchase Reconciliation Tool")
        purchase_reconciliation_tool.update(
            {
                # Reconcile all companies
                "company_gstin": "All",
                "period": "Custom",
                "from_date": "2023-11-01",
                "to_date": "2023-12-31",
                "gst_return": "GSTR 2B",
            }
        )

        reconciled_data = purchase_reconciliation_tool.reconcile_and_generate_data()

        for row in reconciled_data:
            for key, value in row.items():
                if isinstance(value, datetime.date):
                    row[key] = str(value)

        matched = 0

        for row in reconciled_data:
            expected = self.reconciled_data.get((row.purchase_invoice_name, row.inward_supply_name))
            if not expected:
                continue

            self.assertDictEqual(row, expected)
            matched += 1

        self.assertEqual(matched, len(self.reconciled_data))
        self.assertNotIn(blank_gstin.name, {row.purchase_invoice_name for row in reconciled_data})

        matched_row = next(
            row for row in reconciled_data if row.purchase_invoice_name and row.inward_supply_name
        )
        details = purchase_reconciliation_tool.get_invoice_details(
            matched_row.purchase_invoice_name, matched_row.inward_supply_name
        )

        self.assertEqual(details._inward_supply.return_period_2b, "122023")
        self.assertEqual(details._purchase_invoice.itc_claim_period, "122023")

        exported_fields = [
            column["fieldname"] for column in BuildExcel(purchase_reconciliation_tool, {}).invoice_header
        ]

        self.assertIn("return_period_2b", exported_fields)
        self.assertIn("itc_claim_period", exported_fields)

        only_in_books = create_purchase_invoice(
            bill_no="EXPORT-BOOKS-001", bill_date="2023-12-11", posting_date="2023-12-11", qty=7, rate=1100
        )
        only_in_2b = create_gst_inward_supply(
            company_gstin="27AAQCA8719H1Z6",
            bill_no="EXPORT-2B-001",
            place_of_supply="27-Maharashtra",
            items=[{"taxable_value": 7700, "rate": 18, "igst": 1386}],
            document_value=9086,
        )
        export = BuildExcel(
            purchase_reconciliation_tool.as_dict(),
            {
                "purchases": [matched_row.purchase_invoice_name, only_in_books.name],
                "inward_supplies": [matched_row.inward_supply_name, only_in_2b.name],
                "supplier_summary": [
                    {
                        "supplier_name": "_Test Registered Supplier",
                        "supplier_gstin": "24AABCR6898M1ZN",
                        "inward_supply_count": 2,
                        "purchase_count": 2,
                    }
                ],
            },
        )
        self.assertEqual(export.get_supplier_data()[0]["supplier_gstin"], "24AABCR6898M1ZN")

        invoice_rows = export.get_invoice_data()
        exported_only_in_2b = next(
            row for row in invoice_rows if row["inward_supply_name"] == only_in_2b.name
        )
        self.assertIsNone(exported_only_in_2b["purchase_supplier_gstin"])
        self.assertEqual(exported_only_in_2b["inward_supply_supplier_gstin"], "24AABCR6898M1ZN")

        exported_only_in_books = next(
            row for row in invoice_rows if row["purchase_invoice_name"] == only_in_books.name
        )
        self.assertEqual(exported_only_in_books["purchase_bill_no"], "EXPORT-BOOKS-001")
        self.assertEqual(exported_only_in_books["purchase_supplier_gstin"], "24AABCR6898M1ZN")
        self.assertIsNone(exported_only_in_books["inward_supply_bill_no"])

        exported_company_gstins = {
            row["purchase_invoice_name"] or row["inward_supply_name"]: (
                row["purchase_company_gstin"] or "",
                row["inward_supply_company_gstin"] or "",
            )
            for row in invoice_rows
        }

        self.assertDictEqual(
            exported_company_gstins,
            {
                matched_row.purchase_invoice_name: (
                    matched_row.purchase_company_gstin,
                    matched_row.inward_supply_company_gstin,
                ),
                only_in_books.name: ("24AAQCA8719H1ZC", ""),
                only_in_2b.name: ("", "27AAQCA8719H1Z6"),
            },
        )

    @classmethod
    def create_test_data(cls):
        frappe.db.set_single_value("GST Settings", "enable_overseas_transactions", 1)
        test_cases = cls.test_data.get("TEST_CASES")

        make_test_objects("Address", cls.test_data.get("ADDRESSES"), reset=True)

        cls.reconciled_data = frappe._dict()

        for test_case in test_cases.values():
            for value in test_case:
                if value.get("PURCHASE_INVOICE"):
                    pi = create_purchase_invoice(**value.get("PURCHASE_INVOICE"))

                elif value.get("BILL_OF_ENTRY"):
                    pi = create_boe(**value.get("BILL_OF_ENTRY"))

                if value.get("INWARD_SUPPLY"):
                    gst_is = create_gst_inward_supply(**value.get("INWARD_SUPPLY"))

                _reconciled_data = value.get("RECONCILED_DATA")

                _reconciled_data["purchase_invoice_name"] = pi.get("name")
                _reconciled_data["inward_supply_name"] = gst_is.get("name")

                cls.reconciled_data[(pi.get("name"), gst_is.get("name"))] = _reconciled_data

        frappe.db.set_single_value("GST Settings", "enable_overseas_transactions", 0)

    @change_settings("GST Settings", {"enable_overseas_transactions": 1})
    def test_bill_of_entry_over_multiple_invoices_is_one_row(self):
        dates = {"bill_date": "2023-08-11", "posting_date": "2023-08-11"}

        # no GST taxes on the invoice: that is what makes an import BoE-applicable
        invoices = [
            create_purchase_invoice(
                bill_no=f"BOE-MULTI-{index}",
                supplier="_Test Foreign Supplier",
                supplier_gstin="",
                gst_category="Overseas",
                is_in_state=0,
                **dates,
            )
            for index in (1, 2)
        ]

        boe = make_bill_of_entry(invoices[0].name)
        boe.get_items_from_purchase_invoice([invoices[1].name])
        boe.update(
            {
                "bill_of_entry_no": "BOE-MULTI-PI",
                "bill_of_entry_date": dates["bill_date"],
                "posting_date": dates["posting_date"],
            }
        )
        boe.save(ignore_permissions=True).submit()

        # the BoE really does span both invoices, else the test proves nothing
        self.assertEqual(
            {item.purchase_invoice for item in boe.items},
            {invoice.name for invoice in invoices},
        )

        tool = frappe.get_doc("Purchase Reconciliation Tool")
        tool.update(
            {
                "company": "_Test Indian Registered Company",
                "company_gstin": "24AAQCA8719H1ZC",
                "period": "Custom",
                "from_date": "2023-08-01",
                "to_date": "2023-08-31",
                "gst_return": "GSTR 2B",
            }
        )
        rows = [row for row in tool.reconcile_and_generate_data() if row.purchase_invoice_name == boe.name]

        self.assertEqual(len(rows), 1, "a Bill of Entry must reconcile as exactly one row")
        row = rows[0]

        self.assertEqual(row.purchase_doctype, "Bill of Entry")
        self.assertEqual(row.supplier, invoices[0].supplier)
        self.assertEqual(row.supplier_name, invoices[0].supplier_name)
        self.assertEqual(row.bill_no, boe.bill_of_entry_no)
        self.assertEqual(row.classification, "IMPG")
        self.assertEqual(row.match_status, "Only in Books")

        # nothing to reconcile against, so the differences are the BoE's own totals, summed
        # over every item of both invoices rather than taken from one of them
        self.assertEqual(row.taxable_value_difference, -boe.total_taxable_value)
        self.assertEqual(row.tax_difference, -sum(item.igst_amount for item in boe.items))

        # the detail view keeps the BoE doc, so the per-invoice fields can be checked directly
        purchase = tool.get_invoice_details(boe.name, None)._purchase_invoice
        self.assertEqual(purchase.taxable_value, boe.total_taxable_value)
        self.assertEqual(purchase.igst, sum(item.igst_amount for item in boe.items))

        # reported for SEZ invoices only, so an overseas import carries none of them
        self.assertIsNone(purchase.supplier_gstin)
        self.assertIsNone(purchase.gst_category)
        self.assertIsNone(purchase.place_of_supply)

    @change_settings("Buying Settings", {"supp_master_name": "Naming Series"})
    def test_supplier_name_of_unbooked_invoice_is_the_supplier_title(self):
        """An unbooked row shows "Unknown" despite a known name, or a docname instead of the name."""
        supplier = frappe.get_doc(
            {
                "doctype": "Supplier",
                "supplier_name": "_Test Series Named Supplier",
                "supplier_type": "Company",
                "gstin": "24AANFA2641L1ZF",
                "gst_category": "Registered Regular",
            }
        ).insert()

        # else the test proves nothing: the docname must differ from the supplier name
        self.assertNotEqual(supplier.name, supplier.supplier_name)

        # 2A/2B need not report the supplier's name, which is what makes the guess necessary
        gst_is = create_gst_inward_supply(
            supplier_name="",
            supplier_gstin=supplier.gstin,
            bill_no="RECO-NAME-001",
            bill_date="2024-02-10",
            return_period_2b="022024",
            gen_date_2b="2024-02-14",
        )

        prt = frappe.get_doc("Purchase Reconciliation Tool")
        prt.update(
            {
                "company_gstin": "24AAQCA8719H1ZC",
                "period": "Custom",
                "from_date": "2024-02-01",
                "to_date": "2024-02-29",
                "gst_return": "GSTR 2B",
            }
        )
        rows = [row for row in prt.reconcile_and_generate_data() if row.inward_supply_name == gst_is.name]

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].match_status, "Only in 2A/2B")
        self.assertEqual(rows[0].supplier, supplier.name)
        self.assertEqual(rows[0].supplier_name, supplier.supplier_name)

        # with no supplier: the row's own 2B name, then the GSTIN record (legal name before trade
        # name), then the 2B name on the GSTIN's latest invoice from any company
        frappe.get_doc(
            {
                "doctype": "GSTIN",
                "gstin": "24AADFT5917A1ZK",
                "legal_name": "_Test Legal Name",
                "trade_name": "_Test Trade Name",
                "status": "Active",
            }
        ).insert()

        unbooked = {}
        for key, supplier_gstin, supplier_name, bill_no, bill_date, company_gstin, return_period in (
            # the 2B with the older invoice is downloaded last
            (
                None,
                "24AUTPV8831F1ZZ",
                "_Test Name From Another 2B Row",
                "RECO-NAME-006",
                "2024-01-20",
                "27AAQCA8719H1Z6",
                "012024",
            ),
            (
                None,
                "24AUTPV8831F1ZZ",
                "_Test Older 2B Name",
                "RECO-NAME-005",
                "2024-01-05",
                "24AAQCA8719H1ZC",
                "012024",
            ),
            ("2B name", "24AUTPV8831F1ZZ", "", "RECO-NAME-007", "2024-01-10", "24AAQCA8719H1ZC", "022024"),
            (
                "own name",
                "24AADFT5917A1ZK",
                "_Test Own 2B Name",
                "RECO-NAME-009",
                "2024-01-10",
                "24AAQCA8719H1ZC",
                "022024",
            ),
            (
                None,
                "24AADFT5917A1ZK",
                "_Test Newer 2B Name",
                "RECO-NAME-010",
                "2024-01-10",
                "24AAQCA8719H1ZC",
                "012024",
            ),
            (
                "gstin record",
                "24AADFT5917A1ZK",
                "",
                "RECO-NAME-008",
                "2024-01-10",
                "24AAQCA8719H1ZC",
                "022024",
            ),
        ):
            gst_is_row = create_gst_inward_supply(
                supplier_name=supplier_name,
                supplier_gstin=supplier_gstin,
                company_gstin=company_gstin,
                bill_no=bill_no,
                bill_date=bill_date,
                return_period_2b=return_period,
                gen_date_2b="2024-02-14",
            )
            if key:
                unbooked[key] = gst_is_row.name

        rows = {row.inward_supply_name: row for row in prt.reconcile_and_generate_data()}
        self.assertEqual(rows[unbooked["own name"]].supplier_name, "_Test Own 2B Name")
        self.assertEqual(rows[unbooked["gstin record"]].supplier_name, "_Test Legal Name")
        self.assertEqual(rows[unbooked["2B name"]].supplier, "")
        self.assertEqual(rows[unbooked["2B name"]].supplier_name, "_Test Name From Another 2B Row")

        # the detail view loads this one row alone, with no other 2B row beside it
        detail = frappe.get_doc(prt.as_dict()).get_invoice_details(None, unbooked["2B name"])
        self.assertEqual(detail.supplier_name, "_Test Name From Another 2B Row")

    def test_supplier_file_is_named_as_in_the_supplier_tab(self):
        """The emailed file takes an invoice's "Unknown" instead of the supplier tab's name."""
        gst_is = create_gst_inward_supply(
            supplier_name="",
            supplier_gstin="24AQTPC8950E1ZO",
            bill_no="RECO-FILE-001",
            bill_date="2024-02-10",
            return_period_2b="022024",
            gen_date_2b="2024-02-14",
        )
        data = {
            "match_summary": [],
            "supplier_summary": [{"supplier_name": "M/S Shree Traders", "supplier_gstin": "24AQTPC8950E1ZO"}],
            "purchases": [],
            "inward_supplies": [gst_is.name],
        }
        doc = {
            "doctype": "Purchase Reconciliation Tool",
            "company": "_Test Indian Registered Company",
            "company_gstin": "24AAQCA8719H1ZC",
            "from_date": "2024-02-01",
            "to_date": "2024-02-29",
            "gst_return": "GSTR 2B",
            "include_ignored": 0,
        }

        file = generate_excel_attachment(json.dumps(data), json.dumps(doc))[0]
        # frappe suffixes the name when a file left by an aborted run already has it
        self.assertTrue(file.file_name.startswith("MS_Shree_Traders_24AQTPC8950E1ZO"), file.file_name)

        # kept with the email like other export files
        self.assertTrue(file.is_private)
        communication = make(
            recipients="supplier@example.com", subject="Reconciliation", content="-", attachments=[file.name]
        )
        attachment = frappe.get_doc(
            "File", {"attached_to_doctype": "Communication", "attached_to_name": communication["name"]}
        )
        self.assertTrue(attachment.is_private)
        self.assertEqual(attachment.get_content(), file.get_content())

    def test_link_options_show_bill_number_as_typed(self):
        gst_is = create_gst_inward_supply(bill_no="A&B<1", bill_date="2024-02-10", return_period_2b="022024")
        prt = frappe.get_doc(
            {
                "doctype": "Purchase Reconciliation Tool",
                "company": gst_is.company,
                "company_gstin": gst_is.company_gstin,
                "from_date": "2024-02-01",
                "to_date": "2024-02-29",
                "gst_return": "GSTR 2B",
            }
        )
        filters = {
            "supplier_gstin": gst_is.supplier_gstin,
            "from_date": "2024-02-01",
            "to_date": "2024-02-29",
        }

        options = prt.get_link_options("GST Inward Supply", filters)["options"]
        option = next(option for option in options if option.name == gst_is.name)
        self.assertTrue(option.description.startswith("A&B&lt;1,"), option.description)

    def test_itc_claim_period_on_reconciliation_match(self):
        """
        Test ITC Claim Period is updated when a Purchase Invoice is matched
        with a GST Inward Supply during reconciliation.
        """
        pinv = create_purchase_invoice(
            bill_no="ITC-REC-003",
            bill_date="2023-09-15",
            posting_date="2023-09-15",
        )

        gst_is = create_gst_inward_supply(
            bill_no="ITC-REC-003",
            bill_date="2023-09-15",
            return_period_2b="012024",
        )

        prt = frappe.get_doc("Purchase Reconciliation Tool")
        prt.update(
            {
                "company_gstin": "24AAQCA8719H1ZC",
                "period": "Custom",
                "from_date": "2023-09-01",
                "to_date": "2024-01-31",
                "gst_return": "GSTR 2B",
            }
        )
        prt.reconcile_and_generate_data()

        itc_claim_period = frappe.db.get_value("Purchase Invoice", pinv.name, "itc_claim_period")
        self.assertEqual(itc_claim_period, gst_is.return_period_2b)

        mid_month_pinv = create_purchase_invoice(
            bill_no="ITC-REC-008",
            bill_date="2023-09-20",
            posting_date="2023-09-20",
        )
        create_gst_inward_supply(
            bill_no="ITC-REC-008",
            bill_date="2023-09-20",
            return_period_2b="012024",
        )

        prt.update({"from_date": "2023-09-15", "to_date": "2024-01-10"})
        rows = [row for row in prt.reconcile_and_generate_data() if row.bill_no == "ITC-REC-008"]

        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0].inward_supply_name)
        itc_claim_period = frappe.db.get_value("Purchase Invoice", mid_month_pinv.name, "itc_claim_period")
        self.assertEqual(itc_claim_period, "012024")

    def test_auto_reconcile_matches_without_storing_the_company(self):
        stored_tool = frappe.db.get_singles_dict("Purchase Reconciliation Tool")
        posting_date = str(getdate())
        return_period = getdate().strftime("%m%Y")
        pinv = create_purchase_invoice(
            bill_no="AUTO-RECO-001", bill_date=posting_date, posting_date=posting_date
        )
        gst_is = create_gst_inward_supply(
            bill_no="AUTO-RECO-001", bill_date=posting_date, return_period_2b=return_period
        )
        create_purchase_invoice(bill_no="AUTO-RECO-002", bill_date=posting_date, posting_date=posting_date)
        ignored_gst_is = create_gst_inward_supply(
            bill_no="AUTO-RECO-002", bill_date=posting_date, return_period_2b=return_period
        )
        ignored_pinv = create_purchase_invoice(
            bill_no="AUTO-RECO-003", bill_date=posting_date, posting_date=posting_date
        )
        create_gst_inward_supply(
            bill_no="AUTO-RECO-003", bill_date=posting_date, return_period_2b=return_period
        )
        frappe.get_doc("Purchase Reconciliation Tool").apply_action(
            [
                {"inward_supply_name": ignored_gst_is.name},
                {"purchase_doctype": "Purchase Invoice", "purchase_invoice_name": ignored_pinv.name},
            ],
            "Ignore",
        )

        AutoReconcile().reconcile_purchases_for_company("_Test Indian Registered Company")

        self.assertEqual(frappe.db.get_value("GST Inward Supply", gst_is.name, "link_name"), pinv.name)
        self.assertFalse(frappe.db.get_value("GST Inward Supply", ignored_gst_is.name, "link_name"))
        self.assertEqual(
            frappe.db.get_value("Purchase Invoice", ignored_pinv.name, "reconciliation_status"), "Ignored"
        )
        self.assertEqual(frappe.db.get_singles_dict("Purchase Reconciliation Tool"), stored_tool)

    def test_auto_download_downloads_2a_again_until_3b_is_filed(self):
        gstin = "24AAQCA8719H1ZC"
        tool_module = (
            "india_compliance.gst_india.doctype.purchase_reconciliation_tool.purchase_reconciliation_tool"
        )
        for period in ("102032", "112032", "122032"):
            create_import_log(gstin, "GSTR2a", period, classification="B2B")
            create_import_log(gstin, "GSTR2b", period)

        def download(gstin, periods):
            for period in periods:
                create_import_log(gstin, "GSTR2a", period, classification="B2B")

        with (
            self.freeze_time("2032-12-20"),
            change_settings("GST Settings", {"inward_supply_period": 3}),
            gstr_3b_filed_on_portal(gstin, "102032"),
            patch.object(AutoReconcile, "is_reconciliation_enabled", return_value=True),
            patch.object(AutoReconcile, "get_gstins_with_valid_credentials", return_value={gstin}),
            patch(f"{tool_module}.update_gstr_returns_info"),
            patch(f"{tool_module}.download_gstr_2b") as download_gstr_2b,
            patch(f"{tool_module}.download_gstr_2a", side_effect=download) as download_gstr_2a,
        ):
            AutoReconcile().download_gst_returns()
            # a filed month that was never downloaded is still fetched once
            frappe.db.delete(
                "GSTR Import Log", {"gstin": gstin, "return_period": "102032", "return_type": "GSTR2a"}
            )
            AutoReconcile().download_gst_returns()

        downloaded_periods = [set(call.args[1]) for call in download_gstr_2a.call_args_list]
        self.assertEqual(downloaded_periods, [{"112032", "122032"}, {"112032", "122032"}, {"102032"}])
        download_gstr_2b.assert_not_called()

    def test_import_history_lists_only_generated_2b_months(self):
        tool = frappe.get_doc("Purchase Reconciliation Tool")

        for today, date_range, expected in (
            ("2031-12-05", ["2031-11-01", "2031-11-30"], "No Pending Downloads"),
            ("2031-12-05", ["2031-10-15", "2031-11-30"], [["102031", {"24AAQCA8719H1ZC"}]]),
            ("2031-12-20", ["2031-11-01", "2031-11-30"], [["112031", {"24AAQCA8719H1ZC"}]]),
        ):
            with self.freeze_time(today):
                history = tool.get_import_history("24AAQCA8719H1ZC", "GSTR2b", date_range)

            self.assertEqual(history["pending_download"], expected, f"today {today}, range {date_range}")

    def test_missing_2b_alert_follows_custom_dates(self):
        gstin = "24AAQCA8719H1ZC"
        company = "_Test Indian Registered Company"
        save_gstr_2b(gstin, "102031", frappe._dict(data=frappe._dict(gstin=gstin, docdata={})))

        for period, date_range, expected in (
            ("Custom", ["2031-10-01", "2031-11-30"], True),
            ("Custom", ["2031-10-01", "2031-10-31"], False),
            ("Custom", ["2031-10-01", None], None),
            ("Last Month", [None, None], True),
        ):
            with self.freeze_time("2031-12-20"):
                result = get_date_range_and_check_missing_documents(period, company, gstin, *date_range)

            if expected is None:
                self.assertIsNone(result, date_range)
                continue

            if period != "Custom":
                date_range = [datetime.date(2031, 11, 1), datetime.date(2031, 11, 30)]

            self.assertEqual(list(result["date_range"]), date_range, period)
            self.assertEqual(result["has_missing_2b_documents"], expected, date_range)

        # gstin access
        test_user = frappe.get_doc("User", {"email": "test@example.com"}).name
        user_permission = frappe.get_doc(
            {
                "doctype": "User Permission",
                "user": test_user,
                "allow": "Company",
                "for_value": "_Test Indian Unregistered Company",
            }
        ).insert(ignore_permissions=True)
        self.addCleanup(frappe.clear_cache, user=test_user)
        self.addCleanup(user_permission.delete, ignore_permissions=True)
        frappe.clear_cache(user=test_user)

        with self.set_user(test_user), self.freeze_time("2031-12-20"):
            for company_gstin in (gstin, "All"):
                self.assertRaises(
                    frappe.PermissionError,
                    get_date_range_and_check_missing_documents,
                    "Last Month",
                    company,
                    company_gstin,
                )

        user_permission.db_set("for_value", company)
        frappe.clear_cache(user=test_user)

        with self.set_user(test_user), self.freeze_time("2031-12-20"):
            result = get_date_range_and_check_missing_documents("Last Month", company, gstin)
        self.assertTrue(result["has_missing_2b_documents"])

    def test_upload_is_saved_under_the_gstin_and_month_in_the_file(self):
        gstin, other_gstin = "24AAQCA8719H3ZA", "24AAQCA8719H1ZC"
        isd_gstin, another_company_gstin = "24AAQCA8719H2ZB", "29AAQCA8719H2Z1"
        bill = {"bill_no": "S008400", "classification": "B2B", "company_gstin": gstin}
        tool = frappe.get_doc("Purchase Reconciliation Tool")
        tool.update({"company": "_Test Indian Registered Company", "company_gstin": "All"})

        # refuse
        file_2b = self.attach_2b(gstin, "112031")
        for period, path, company_gstin, error in (
            ("This Fiscal Year", file_2b, "All", "is not the one in the file"),
            ("102031", file_2b, "All", "is not the one in the file"),
            ("112031", self.attach_2b(gstin, None), "All", "is not the one in the file"),
            ("112031", self.attach_2b(None, "112031"), "All", "Could not fetch GSTIN"),
            ("112031", file_2b, other_gstin, f"{gstin}, but Company GSTIN is {other_gstin}"),
            ("112031", self.attach_2b(isd_gstin, "112031"), "All", "not in the Company GSTIN list"),
            ("112031", self.attach_2b(another_company_gstin, "112031"), "All", "not in the Company GSTIN"),
        ):
            with self.subTest(error=error, period=period, company_gstin=company_gstin):
                self.assertRaisesRegex(
                    frappe.ValidationError, error, tool.upload_gstr, "GSTR2b", period, path, company_gstin
                )
        self.assertFalse(frappe.db.exists("GSTR Import Log", {"return_period": "112031"}))

        # refuse gstr-1
        gstr_1 = {"gstin": gstin, "fp": "122031"}
        suppliers = [{"ctin": "29AABCR1718E1ZL", "inv": []}]
        for sections in ({"b2b": suppliers}, {"b2ba": suppliers}, {"cdnr": []}, {"hsn": {}}, {"gt": 0}):
            with self.subTest(sections=sections):
                file_1 = self.attach_json({**gstr_1, **sections})
                self.assertIsNone(tool.get_return_period_from_file("GSTR2a", file_1))
                self.assertRaisesRegex(
                    frappe.ValidationError,
                    "is not the one in the file",
                    tool.upload_gstr,
                    "GSTR2a",
                    "122031",
                    file_1,
                    "All",
                )
        self.assertFalse(frappe.db.exists("GSTR Import Log", {"return_period": "122031"}))

        # a 2A with no bills is still accepted
        self.assertEqual(
            tool.get_return_period_from_file("GSTR2a", self.attach_json({**gstr_1, "b2b": []})), "122031"
        )

        # upload
        file_2a = self.attach_json(
            {**self.get_portal_data("test_gstr_2a.json"), "gstin": gstin, "fp": "122031"}
        )
        for return_type, path, period, company_gstin, saved in (
            ("GSTR2b", file_2b, "112031", "All", {"return_period_2b": "112031", "is_downloaded_from_2b": 1}),
            ("GSTR2b", file_2b, "112031", gstin, {"return_period_2b": "112031", "is_downloaded_from_2b": 1}),
            ("GSTR2a", file_2a, "122031", "All", {"is_downloaded_from_2a": 1}),
        ):
            with self.subTest(return_type=return_type, company_gstin=company_gstin):
                frappe.db.delete("GST Inward Supply", bill)
                self.assertEqual(tool.get_return_period_from_file(return_type, path), period)
                tool.upload_gstr(return_type, period, path, company_gstin)

                self.assertTrue(frappe.db.exists("GST Inward Supply", {**bill, **saved}))
                self.assertTrue(
                    frappe.db.exists(
                        "GSTR Import Log",
                        {"gstin": gstin, "return_type": return_type, "return_period": period},
                    )
                )

    def get_portal_data(self, file_name):
        return frappe.get_file_json(get_data_file_path(file_name))

    def attach_2b(self, gstin, period):
        data = self.get_portal_data("test_gstr_2b_v4_0.json")["data"]
        return self.attach_json({"data": {**data, "gstin": gstin, "rtnprd": period}})

    def attach_json(self, content):
        file = frappe.get_doc(
            {
                "doctype": "File",
                "file_name": "returns.json",
                "is_private": 1,
                "content": json.dumps(content),
            }
        ).insert()
        self.addCleanup(file.delete)
        return file.file_url

    def test_itc_claim_period_deferred_on_rejected_ims(self):
        """
        Test ITC Claim Period is set to 'Deferred' when matched inward supply
        has ims_action='Rejected'.
        """
        pinv = create_purchase_invoice(
            bill_no="ITC-REC-004",
            bill_date="2023-10-15",
            posting_date="2023-10-15",
        )

        gst_is = create_gst_inward_supply(
            bill_no="ITC-REC-004",
            bill_date="2023-10-15",
            return_period_2b="102023",
        )
        frappe.db.set_value("GST Inward Supply", gst_is.name, "ims_action", "Rejected")

        prt = frappe.get_doc("Purchase Reconciliation Tool")
        prt.update(
            {
                "company_gstin": "24AAQCA8719H1ZC",
                "period": "Custom",
                "from_date": "2023-10-01",
                "to_date": "2023-10-31",
                "gst_return": "GSTR 2B",
            }
        )
        prt.reconcile_and_generate_data()

        itc_claim_period = frappe.db.get_value("Purchase Invoice", pinv.name, "itc_claim_period")
        self.assertEqual(itc_claim_period, ITC_CLAIM_PERIOD_DEFERRED)

    def test_itc_claim_period_posting_period_when_2b_earlier(self):
        """
        When 2B return_period < posting_period, ITC Claim Period
        should use the posting period (the later one).
        """
        pinv = create_purchase_invoice(
            bill_no="ITC-REC-005",
            bill_date="2024-01-10",
            posting_date="2024-01-10",
        )

        create_gst_inward_supply(
            bill_no="ITC-REC-005",
            bill_date="2024-01-10",
            return_period_2b="102023",  # Earlier than posting (012024)
        )

        prt = frappe.get_doc("Purchase Reconciliation Tool")
        prt.update(
            {
                "company_gstin": "24AAQCA8719H1ZC",
                "period": "Custom",
                "from_date": "2023-10-01",
                "to_date": "2024-01-31",
                "gst_return": "GSTR 2B",
            }
        )
        prt.reconcile_and_generate_data()

        itc_claim_period = frappe.db.get_value("Purchase Invoice", pinv.name, "itc_claim_period")
        # posting period (012024) > 2B period (102023), so posting
        self.assertEqual(itc_claim_period, format_period(pinv.posting_date))

    def test_itc_claim_period_deferred_on_pending_ims(self):
        """
        ITC Claim Period is set to 'Deferred' when matched inward supply
        has ims_action='Pending'.
        """
        pinv = create_purchase_invoice(
            bill_no="ITC-REC-006",
            bill_date="2023-10-15",
            posting_date="2023-10-15",
        )

        gst_is = create_gst_inward_supply(
            bill_no="ITC-REC-006",
            bill_date="2023-10-15",
            return_period_2b="102023",
        )
        frappe.db.set_value("GST Inward Supply", gst_is.name, "ims_action", "Pending")

        prt = frappe.get_doc("Purchase Reconciliation Tool")
        prt.update(
            {
                "company_gstin": "24AAQCA8719H1ZC",
                "period": "Custom",
                "from_date": "2023-10-01",
                "to_date": "2023-10-31",
                "gst_return": "GSTR 2B",
            }
        )
        prt.reconcile_and_generate_data()

        itc_claim_period = frappe.db.get_value("Purchase Invoice", pinv.name, "itc_claim_period")
        self.assertEqual(itc_claim_period, ITC_CLAIM_PERIOD_DEFERRED)

    def test_itc_claim_period_no_change_when_filed(self):
        """
        Reconciliation should NOT update ITC Claim Period if the
        current period is already filed.
        """
        pinv = create_purchase_invoice(
            bill_no="ITC-REC-007",
            bill_date="2023-08-15",
            posting_date="2023-08-15",
        )

        current_period = frappe.db.get_value("Purchase Invoice", pinv.name, "itc_claim_period")
        self.assertEqual(current_period, "082023")

        create_gst_inward_supply(
            bill_no="ITC-REC-007",
            bill_date="2023-08-15",
            return_period_2b="092023",  # Different period
        )

        prt = frappe.get_doc("Purchase Reconciliation Tool")
        prt.update(
            {
                "company_gstin": "24AAQCA8719H1ZC",
                "period": "Custom",
                "from_date": "2023-08-01",
                "to_date": "2023-09-30",
                "gst_return": "GSTR 2B",
            }
        )

        with gstr_3b_filed_on_portal("24AAQCA8719H1ZC", "082023"):
            prt.reconcile_and_generate_data()

        # Period should remain unchanged (filed)
        itc_claim_period = frappe.db.get_value("Purchase Invoice", pinv.name, "itc_claim_period")
        self.assertEqual(itc_claim_period, "082023")

    def test_get_invoice_details_with_none_inward_supply_name(self):
        """
        get_invoice_details with inward_supply_name=None must not raise FrappeTypeError.
        """
        pinv = create_purchase_invoice(
            bill_no="GID-001",
            bill_date="2024-01-01",
            posting_date="2024-01-01",
        )

        prt = frappe.get_doc("Purchase Reconciliation Tool")
        prt.update(
            {
                "company_gstin": "24AAQCA8719H1ZC",
                "period": "Custom",
                "from_date": "2024-01-01",
                "to_date": "2024-01-31",
                "gst_return": "GSTR 2B",
            }
        )
        prt.reconcile_and_generate_data()

        result = prt.get_invoice_details(
            purchase_name=pinv.name,
            inward_supply_name=None,
        )

        self.assertEqual(result.purchase_invoice_name, pinv.name)
        self.assertEqual(result.match_status, "Only in Books")
        self.assertIsNone(result.inward_supply_name)

    def test_get_invoice_details_with_none_purchase_name(self):
        """
        get_invoice_details with purchase_name=None must not raise FrappeTypeError.
        """
        gst_is = create_gst_inward_supply(
            bill_no="GID-002",
            bill_date="2024-01-01",
            return_period_2b="012024",
        )

        prt = frappe.get_doc("Purchase Reconciliation Tool")
        prt.update(
            {
                "company_gstin": "24AAQCA8719H1ZC",
                "period": "Custom",
                "from_date": "2024-01-01",
                "to_date": "2024-01-31",
                "gst_return": "GSTR 2B",
            }
        )
        prt.reconcile_and_generate_data()

        result = prt.get_invoice_details(
            purchase_name=None,
            inward_supply_name=gst_is.name,
        )

        self.assertEqual(result.inward_supply_name, gst_is.name)
        self.assertEqual(result.match_status, "Only in 2A/2B")
        self.assertIsNone(result.purchase_invoice_name)
        self.assertEqual(result._inward_supply.doc_type, "Invoice")

    def test_link_documents_with_none_inward_supply_name(self):
        """
        link_documents with inward_supply_name=None must not raise FrappeTypeError.
        """
        pinv = create_purchase_invoice(
            bill_no="GID-003",
            bill_date="2024-01-01",
            posting_date="2024-01-01",
        )

        prt = frappe.get_doc("Purchase Reconciliation Tool")
        prt.update(
            {
                "company_gstin": "24AAQCA8719H1ZC",
                "period": "Custom",
                "from_date": "2024-01-01",
                "to_date": "2024-01-31",
                "gst_return": "GSTR 2B",
            }
        )
        prt.reconcile_and_generate_data()
        result = prt.link_documents(
            purchase_invoice_name=pinv.name,
            inward_supply_name=None,
            link_doctype="Purchase Invoice",
        )
        self.assertIsInstance(result, list)

    def test_link_documents_with_none_purchase_invoice_name(self):
        """
        link_documents with purchase_invoice_name=None must not raise FrappeTypeError.
        """
        gst_is = create_gst_inward_supply(
            bill_no="GID-004",
            bill_date="2024-01-01",
            return_period_2b="012024",
        )

        prt = frappe.get_doc("Purchase Reconciliation Tool")
        prt.update(
            {
                "company_gstin": "24AAQCA8719H1ZC",
                "period": "Custom",
                "from_date": "2024-01-01",
                "to_date": "2024-01-31",
                "gst_return": "GSTR 2B",
            }
        )
        prt.reconcile_and_generate_data()
        result = prt.link_documents(
            purchase_invoice_name=None,
            inward_supply_name=gst_is.name,
            link_doctype="Purchase Invoice",
        )
        self.assertIsInstance(result, list)

    def test_link_documents_with_none_link_doctype(self):
        """
        link_documents with link_doctype=None must be a no-op.
        """
        pinv = create_purchase_invoice(
            bill_no="GID-005",
            bill_date="2024-01-01",
            posting_date="2024-01-01",
        )
        gst_is = create_gst_inward_supply(
            bill_no="GID-005",
            bill_date="2024-01-01",
            return_period_2b="012024",
        )

        prt = frappe.get_doc("Purchase Reconciliation Tool")
        prt.update(
            {
                "company_gstin": "24AAQCA8719H1ZC",
                "period": "Custom",
                "from_date": "2024-01-01",
                "to_date": "2024-01-31",
                "gst_return": "GSTR 2B",
            }
        )
        prt.reconcile_and_generate_data()
        result = prt.link_documents(
            purchase_invoice_name=pinv.name,
            inward_supply_name=gst_is.name,
            link_doctype=None,
        )
        self.assertIsInstance(result, list)

    def test_unlink_documents_skips_rows_with_nothing_to_unlink(self):
        """
        A batch with unlinked rows must still unlink the linked ones and return both sides.
        """
        pinv = create_purchase_invoice(
            bill_no="GID-006",
            bill_date="2024-01-01",
            posting_date="2024-01-01",
        )
        gst_is = create_gst_inward_supply(
            bill_no="GID-006",
            bill_date="2024-01-01",
            return_period_2b="012024",
        )

        prt = frappe.get_doc("Purchase Reconciliation Tool")
        prt.update(
            {
                "company_gstin": "24AAQCA8719H1ZC",
                "period": "Custom",
                "from_date": "2024-01-01",
                "to_date": "2024-01-31",
                "gst_return": "GSTR 2B",
            }
        )
        prt.reconcile_and_generate_data()
        self.assertEqual(frappe.db.get_value("GST Inward Supply", gst_is.name, "link_name"), pinv.name)

        result = prt.unlink_documents(
            [
                {
                    "purchase_invoice_name": pinv.name,
                    "inward_supply_name": gst_is.name,
                    "purchase_doctype": "Purchase Invoice",
                },
                # nothing to unlink, must be skipped
                {
                    "purchase_invoice_name": "",
                    "inward_supply_name": gst_is.name,
                    "purchase_doctype": "Purchase Invoice",
                },
            ]
        )

        self.assertFalse(frappe.db.get_value("GST Inward Supply", gst_is.name, "link_name"))
        self.assertEqual(
            frappe.db.get_value("Purchase Invoice", pinv.name, "reconciliation_status"),
            "Unreconciled",
        )

        # both sides come back so the list can be refreshed
        names = {row.purchase_invoice_name for row in result} | {row.inward_supply_name for row in result}
        self.assertIn(pinv.name, names)
        self.assertIn(gst_is.name, names)

    def test_copy_details_for_purchase_invoice(self):
        prt = self.get_reconciliation_tool()
        pinv, gst_is = self.get_fixture_pair("BILL-2324-50")
        matched_pinv, matched_gst_is = self.get_fixture_pair("BILL-23-00001")
        self.addCleanup(
            frappe.db.set_value,
            "Purchase Invoice",
            pinv,
            {"bill_no": "BILL-2324-50", "bill_date": "2023-12-11"},
        )

        result = prt.copy_details(
            [
                self.format_data_for_copy(pinv, gst_is),
                self.format_data_for_copy(matched_pinv, matched_gst_is),
            ],
            fields=["bill_no", "bill_date"],
        )
        self.assertEqual(
            frappe.db.get_value("Purchase Invoice", pinv, ["bill_no", "bill_date"], as_dict=True),
            {"bill_no": "BILL-23-24-50", "bill_date": getdate("2023-12-18")},
        )
        self.assertEqual(
            get_copy_version("Purchase Invoice", pinv),
            {"bill_no": "BILL-23-24-50", "bill_date": formatdate("2023-12-18")},
        )
        self.assertIsNone(get_copy_version("Purchase Invoice", matched_pinv))
        self.assertEqual(frappe.db.get_value("Purchase Invoice", matched_pinv, "bill_no"), "BILL-23-00001")
        self.assertEqual([row.purchase_invoice_name for row in result], [pinv])

    def test_copy_details_for_a_single_field(self):
        prt = self.get_reconciliation_tool()
        pinv, gst_is = self.get_fixture_pair("BILL-2324-50")
        self.addCleanup(frappe.db.set_value, "Purchase Invoice", pinv, "bill_date", "2023-12-11")

        row = self.format_data_for_copy(pinv, gst_is)
        prt.copy_details(json.dumps([row]), fields=json.dumps(["bill_date"]))

        self.assertEqual(
            frappe.db.get_value("Purchase Invoice", pinv, ["bill_no", "bill_date"], as_dict=True),
            {"bill_no": "BILL-2324-50", "bill_date": getdate("2023-12-18")},
        )
        with self.assertRaises(frappe.ValidationError):
            prt.copy_details([row], fields=["supplier_gstin"])
        self.assertEqual(frappe.db.get_value("Purchase Invoice", pinv, "bill_no"), "BILL-2324-50")

    def test_copy_details_for_bill_of_entry(self):
        prt = self.get_reconciliation_tool()
        boe, gst_is = self.get_fixture_pair("BILL-23-00012")
        matched_boe, matched_gst_is = self.get_fixture_pair("BILL-23-00011")
        self.addCleanup(
            frappe.db.set_value,
            "Bill of Entry",
            boe,
            {"bill_of_entry_no": "BILL-23-00012", "bill_of_entry_date": "2023-12-11"},
        )

        result = prt.copy_details(
            [self.format_data_for_copy(boe, gst_is), self.format_data_for_copy(matched_boe, matched_gst_is)],
            fields=["bill_no", "bill_date"],
        )

        self.assertEqual(
            frappe.db.get_value(
                "Bill of Entry",
                boe,
                ["bill_of_entry_no", "bill_of_entry_date"],
                as_dict=True,
            ),
            {"bill_of_entry_no": "BILL-23-00012-A", "bill_of_entry_date": getdate("2023-12-15")},
        )

        self.assertEqual(
            get_copy_version("Bill of Entry", boe),
            {"bill_of_entry_no": "BILL-23-00012-A", "bill_of_entry_date": formatdate("2023-12-15")},
        )
        self.assertEqual(
            frappe.db.get_value("Bill of Entry", matched_boe, "bill_of_entry_no"), "BILL-23-00011"
        )
        self.assertIsNone(get_copy_version("Bill of Entry", matched_boe))
        self.assertEqual([row.purchase_invoice_name for row in result], [boe])

    def test_copy_details_bulk(self):
        prt = self.get_reconciliation_tool()
        pinv, pinv_gst_is = self.get_fixture_pair("BILL-2324-50")
        boe, boe_gst_is = self.get_fixture_pair("BILL-23-00012")
        blocked_pinv, blocked_gst_is = self.get_fixture_pair("BILL-23-00040")
        frappe.db.set_value("GST Inward Supply", blocked_gst_is, "bill_no", "BILL-23-00001")
        self.addCleanup(frappe.db.set_value, "GST Inward Supply", blocked_gst_is, "bill_no", "BILL-23-00045")
        self.addCleanup(
            frappe.db.set_value,
            "Purchase Invoice",
            pinv,
            {"bill_no": "BILL-2324-50", "bill_date": "2023-12-11"},
        )
        self.addCleanup(
            frappe.db.set_value,
            "Bill of Entry",
            boe,
            {"bill_of_entry_no": "BILL-23-00012", "bill_of_entry_date": "2023-12-11"},
        )

        with change_settings("Accounts Settings", {"check_supplier_invoice_uniqueness": 1}):
            result = prt.copy_details(
                [
                    self.format_data_for_copy(blocked_pinv, blocked_gst_is),
                    self.format_data_for_copy(pinv, pinv_gst_is),
                    self.format_data_for_copy(boe, boe_gst_is),
                ],
                fields=["bill_no", "bill_date"],
            )

        self.assertEqual(
            frappe.db.get_value("Purchase Invoice", pinv, ["bill_no", "bill_date"], as_dict=True),
            {"bill_no": "BILL-23-24-50", "bill_date": getdate("2023-12-18")},
        )
        self.assertEqual(
            get_copy_version("Purchase Invoice", pinv),
            {"bill_no": "BILL-23-24-50", "bill_date": formatdate("2023-12-18")},
        )

        self.assertEqual(
            frappe.db.get_value(
                "Bill of Entry",
                boe,
                ["bill_of_entry_no", "bill_of_entry_date"],
                as_dict=True,
            ),
            {"bill_of_entry_no": "BILL-23-00012-A", "bill_of_entry_date": getdate("2023-12-15")},
        )
        self.assertEqual(
            get_copy_version("Bill of Entry", boe),
            {"bill_of_entry_no": "BILL-23-00012-A", "bill_of_entry_date": formatdate("2023-12-15")},
        )
        self.assertEqual(frappe.db.get_value("Purchase Invoice", blocked_pinv, "bill_no"), "BILL-23-00040")
        messages = frappe.as_json(frappe.get_message_log())
        self.assertIn(blocked_pinv, messages)
        self.assertIn("Supplier Invoice No exists in Purchase Invoice", messages)

        self.assertEqual({row.purchase_invoice_name for row in result}, {pinv, boe})

    def test_copy_details_uses_the_stored_link_doctype(self):
        """
        The grid row carries a purchase_doctype, but the server never reads it. The
        link_doctype stored on the GST Inward Supply decides whether the values land on
        a Purchase Invoice or a Bill of Entry, so a missing or stale value on the row
        cannot misroute the write.
        """
        prt = self.get_reconciliation_tool()
        boe, gst_is = self.get_fixture_pair("BILL-23-00011")

        frappe.db.set_value("GST Inward Supply", gst_is, "bill_no", "BILL-23-00011-A")
        self.addCleanup(frappe.db.set_value, "GST Inward Supply", gst_is, "bill_no", "BILL-23-00011")
        self.addCleanup(frappe.db.set_value, "Bill of Entry", boe, "bill_of_entry_no", "BILL-23-00011")

        row = self.format_data_for_copy(boe, gst_is)
        row.pop("purchase_doctype")

        result = prt.copy_details([row], fields=["bill_no"])

        self.assertEqual(frappe.db.get_value("Bill of Entry", boe, "bill_of_entry_no"), "BILL-23-00011-A")
        self.assertEqual([row.purchase_invoice_name for row in result], [boe])

    def test_copy_details_permission_checks(self):
        """
        Two gates, both checked before anything is written.

        Company: a user restricted to another company cannot copy onto a purchase
        booked elsewhere, and can once that company is permitted.

        Field: bill_no on Purchase Invoice sits at permlevel 1, so a user without
        Accounts Manager cannot write it. One such row blocks the whole batch, so the
        Bill of Entry row the user could write stays untouched too.
        """
        prt = self.get_reconciliation_tool()
        boe, boe_gst_is = self.get_fixture_pair("BILL-23-00011")
        pinv, pinv_gst_is = self.get_fixture_pair("BILL-23-00040")

        frappe.db.set_value("GST Inward Supply", boe_gst_is, "bill_no", "BILL-23-00011-A")
        self.addCleanup(frappe.db.set_value, "GST Inward Supply", boe_gst_is, "bill_no", "BILL-23-00011")
        self.addCleanup(frappe.db.set_value, "Bill of Entry", boe, "bill_of_entry_no", "BILL-23-00011")
        self.addCleanup(frappe.db.set_value, "Purchase Invoice", pinv, "bill_no", "BILL-23-00040")

        test_user = frappe.get_doc("User", {"email": "test@example.com"})
        test_user.add_roles("Accounts User")
        self.addCleanup(test_user.remove_roles, "Accounts User")
        self.addCleanup(frappe.clear_cache, user=test_user.name)
        frappe.clear_cache(user=test_user.name)

        rows = [self.format_data_for_copy(pinv, pinv_gst_is)]
        user_permission = frappe.get_doc(
            {
                "doctype": "User Permission",
                "user": test_user.name,
                "allow": "Company",
                "for_value": "_Test Indian Unregistered Company",
            }
        ).insert(ignore_permissions=True)
        frappe.clear_cache(user=test_user.name)

        with self.set_user(test_user.name):
            self.assertRaises(frappe.PermissionError, prt.copy_details, rows, ["bill_no"])

        self.assertEqual(frappe.db.get_value("Purchase Invoice", pinv, "bill_no"), "BILL-23-00040")
        user_permission.db_set("for_value", "_Test Indian Registered Company")
        frappe.clear_cache(user=test_user.name)

        with self.set_user(test_user.name):
            prt.copy_details(rows, ["bill_no"])

        self.assertEqual(frappe.db.get_value("Purchase Invoice", pinv, "bill_no"), "BILL-23-00045")
        self.assertEqual(get_copy_version("Purchase Invoice", pinv), {"bill_no": "BILL-23-00045"})

        user_permission.delete(ignore_permissions=True)
        frappe.db.set_value("Purchase Invoice", pinv, "bill_no", "BILL-23-00040")
        test_user.remove_roles("Accounts Manager")
        self.addCleanup(test_user.add_roles, "Accounts Manager")
        frappe.clear_cache(user=test_user.name)
        frappe.make_property_setter(
            {
                "doctype": "Purchase Invoice",
                "fieldname": "bill_no",
                "property": "permlevel",
                "value": 1,
                "property_type": "Int",
            },
            validate_fields_for_doctype=False,
        )
        self.addCleanup(frappe.clear_cache, doctype="Purchase Invoice")
        self.addCleanup(frappe.db.delete, "Property Setter", {"doc_type": "Purchase Invoice"})
        frappe.clear_cache(doctype="Purchase Invoice")

        rows = [self.format_data_for_copy(boe, boe_gst_is), self.format_data_for_copy(pinv, pinv_gst_is)]

        with self.set_user(test_user.name):
            self.assertRaises(frappe.PermissionError, prt.copy_details, rows, ["bill_no"])
        self.assertEqual(frappe.db.get_value("Bill of Entry", boe, "bill_of_entry_no"), "BILL-23-00011")
        self.assertEqual(frappe.db.get_value("Purchase Invoice", pinv, "bill_no"), "BILL-23-00040")
        self.assertIsNone(get_copy_version("Bill of Entry", boe))

    def get_fixture_pair(self, bill_no):
        for names, row in self.reconciled_data.items():
            if row.get("bill_no") == bill_no:
                return names

        self.fail(f"No test fixture with bill no {bill_no}")

    def format_data_for_copy(self, purchase_name, inward_supply_name):
        return {
            "purchase_invoice_name": purchase_name,
            "inward_supply_name": inward_supply_name,
            "purchase_doctype": frappe.db.get_value("GST Inward Supply", inward_supply_name, "link_doctype"),
        }

    def get_reconciliation_tool(self):
        prt = frappe.get_doc("Purchase Reconciliation Tool")
        prt.update(
            {
                "company_gstin": "24AAQCA8719H1ZC",
                "period": "Custom",
                "from_date": "2023-12-01",
                "to_date": "2024-02-29",
                "gst_return": "GSTR 2B",
            }
        )
        # rebuilds ReconciledData for these filters, as the tool does on Generate
        prt.reconcile_and_generate_data()

        return prt

    def test_cdnr_debit_note_matches_regular_purchase_invoice(self):
        """
        A supplier's debit note is booked as a regular purchase invoice (not a
        return), so CDNR must not be limited to purchase returns.
        """
        pinv = create_purchase_invoice(
            bill_no="DN-23-00001",
            bill_date="2023-07-15",
            posting_date="2023-07-15",
        )

        gst_is = create_gst_inward_supply(
            bill_no="DN-23-00001",
            bill_date="2023-07-15",
            classification="CDNR",
            doc_type="Debit Note",
            return_period_2b="072023",
        )

        prt = frappe.get_doc("Purchase Reconciliation Tool")
        prt.update(
            {
                "company_gstin": "24AAQCA8719H1ZC",
                "period": "Custom",
                "from_date": "2023-07-01",
                "to_date": "2023-07-31",
                "gst_return": "GSTR 2B",
            }
        )
        prt.reconcile_and_generate_data()

        self.assertEqual(frappe.db.get_value("GST Inward Supply", gst_is.name, "link_name"), pinv.name)

        # a debit note adds to the ITC, so it stays positive on both sides
        detail = prt.get_invoice_details(pinv.name, gst_is.name)
        self.assertEqual(detail._purchase_invoice.taxable_value, 10000)
        self.assertEqual(detail._inward_supply.taxable_value, 10000)

    def test_cdnr_credit_note_is_signed_on_both_sides(self):
        """
        A supplier's credit note reduces the ITC. It is booked as a return invoice,
        so both sides must report it negative and difference out to zero.
        """
        pinv = create_purchase_invoice(
            bill_no="CN-23-00001",
            bill_date="2023-09-15",
            posting_date="2023-09-15",
            is_return=1,
            qty=-5,
        )

        gst_is = create_gst_inward_supply(
            bill_no="CN-23-00001",
            bill_date="2023-09-15",
            classification="CDNR",
            doc_type="Credit Note",
            return_period_2b="092023",
            # 2A/2B reports note values as positive
            items=[{"taxable_value": 5000, "rate": 18, "sgst": 450, "cgst": 450}],
            document_value=5900,
        )

        prt = frappe.get_doc("Purchase Reconciliation Tool")
        prt.update(
            {
                "company_gstin": "24AAQCA8719H1ZC",
                "period": "Custom",
                "from_date": "2023-09-01",
                "to_date": "2023-09-30",
                "gst_return": "GSTR 2B",
            }
        )
        rows = [row for row in prt.reconcile_and_generate_data() if row.purchase_invoice_name == pinv.name]

        self.assertEqual(frappe.db.get_value("GST Inward Supply", gst_is.name, "link_name"), pinv.name)

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].classification, "CDNR")
        self.assertEqual(rows[0].taxable_value_difference, 0)
        self.assertEqual(rows[0].tax_difference, 0)

        detail = prt.get_invoice_details(pinv.name, gst_is.name)
        purchase, inward_supply = detail._purchase_invoice, detail._inward_supply

        self.assertEqual(purchase.taxable_value, -5000)
        self.assertEqual(purchase.cgst, -450)
        self.assertEqual(purchase.sgst, -450)

        self.assertEqual(inward_supply.taxable_value, -5000)
        self.assertEqual(inward_supply.cgst, -450)
        self.assertEqual(inward_supply.sgst, -450)

    def test_credit_note_nets_off_the_invoice_in_books(self):
        """
        An invoice and its credit note, neither reported in 2A/2B, must net to the
        amount actually claimable rather than adding up to the gross.
        """
        dates = {"bill_date": "2023-10-15", "posting_date": "2023-10-15"}

        # own amounts, so no other invoice can claim these by a residual match
        invoice = create_purchase_invoice(bill_no="NET-23-00001", qty=7, rate=1100, **dates)
        credit_note = create_purchase_invoice(bill_no="NET-23-00002", is_return=1, qty=-2, rate=1100, **dates)

        prt = frappe.get_doc("Purchase Reconciliation Tool")
        prt.update(
            {
                "company_gstin": "24AAQCA8719H1ZC",
                "period": "Custom",
                "from_date": "2023-10-01",
                "to_date": "2023-10-31",
                "gst_return": "GSTR 2B",
            }
        )
        rows = {
            row.purchase_invoice_name: row
            for row in prt.reconcile_and_generate_data()
            if row.purchase_invoice_name in (invoice.name, credit_note.name)
        }

        self.assertEqual(len(rows), 2)
        for row in rows.values():
            self.assertEqual(row.match_status, "Only in Books")

        # nothing in 2A/2B, so each difference is the negated book value
        self.assertEqual(rows[invoice.name].taxable_value_difference, -7700)
        self.assertEqual(rows[credit_note.name].taxable_value_difference, 2200)

        # what the summary rolls up: the net claimable, not the gross of both documents
        self.assertEqual(sum(row.taxable_value_difference for row in rows.values()), -5500)
        self.assertEqual(sum(row.tax_difference for row in rows.values()), -990)

    def test_purchase_posted_after_period_is_not_matched(self):
        """
        A purchase booked after the period ends must stay out of that period's run.
        It matches once the period covers its posting date.
        """
        # own amounts, so no other invoice can claim these by a residual match
        pinv = create_purchase_invoice(
            bill_no="LATE-ENTRY-001",
            bill_date="2024-01-15",
            posting_date="2024-02-05",
            qty=3,
        )
        gst_is = create_gst_inward_supply(
            bill_no="LATE-ENTRY-001",
            bill_date="2024-01-15",
            return_period_2b="012024",
            items=[{"taxable_value": 3000, "rate": 18, "sgst": 270, "cgst": 270}],
            document_value=3540,
        )

        prt = frappe.get_doc("Purchase Reconciliation Tool")
        prt.update(
            {
                "company_gstin": "24AAQCA8719H1ZC",
                "period": "Custom",
                "from_date": "2024-01-01",
                "to_date": "2024-01-31",
                "gst_return": "GSTR 2B",
            }
        )
        prt.reconcile_and_generate_data()

        self.assertFalse(frappe.db.get_value("GST Inward Supply", gst_is.name, "link_name"))
        self.assertEqual(
            frappe.db.get_value("Purchase Invoice", pinv.name, "reconciliation_status"),
            "Unreconciled",
        )

        # stretch the period past the posting date, now it is in scope
        prt.to_date = "2024-02-29"
        prt.reconcile_and_generate_data()

        self.assertEqual(frappe.db.get_value("GST Inward Supply", gst_is.name, "link_name"), pinv.name)

    def test_linked_purchase_invoice_on_another_company_gstin_is_shown(self):
        pinv = create_purchase_invoice(
            bill_no="GSTIN-DIFF-001",
            bill_date="2024-02-14",
            posting_date="2024-02-14",
        )
        gst_is = create_gst_inward_supply(
            bill_no="GSTIN-DIFF-001",
            bill_date="2024-02-14",
            return_period_2b="022024",
        )

        prt = frappe.get_doc("Purchase Reconciliation Tool")
        prt.update(
            {
                "company": "_Test Indian Registered Company",
                "company_gstin": "24AAQCA8719H1ZC",
                "period": "Custom",
                "from_date": "2024-02-01",
                "to_date": "2024-02-29",
                "gst_return": "GSTR 2B",
            }
        )
        prt.link_documents(
            purchase_invoice_name=pinv.name,
            inward_supply_name=gst_is.name,
            link_doctype="Purchase Invoice",
        )
        frappe.db.set_value("Purchase Invoice", pinv.name, "company_gstin", "27AAQCA8719H1Z6")

        rows = prt.reconcile_and_generate_data()
        row = next(row for row in rows if row.inward_supply_name == gst_is.name)

        self.assertEqual(row.purchase_invoice_name, pinv.name)
        self.assertEqual(row.match_status, "Manual Match")
        self.assertEqual(row.differences, "COMPANY_GSTIN")

        details = prt.get_invoice_details(pinv.name, gst_is.name)
        self.assertEqual(details.purchase_invoice_name, pinv.name)
        self.assertEqual(details.inward_supply_name, gst_is.name)
        self.assertEqual(details._purchase_invoice.company_gstin, "27AAQCA8719H1Z6")

        exported_fields = {column["fieldname"] for column in BuildExcel(prt, {}).invoice_header}
        self.assertNotIn("purchase_company_gstin", exported_fields)
        self.assertNotIn("inward_supply_company_gstin", exported_fields)

    def test_matched_invoice_missing_from_2b_is_shown(self):
        # book, report in 2A and match
        september, october = (
            create_purchase_invoice(bill_no=bill_no, bill_date=date, posting_date=date)
            for bill_no, date in (("NOT-2B-09", "2023-09-11"), ("NOT-2B-10", "2023-10-11"))
        )
        self.import_2a("092023", september)
        self.import_2a("102023", october)

        both = "Both GSTR 2A & 2B"
        september_to_october = ("2023-09-01", "2023-10-31")
        matched = {"NOT-2B-09": "Exact Match", "NOT-2B-10": "Exact Match"}
        self.assertEqual(self.get_match_statuses(both, *september_to_october), matched)

        # not in 2B
        self.assertEqual(
            self.get_match_statuses("GSTR 2B", *september_to_october),
            {"NOT-2B-09": "Matched but Not in 2B", "NOT-2B-10": "Matched but Not in 2B"},
        )
        self.assertEqual(
            self.get_match_statuses("GSTR 2B", "2023-10-01", "2023-10-31"),
            {"NOT-2B-10": "Matched but Not in 2B"},
        )
        self.assertEqual(self.get_match_statuses(both, *september_to_october), matched)

        # both sides stay on the row
        tool = self.get_tool("GSTR 2B", *september_to_october)
        row = next(row for row in tool.reconcile_and_generate_data() if row.bill_no == "NOT-2B-09")
        self.assertEqual(row.purchase_invoice_name, september.name)
        self.assertEqual((row.taxable_value_difference, row.tax_difference, row.differences), (0, 0, ""))
        details = tool.get_invoice_details(row.purchase_invoice_name, row.inward_supply_name)
        self.assertEqual(details._inward_supply.bill_no, "NOT-2B-09")
        self.assertEqual(details.match_status, "Matched but Not in 2B")
        self.assertEqual(
            frappe.db.get_value("GST Inward Supply", row.inward_supply_name, "match_status"), "Exact Match"
        )

        # reported late, in the October 2B
        self.import_2b("102023", september, october)
        self.assertEqual(self.get_match_statuses("GSTR 2B", *september_to_october), matched)
        self.assertEqual(self.get_match_statuses("GSTR 2B", "2023-09-01", "2023-09-30"), {})

        # dropped on a later download
        self.import_2b("102023", september)
        self.assertEqual(
            self.get_match_statuses("GSTR 2B", *september_to_october),
            {"NOT-2B-09": "Exact Match", "NOT-2B-10": "Matched but Not in 2B"},
        )

        # ignored purchase
        tool.apply_action(
            [{"purchase_invoice_name": october.name, "purchase_doctype": "Purchase Invoice"}], "Ignore"
        )
        self.assertEqual(
            self.get_match_statuses("GSTR 2B", *september_to_october), {"NOT-2B-09": "Exact Match"}
        )

    def test_match_missing_from_2b_shows_in_the_month_the_supplier_reported_it(self):
        pinv = create_purchase_invoice(
            bill_no="NOT-2B-LATE", bill_date="2023-04-11", posting_date="2023-04-11"
        )
        self.import_2a("052023", pinv)
        april, may = ("2023-04-01", "2023-04-30"), ("2023-05-01", "2023-05-31")
        self.assertEqual(self.get_match_statuses("Both GSTR 2A & 2B", *may), {"NOT-2B-LATE": "Exact Match"})

        self.assertEqual(self.get_match_statuses("GSTR 2B", *may), {"NOT-2B-LATE": "Matched but Not in 2B"})
        self.assertEqual(self.get_match_statuses("GSTR 2B", *april), {})

    def test_linking_a_2b_invoice_replaces_the_match_missing_from_2b(self):
        pinv = create_purchase_invoice(
            bill_no="NOT-2B-LINK", bill_date="2023-07-11", posting_date="2023-07-11"
        )
        self.import_2a("072023", pinv)
        july = ("2023-07-01", "2023-07-31")
        self.get_match_statuses("Both GSTR 2A & 2B", *july)

        # same invoice under another number
        pinv.bill_no = "NOT-2B-OTHER"
        self.import_2b("072023", pinv)
        self.assertEqual(
            self.get_match_statuses("GSTR 2B", *july),
            {"NOT-2B-LINK": "Matched but Not in 2B", "NOT-2B-OTHER": "Only in 2A/2B"},
        )

        # unlink
        tool = self.get_tool("GSTR 2B", *july)
        in_2a, in_2b = (
            frappe.db.get_value("GST Inward Supply", {"bill_no": bill_no})
            for bill_no in ("NOT-2B-LINK", "NOT-2B-OTHER")
        )
        rows = tool.unlink_documents(
            [
                {
                    "purchase_invoice_name": pinv.name,
                    "inward_supply_name": in_2a,
                    "purchase_doctype": "Purchase Invoice",
                }
            ]
        )
        self.assertEqual([row.match_status for row in rows], ["Only in Books"])

        # each view offers its own documents, the 2B view only those of its months
        august = ("2023-08-01", "2023-08-31")
        for gst_return, period, expected in (
            ("GSTR 2B", july, {in_2b}),
            ("GSTR 2B", august, set()),
            ("Both GSTR 2A & 2B", july, {in_2a, in_2b}),
        ):
            options = self.get_tool(gst_return, *period).get_link_options(
                "GST Inward Supply",
                {
                    "supplier_gstin": pinv.supplier_gstin,
                    "purchase_doctype": "Purchase Invoice",
                    "from_date": july[0],
                    "to_date": july[1],
                },
            )["options"]
            self.assertEqual({option.name for option in options}, expected, (gst_return, period))

        # link the one in 2B
        rows = tool.link_documents(pinv.name, in_2b, "Purchase Invoice")
        self.assertEqual([row.match_status for row in rows], ["Manual Match"])

        self.assertEqual(self.get_match_statuses("GSTR 2B", *july), {"NOT-2B-LINK": "Manual Match"})
        self.assertEqual(
            frappe.get_all("GST Inward Supply", filters={"link_name": pinv.name}, pluck="name"), [in_2b]
        )

    def test_amendment_missing_from_2b_is_not_shown(self):
        pinv = create_purchase_invoice(
            bill_no="NOT-2B-AMD", bill_date="2023-06-11", posting_date="2023-06-11"
        )
        self.import_2a("062023", pinv)
        self.import_2b("062023", pinv)
        june = ("2023-06-01", "2023-06-30")
        self.assertEqual(self.get_match_statuses("GSTR 2B", *june), {"NOT-2B-AMD": "Exact Match"})

        amendment = create_gst_inward_supply(
            bill_no="NOT-2B-AMD",
            bill_date="2023-06-11",
            classification="B2BA",
            original_bill_no="NOT-2B-AMD",
            original_bill_date="2023-06-11",
            return_period_2b="",
            gen_date_2b=None,
        )
        self.assertEqual(amendment.link_name, pinv.name)
        self.assertEqual(self.get_match_statuses("GSTR 2B", *june), {})

    @change_settings("GST Settings", {"enable_overseas_transactions": 1})
    def test_matched_bill_of_entry_and_isd_invoice_missing_from_2b_are_shown(self):
        boe = create_boe(bill_no="NOT-2B-BOE", bill_date="2023-12-11")
        isd = self.create_recipient_invoice("NOT-2B-ISD")

        for doc, classification, doc_type, supplier_gstin, month in (
            (boe, "IMPG", "Bill of Entry", "", ("2023-12-01", "2023-12-31")),
            (isd, "ISD", "ISD Invoice", self.isd_address.gstin, ("2023-08-01", "2023-08-31")),
        ):
            inward_supply = create_gst_inward_supply(
                bill_no=f"NOT-2B-{classification}",
                bill_date=doc.posting_date,
                classification=classification,
                doc_type=doc_type,
                supplier_gstin=supplier_gstin,
                sup_return_period=getdate(month[0]).strftime("%m%Y"),
                return_period_2b="",
                gen_date_2b=None,
            )
            tool = self.get_tool("GSTR 2B", *month)
            tool.link_documents(doc.name, inward_supply.name, doc.doctype)

            row = next(
                row for row in tool.reconcile_and_generate_data() if row.purchase_invoice_name == doc.name
            )
            self.assertEqual(row.match_status, "Matched but Not in 2B", doc.doctype)
            self.assertEqual(row.inward_supply_name, inward_supply.name)

    def import_2a(self, period, *invoices):
        filed_in = datetime.datetime.strptime(period, "%m%Y").strftime("%b-%y")
        save_gstr_2a(
            "24AAQCA8719H1ZC",
            period,
            {
                "gstin": "24AAQCA8719H1ZC",
                "fp": period,
                "b2b": [
                    {
                        "ctin": "24AABCR6898M1ZN",
                        "cfs": "Y",
                        "cfs3b": "Y",
                        "fldtr1": f"25-{filed_in}",
                        "flprdr1": filed_in,
                        "inv": [
                            {
                                "inum": invoice.bill_no,
                                "idt": formatdate(invoice.bill_date, "dd-MM-yyyy"),
                                "val": 11800,
                                "pos": "24",
                                "rchrg": "N",
                                "inv_typ": "R",
                                "itms": [
                                    {
                                        "num": 1,
                                        "itm_det": {"rt": 18, "txval": 10000, "camt": 900, "samt": 900},
                                    }
                                ],
                            }
                            for invoice in invoices
                        ],
                    }
                ],
            },
        )

    def import_2b(self, period, *invoices):
        b2b = [
            {
                "ctin": "24AABCR6898M1ZN",
                "supprd": period,
                "inv": [
                    {
                        "inum": invoice.bill_no,
                        "dt": formatdate(invoice.bill_date, "dd-MM-yyyy"),
                        "typ": "R",
                        "val": 11800,
                        "pos": "24",
                        "rev": "N",
                        "itcavl": "Y",
                        "txval": 10000,
                        "cgst": 900,
                        "sgst": 900,
                    }
                    for invoice in invoices
                ],
            }
        ]
        docdata = {"b2b": b2b} if invoices else {}
        save_gstr_2b(
            "24AAQCA8719H1ZC",
            period,
            frappe._dict(data=frappe._dict(gstin="24AAQCA8719H1ZC", docdata=docdata)),
        )

    def get_tool(self, gst_return, from_date, to_date):
        return frappe.get_doc(
            {
                "doctype": "Purchase Reconciliation Tool",
                "company": "_Test Indian Registered Company",
                "company_gstin": "24AAQCA8719H1ZC",
                "period": "Custom",
                "from_date": from_date,
                "to_date": to_date,
                "gst_return": gst_return,
                "include_ignored": 0,
            }
        )

    def get_match_statuses(self, gst_return, from_date, to_date):
        rows = self.get_tool(gst_return, from_date, to_date).reconcile_and_generate_data()
        return {row.bill_no: row.match_status for row in rows if row.bill_no.startswith("NOT-2B")}

    @change_settings("GST Settings", {"enable_overseas_transactions": 1})
    def test_linked_bill_of_entry_on_another_company_gstin_is_shown(self):
        boe = create_boe(bill_no="BOE-GSTIN-DIFF-001", bill_date="2023-12-11")
        gst_is = create_gst_inward_supply(
            supplier_name="_Test Foreign Supplier",
            supplier_gstin=None,
            bill_no="BOE-GSTIN-DIFF-001",
            bill_date="2023-12-11",
            classification="IMPG",
            doc_type="Bill of Entry",
            supply_type="",
            place_of_supply=None,
            items=[{"taxable_value": 10000, "rate": 18, "igst": 1800}],
            document_value=11800,
            return_period_2b="122023",
            gen_date_2b="2023-12-11",
        )

        prt = frappe.get_doc("Purchase Reconciliation Tool")
        prt.update(
            {
                "company": "_Test Indian Registered Company",
                "company_gstin": "24AAQCA8719H1ZC",
                "period": "Custom",
                "from_date": "2023-12-01",
                "to_date": "2023-12-31",
                "gst_return": "GSTR 2B",
            }
        )
        prt.link_documents(
            purchase_invoice_name=boe.name,
            inward_supply_name=gst_is.name,
            link_doctype="Bill of Entry",
        )
        frappe.db.set_value("Bill of Entry", boe.name, "company_gstin", "27AAQCA8719H1Z6")

        rows = prt.reconcile_and_generate_data()
        row = next(row for row in rows if row.inward_supply_name == gst_is.name)

        self.assertEqual(row.purchase_invoice_name, boe.name)
        self.assertEqual(row.purchase_doctype, "Bill of Entry")
        self.assertEqual(row.match_status, "Manual Match")
        self.assertIn("COMPANY_GSTIN", row.differences.split(", "))

    # ------------------------------------------------------------------ ISD Recipient Invoice
    COMPANY_ADDRESS = "_Test Indian Registered Company-Billing"

    POSTING_DATE = "2023-08-11"

    def create_recipient_invoice(
        self, external_isd_invoice_number, is_credit_note=0, is_ineligible_for_itc=0
    ):
        pi = make_isd_pi(self.isd_address.name, posting_date=self.POSTING_DATE, set_posting_time=1)

        return create_recipient_invoice(
            company_address=self.COMPANY_ADDRESS,
            party_address=self.isd_address.name,
            posting_date=self.POSTING_DATE,
            external_isd_invoice_number=external_isd_invoice_number,
            is_credit_note=is_credit_note,
            is_ineligible_for_itc=is_ineligible_for_itc,
            source_items=make_source_item(pi, is_credit_note=is_credit_note),
        )

    def reconcile(self):
        tool = frappe.get_doc("Purchase Reconciliation Tool")
        tool.update(
            {
                "company": "_Test Indian Registered Company",
                "company_gstin": "24AAQCA8719H1ZC",
                "period": "Custom",
                "from_date": "2023-08-01",
                "to_date": "2023-08-31",
                "gst_return": "GSTR 2B",
            }
        )
        return tool, tool.reconcile_and_generate_data()

    def isd_row(self, rows, doc):
        return next(row for row in rows if row.purchase_invoice_name == doc.name)

    def test_unmatched_isd_invoice_is_reported_as_missing_in_2b(self):
        doc = self.create_recipient_invoice("ISD-REC-001")
        source_row = doc.source_items[0]
        frappe.get_doc(
            {
                "doctype": "GSTIN",
                "gstin": self.isd_address.gstin,
                "legal_name": "_Test ISD Legal Name",
                "status": "Active",
            }
        ).insert()

        tool, rows = self.reconcile()
        row = self.isd_row(rows, doc)

        self.assertEqual(row.purchase_doctype, "ISD Recipient Invoice")
        self.assertEqual(row.classification, "ISD")
        self.assertEqual(row.match_status, "Only in Books")

        # the counterparty is the ISD registration, not a supplier
        self.assertEqual(row.supplier_gstin, self.isd_address.gstin)
        self.assertEqual(row.bill_no, "ISD-REC-001")
        # the ISD query selects no supplier name, so the booked row falls back to the GSTIN record
        self.assertEqual(row.supplier_name, "_Test ISD Legal Name")

        # nothing to reconcile against, so the difference is the credit received
        self.assertEqual(row.tax_difference, -(source_row.distributed_cgst + source_row.distributed_sgst))

        tool.update({"from_date": "2023-09-01", "to_date": "2023-09-30"})
        rows = tool.reconcile_and_generate_data()
        self.assertNotIn(doc.name, {row.purchase_invoice_name for row in rows})

    def test_isd_invoice_matched_against_2b_isd_row(self):
        doc = self.create_recipient_invoice("ISD-REC-002")
        source_row = doc.source_items[0]

        # 2A/2B reports neither a place of supply nor a taxable value for ISD invoices (see
        # GSTR2bISD and ISDInvoice.get_fields), so only the tax heads carry values
        create_gst_inward_supply(
            classification="ISD",
            doc_type="ISD Invoice",
            bill_no="ISD-REC-002",
            bill_date=self.POSTING_DATE,
            supplier_gstin=self.isd_address.gstin,
            supplier_name="_Test ISD Distribution Address",
            place_of_supply="",
            itc_availability="",
            items=[
                {
                    "taxable_value": 0,
                    "cgst": source_row.distributed_cgst,
                    "sgst": source_row.distributed_sgst,
                }
            ],
            document_value=source_row.distributed_cgst + source_row.distributed_sgst,
            return_period_2b="082023",
            gen_date_2b=self.POSTING_DATE,
        )

        _, rows = self.reconcile()
        row = self.isd_row(rows, doc)

        self.assertEqual(row.classification, "ISD")
        self.assertEqual(row.match_status, "Exact Match")
        self.assertEqual(row.tax_difference, 0)

        self.assertEqual(
            frappe.db.get_value("ISD Recipient Invoice", doc.name, "reconciliation_status"),
            "Match Found",
        )

    def test_legacy_isd_credit_booked_as_a_purchase_invoice_still_matches(self):
        """Before the ISD doctypes existed the credit was booked as a Purchase Invoice against the
        distributor. Those are submitted, so they keep that shape forever -- the ISD categories have
        to offer them as candidates alongside ISD Recipient Invoices, or upgraded sites stop
        reconciling every ISD document they already had."""
        pinv = create_purchase_invoice(
            supplier="_Test ISD Distributor Supplier",
            bill_no="ISD-LEGACY-001",
            bill_date=self.POSTING_DATE,
            posting_date=self.POSTING_DATE,
        )

        gst_is = create_gst_inward_supply(
            classification="ISD",
            doc_type="ISD Invoice",
            bill_no="ISD-LEGACY-001",
            bill_date=self.POSTING_DATE,
            supplier_gstin="24AAQCA8719H2ZB",
            supplier_name="_Test ISD Distributor Supplier",
            place_of_supply="",
            itc_availability="",
            return_period_2b="082023",
            gen_date_2b=self.POSTING_DATE,
        )

        self.reconcile()

        self.assertEqual(
            frappe.db.get_value("GST Inward Supply", gst_is.name, ["link_doctype", "link_name"]),
            ("Purchase Invoice", pinv.name),
        )

    def test_legacy_isd_credit_note_matches_the_return_invoice_only(self):
        dates = {"bill_date": self.POSTING_DATE, "posting_date": self.POSTING_DATE}
        return_invoice = create_purchase_invoice(
            supplier="_Test ISD Distributor Supplier",
            bill_no="ISD-LEGACY-CN-001",
            is_return=1,
            qty=-10,
            **dates,
        )
        invoice = create_purchase_invoice(
            supplier="_Test ISD Distributor Supplier", bill_no="ISD-LEGACY-CN-002", **dates
        )

        credit_notes = [
            create_gst_inward_supply(
                classification="ISD",
                doc_type="ISD Credit Note",
                bill_no=bill_no,
                bill_date=self.POSTING_DATE,
                supplier_gstin="24AAQCA8719H2ZB",
                supplier_name="_Test ISD Distributor Supplier",
                place_of_supply="",
                itc_availability="",
                return_period_2b="082023",
                gen_date_2b=self.POSTING_DATE,
            )
            for bill_no in ("ISD-LEGACY-CN-001", "ISD-LEGACY-CN-002")
        ]

        _, rows = self.reconcile()

        self.assertEqual(
            frappe.db.get_value("GST Inward Supply", credit_notes[0].name, "link_name"), return_invoice.name
        )
        matched = self.isd_row(rows, return_invoice)
        self.assertEqual(matched.tax_difference, 0)
        self.assertEqual(matched.taxable_value_difference, 0)

        self.assertFalse(frappe.db.get_value("GST Inward Supply", credit_notes[1].name, "link_name"))
        self.assertEqual(self.isd_row(rows, invoice).match_status, "Only in Books")

    def _create_isd_2b_row(self, bill_no, doc_type, cgst, sgst):
        create_gst_inward_supply(
            classification="ISD",
            doc_type=doc_type,
            bill_no=bill_no,
            bill_date=self.POSTING_DATE,
            supplier_gstin=self.isd_address.gstin,
            supplier_name="_Test ISD Distribution Address",
            place_of_supply="",
            itc_availability="",
            items=[{"taxable_value": 0, "cgst": cgst, "sgst": sgst}],
            document_value=cgst + sgst,
            return_period_2b="082023",
            gen_date_2b=self.POSTING_DATE,
        )

    def test_isd_credit_note_matching(self):
        """distributed_* is stored negative on a credit note while 2B reports the magnitude, so the
        comparison has to be on magnitudes -- otherwise no ISD credit note ever matches. And since
        distributors number invoices and credit notes from one series, the two document types must
        not match each other."""
        credit_note = self.create_recipient_invoice("ISD-CN-001", is_credit_note=1)
        cn_row = credit_note.source_items[0]
        self._create_isd_2b_row(
            "ISD-CN-001", "ISD Credit Note", abs(cn_row.distributed_cgst), abs(cn_row.distributed_sgst)
        )

        # a book invoice whose number a 2B credit note also carries
        invoice = self.create_recipient_invoice("ISD-SHARED-001")
        inv_row = invoice.source_items[0]
        self._create_isd_2b_row(
            "ISD-SHARED-001", "ISD Credit Note", inv_row.distributed_cgst, inv_row.distributed_sgst
        )

        tool, rows = self.reconcile()

        matched = self.isd_row(rows, credit_note)
        self.assertEqual(matched.match_status, "Exact Match")
        self.assertEqual(matched.tax_difference, 0)

        detail = tool.get_invoice_details(credit_note.name, matched.inward_supply_name)
        self.assertEqual(detail._purchase_invoice.cgst, cn_row.distributed_cgst)
        self.assertEqual(detail._inward_supply.cgst, cn_row.distributed_cgst)
        self.assertLess(detail._purchase_invoice.cgst, 0)

        # the invoice stays unmatched rather than absorbing the credit note
        self.assertEqual(self.isd_row(rows, invoice).match_status, "Only in Books")

    def test_one_2b_isd_row_against_an_eligible_and_an_ineligible_book_invoice(self):
        """An external ISD distributes the eligible and the ineligible part of one doc, so the
        books carry two ISD Recipient Invoices under one number"""
        eligible = self.create_recipient_invoice("ISD-ELIG-001")
        ineligible = self.create_recipient_invoice("ISD-ELIG-001", is_ineligible_for_itc=1)

        eligible_row = eligible.source_items[0]
        ineligible_row = ineligible.source_items[0]

        save_gstr_2b(
            "24AAQCA8719H1ZC",
            "082023",
            frappe._dict(
                data=frappe._dict(
                    gstin="24AAQCA8719H1ZC",
                    rtnprd="082023",
                    gendt="11-08-2023",
                    docdata={
                        "isd": [
                            {
                                "ctin": self.isd_address.gstin,
                                "trdnm": "_Test ISD Distribution Address",
                                "supprd": "072023",
                                "supfildt": "11-08-2023",
                                "doclist": [
                                    {
                                        "doctyp": "ISDI",
                                        "docnum": "ISD-ELIG-001",
                                        "docdt": "11-08-2023",
                                        "igst": 0,
                                        "cgst": eligible_row.distributed_cgst,
                                        "sgst": eligible_row.distributed_sgst,
                                        "cess": 0,
                                        "itcelg": "Y",
                                    },
                                    {
                                        "doctyp": "ISDI",
                                        "docnum": "ISD-ELIG-001",
                                        "docdt": "11-08-2023",
                                        "igst": 0,
                                        "cgst": ineligible_row.distributed_cgst,
                                        "sgst": ineligible_row.distributed_sgst,
                                        "cess": 0,
                                        "itcelg": "N",
                                    },
                                ],
                            }
                        ]
                    },
                )
            ),
        )

        # the two parts share supplier, number, date and type, so they key onto one inward supply
        self.assertEqual(
            frappe.db.count("GST Inward Supply", {"bill_no": "ISD-ELIG-001", "classification": "ISD"}),
            2,
        )

        _, rows = self.reconcile()

        self.assertEqual(self.isd_row(rows, eligible).match_status, "Exact Match")
        self.assertEqual(self.isd_row(rows, ineligible).match_status, "Exact Match")

    def test_linked_isd_recipient_invoice_on_another_company_gstin_is_shown(self):
        doc = self.create_recipient_invoice("ISD-GSTIN-DIFF-001")
        gst_is = create_gst_inward_supply(
            classification="ISD",
            doc_type="ISD Invoice",
            bill_no="ISD-GSTIN-DIFF-001",
            bill_date=self.POSTING_DATE,
            supplier_gstin=self.isd_address.gstin,
            supplier_name="_Test ISD Distribution Address",
            place_of_supply="",
            itc_availability="",
            items=[{"taxable_value": 0, "cgst": 100, "sgst": 100}],
            document_value=200,
            return_period_2b="082023",
            gen_date_2b=self.POSTING_DATE,
        )

        tool, _rows = self.reconcile()
        tool.link_documents(
            purchase_invoice_name=doc.name,
            inward_supply_name=gst_is.name,
            link_doctype="ISD Recipient Invoice",
        )
        frappe.db.set_value("ISD Recipient Invoice", doc.name, "company_gstin", "27AAQCA8719H1Z6")

        rows = tool.reconcile_and_generate_data()
        row = next(row for row in rows if row.inward_supply_name == gst_is.name)

        self.assertEqual(row.purchase_invoice_name, doc.name)
        self.assertEqual(row.purchase_doctype, "ISD Recipient Invoice")
        self.assertEqual(row.match_status, "Manual Match")
        self.assertIn("COMPANY_GSTIN", row.differences.split(", "))

    def test_isd_invoice_manual_link_and_unlink(self):
        """Manually linking an ISD Recipient Invoice writes the status back onto the document, and
        unlinking reverts it -- the ISD branches of link_documents / unlink_documents."""
        doc = self.create_recipient_invoice("ISD-REC-003")

        # a different bill number, so it stays unmatched and has to be linked by hand
        gst_is = create_gst_inward_supply(
            classification="ISD",
            doc_type="ISD Invoice",
            bill_no="ISD-2B-ONLY",
            bill_date=self.POSTING_DATE,
            supplier_gstin=self.isd_address.gstin,
            supplier_name="_Test ISD Distribution Address",
            place_of_supply="",
            itc_availability="",
            items=[{"taxable_value": 0, "cgst": 100, "sgst": 100}],
            document_value=200,
            return_period_2b="082023",
            gen_date_2b=self.POSTING_DATE,
        )

        tool, _rows = self.reconcile()
        self.assertEqual(
            frappe.db.get_value("ISD Recipient Invoice", doc.name, "reconciliation_status"),
            "Unreconciled",
        )

        tool.link_documents(
            purchase_invoice_name=doc.name,
            inward_supply_name=gst_is.name,
            link_doctype="ISD Recipient Invoice",
        )

        linked = frappe.db.get_value(
            "GST Inward Supply", gst_is.name, ["link_doctype", "link_name", "match_status"], as_dict=True
        )
        self.assertEqual(linked.link_doctype, "ISD Recipient Invoice")
        self.assertEqual(linked.link_name, doc.name)
        self.assertEqual(linked.match_status, "Manual Match")
        self.assertEqual(
            frappe.db.get_value("ISD Recipient Invoice", doc.name, "reconciliation_status"),
            "Match Found",
        )

        tool.unlink_documents(
            [
                {
                    "inward_supply_name": gst_is.name,
                    "purchase_doctype": "ISD Recipient Invoice",
                    "purchase_invoice_name": doc.name,
                }
            ]
        )

        unlinked = frappe.db.get_value(
            "GST Inward Supply", gst_is.name, ["link_name", "match_status"], as_dict=True
        )
        self.assertEqual(unlinked.link_name, "")
        self.assertEqual(unlinked.match_status, "")
        self.assertEqual(
            frappe.db.get_value("ISD Recipient Invoice", doc.name, "reconciliation_status"),
            "Unreconciled",
        )


def get_copy_version(doctype, name, tool="Purchase Reconciliation Tool"):
    version = frappe.db.get_value(
        "Version", {"ref_doctype": doctype, "docname": name}, "data", order_by="creation desc"
    )
    data = json.loads(version or "{}")
    if (data.get("updater_reference") or {}).get("doctype") != tool:
        return None

    return {row[0]: row[2] for row in data["changed"]}


def create_purchase_invoice(**kwargs):
    args = PURCHASE_INVOICE_DEFAULT_ARGS.copy()
    args.update(kwargs)

    return _create_purchase_invoice(**args).submit()


def create_gst_inward_supply(**kwargs):
    args = INWARD_SUPPLY_DEFAULT_ARGS.copy()
    args.update(kwargs)

    gst_inward_supply = frappe.new_doc("GST Inward Supply")
    gst_inward_supply.update(args)

    for field in ["taxable_value", "igst", "cgst", "sgst", "cess"]:
        gst_inward_supply.set(
            field,
            sum([row.get(field) for row in gst_inward_supply.get("items") if row.get(field)]),
        )

    return gst_inward_supply.insert()


def create_boe(**kwargs):
    kwargs.update(BILL_OF_ENTRY_DEFAULT_ARGS)

    pi = create_purchase_invoice(**kwargs)
    pi.submit()
    boe = make_bill_of_entry(pi.name)
    boe.update(
        {
            "bill_of_entry_no": pi.bill_no,
            "bill_of_entry_date": pi.bill_date,
            "posting_date": pi.posting_date,
        }
    )

    return boe.save(ignore_permissions=True).submit()
