# Copyright (c) 2026, Resilient Tech and Contributors
# See license.txt

import os
from io import BytesIO
from unittest.mock import patch

import frappe
import openpyxl
from erpnext.controllers.sales_and_purchase_return import make_return_doc
from frappe.tests import IntegrationTestCase

from india_compliance.gst_india.doctype.gst_return_export.template_exporter import (
    column_labels,
    header_extent,
)
from india_compliance.gst_india.doctype.gst_return_log.gst_return_log import GSTReturnLog, get_file_doc
from india_compliance.gst_india.doctype.gstr_9.gstr_9_export import (
    AMOUNT_COLUMNS,
    TABLES_DEFAULT_KEY,
    GSTR9Exporter,
    UploadJSON,
    download_details_excel,
    download_offline_tool_excel,
    get_upload_json,
    set_table_preference,
)
from india_compliance.gst_india.doctype.gstr_9.test_gstr_9 import LOG_NAME, remove_log_files
from india_compliance.gst_india.utils import get_data_file_path
from india_compliance.gst_india.utils.gstr_9.test_gstr_9_books import (
    COMPANY,
    COMPANY_GSTIN,
    YEAR,
    make_fiscal_years,
)
from india_compliance.gst_india.utils.tests import (
    create_itc_reversal_journal_entry,
    create_purchase_invoice,
    create_sales_invoice,
)
from india_compliance.gst_returns.fields.gstr1 import ItemField
from india_compliance.gst_returns.fields.gstr9 import GSTR9_ROWS, HSN_ROWS, ITC_CLAIM_PERIOD


class TestGSTR9Export(IntegrationTestCase):
    @classmethod
    def setUpClass(cls):
        # added before the base class's rollback cleanup so it runs after it: the rollback restores deleted files
        cls.addClassCleanup(remove_log_files)
        super().setUpClass()
        make_fiscal_years()

    def setUp(self):
        for doctype in ("Sales Invoice", "Purchase Invoice", "Journal Entry"):
            frappe.db.delete(doctype, filters={"company": COMPANY})
        frappe.db.delete("File", {"attached_to_doctype": "GST Return Log", "attached_to_name": LOG_NAME})
        frappe.db.delete("GST Return Log", LOG_NAME)

    def test_downloads_workflow(self):
        """The GSTR-9 Report no longer opens in the GSTN offline tool as if a user had typed the books in, the
        upload JSON differs from what the tool writes from it, or the Details View no longer adds up to it."""
        # a year not generated yet has nothing to download
        for download in (download_offline_tool_excel, download_details_excel, get_upload_json):
            with self.assertRaises(frappe.ValidationError):
                download(COMPANY_GSTIN, YEAR)

        # a party name that reads as a formula; the download keeps it text
        customer = frappe.get_doc("Customer", "_Test Unregistered Customer")
        customer.customer_name = "=1+1"
        customer.save()

        b2b_invoice = self.make_sales_invoice(
            customer_address="_Test Registered Customer-Billing-3", is_out_state=1, qty=2
        )
        credit_note = make_return_doc("Sales Invoice", b2b_invoice.name)
        credit_note.items[0].qty = -1
        credit_note.update({"posting_date": "2024-06-20", "set_posting_time": 1})
        credit_note.save().submit()
        self.make_sales_invoice(
            customer="_Test Unregistered Customer", item_code="_Test Service Item", rate=200, is_in_state=1
        )

        # ITC on inputs 6B, another reversal 7H, a purchase from a composition supplier 16A
        self.make_purchase_invoice(rate=1000, is_in_state=1)
        self.make_purchase_invoice(supplier="_Test Registered Composition Supplier", rate=250)
        create_itc_reversal_journal_entry(
            tax_amount=7,
            ineligibility_reason="Others",
            company_gstin=COMPANY_GSTIN,
            posting_date="2024-11-30",
        )

        gstr9 = frappe.get_doc({"doctype": "GSTR-9", "company": COMPANY, "company_gstin": COMPANY_GSTIN})
        gstr9.generate(COMPANY_GSTIN, YEAR, ITC_CLAIM_PERIOD)

        download_offline_tool_excel(COMPANY_GSTIN, YEAR)
        self.assertEqual(frappe.response["filename"], f"GSTR-9-{COMPANY_GSTIN}-{YEAR}.xlsx")
        workbook = openpyxl.load_workbook(BytesIO(frappe.response["filecontent"]))
        # totals follow the amounts a user edits: the template calculates manually, as the tool's macros do
        self.assertEqual(workbook.calculation.calcMode, "auto")

        # every sheet of the tool, opening on Home, where the tool reads the GSTIN and the year
        self.assertEqual(len(workbook.sheetnames), 17)
        self.assertEqual(workbook.active.title, "Home")
        self.assertEqual((workbook["Home"]["B7"].value, workbook["Home"]["D7"].value), (COMPANY_GSTIN, YEAR))

        # amounts where a user of the tool types them; a credit note positive, as the tool subtracts it
        table4 = workbook["4 Outward"]
        self.assertEqual([table4[cell].value for cell in ("F7", "G7", "H7", "I7")], [200, 18, 18, 0])
        self.assertEqual([table4[cell].value for cell in ("F8", "I8")], [200, 36])
        self.assertEqual([table4[cell].value for cell in ("F16", "I16")], [100, 18])

        # totals keep the tool's formulas; taxes a row cannot carry, and rows the portal fills, stay empty
        self.assertEqual(table4["F15"].value, "=SUM(F7:F14)")
        self.assertEqual((table4["F9"].value, table4["G9"].value, table4["I9"].value), (0, None, 0))
        self.assertIsNone(workbook["5 Outward"]["E7"].value)

        # a row the tool asks to describe gets a description it accepts
        self.assertEqual(workbook["7 ITC Rev"]["C16"].value, "Other reversals")

        # HSN: every row marked Add; a service leaves UQC and quantity blank
        # totals the tool's macros fill are formulas of the form's sums: 5N, 7J and the turnover
        self.assertEqual(
            workbook["5 Outward"]["D21"].value,
            "='4 Outward'!F21+'5 Outward'!D20-'4 Outward'!F13-'4 Outward'!F14",
        )
        # 5N has the taxes too, as Table 4's sales are in it
        self.assertEqual(
            workbook["5 Outward"]["G21"].value,
            "='4 Outward'!I21+'5 Outward'!G20-'4 Outward'!I13-'4 Outward'!I14",
        )
        self.assertEqual(workbook["7 ITC Rev"]["D18"].value, "='6 ITC availed'!E30-'7 ITC Rev'!D17")
        # 7I counts 7E, as the portal does
        self.assertEqual(
            [workbook["7 ITC Rev"][cell].value for cell in ("D17", "G17")], ["=SUM(D7:D16)", "=SUM(G7:G16)"]
        )
        # 6A, 8B and 8H add up the Type rows of Table 6, so 6J and 8I to 8K show no difference
        table6, table8 = workbook["6 ITC availed"], workbook["8 Other ITC"]
        self.assertTrue(table6["E7"].value.startswith("='6 ITC availed'!E8+'6 ITC availed'!E10+"))
        self.assertEqual(table8["D8"].value, "='6 ITC availed'!E10+'6 ITC availed'!E11+'6 ITC availed'!E12")
        self.assertEqual(table8["F14"].value, "='6 ITC availed'!G19+'6 ITC availed'!G20")
        # 8D needs 8A, which only the portal has
        self.assertIsNone(table8["D10"].value)

        turnover = workbook["10 to 13 PY trans in current FY"]
        self.assertEqual(
            turnover["D10"].value,
            "='5 Outward'!D21+'10 to 13 PY trans in current FY'!D6-'10 to 13 PY trans in current FY'!D7",
        )
        # 14: tax payable on 10 less 11, one tax a row (A to D); interest and the tax paid are not in books
        self.assertEqual(
            [workbook["14 Differential tax"].cell(row, 4).value for row in range(6, 11)],
            [
                f"='10 to 13 PY trans in current FY'!{column}6-'10 to 13 PY trans in current FY'!{column}7"
                for column in ("G", "E", "F", "H")
            ]
            + [0],
        )

        hsn = workbook["17 HSN Outward"]
        items = {
            hsn.cell(row, 2).value: [hsn.cell(row, column).value for column in range(3, 14)]
            for row in range(6, hsn.max_row + 1)
        }
        service = items["999900"]
        self.assertEqual((service[1], service[2], service[3], service[-1]), (None, None, 200, "Add"))
        goods = next(item for code, item in items.items() if code != "999900")
        self.assertEqual((goods[1], goods[2], goods[3], goods[-1]), ("NOS-NUMBERS", 1, 100, "Add"))

        download_details_excel(COMPANY_GSTIN, YEAR)
        self.assertEqual(frappe.response["filename"], f"GSTR-9-Details-{COMPANY_GSTIN}-{YEAR}.xlsx")
        workbook = openpyxl.load_workbook(BytesIO(frappe.response["filecontent"]))
        self.assertEqual(workbook.sheetnames, ["summary", "documents", "hsn"])
        summary, documents, hsn = (get_records(workbook[sheet]) for sheet in workbook.sheetnames)

        # every row of the form; each row filled from books adds up its documents, Tables 17 and 18 their HSN rows
        self.assertEqual([row["Table"] for row in summary], [row.table for row in GSTR9_ROWS])
        self.assertEqual({row["Table"] for row in documents}, {"4A", "4B", "4I", "6B", "7H", "16A"})
        for row in summary:
            if not row["Source"]:
                continue

            lines = (
                [item for item in hsn if item["Table"] == row["Table"]]
                if row["Table"] in HSN_ROWS
                else [
                    document
                    for document in documents
                    if (document["Table"], document["Description"]) == (row["Table"], row["Description"])
                ]
            )
            with self.subTest(row["Table"]):
                self.assertEqual(len(lines), row["No. of Records"])
                for label in AMOUNT_COLUMNS.values():
                    if row[label] is not None:
                        self.assertAlmostEqual(sum(line[label] for line in lines), row[label])

        party_names = [
            cell for row in workbook["documents"].iter_rows() for cell in row if cell.value == "=1+1"
        ]
        self.assertEqual([cell.data_type for cell in party_names], ["s"])

        credit = next(document for document in documents if document["Table"] == "4I")
        self.assertEqual((credit["Voucher No"], credit["Integrated Tax"]), (credit_note.name, -18))

        # Table 17: the goods net of their credit note, and the service
        self.assertEqual(
            sorted((item["Quantity"], item["Taxable Value"]) for item in hsn if item["Table"] == "17"),
            [(0, 200), (1, 100)],
        )

        # a Regenerate ending between reading the summary and the books is refused, not mixed into one file
        get_json_for = GSTReturnLog.get_json_for

        def regenerate_after_summary(log, file_field, *args, **kwargs):
            data = get_json_for(log, file_field, *args, **kwargs)
            if file_field == "books_summary":
                gstr9.generate(COMPANY_GSTIN, YEAR, ITC_CLAIM_PERIOD, regenerate=True)
            return data

        for download in (download_offline_tool_excel, download_details_excel, get_upload_json):
            with (
                patch.object(GSTReturnLog, "get_json_for", regenerate_after_summary),
                self.assertRaisesRegex(frappe.ValidationError, "regenerated while downloading"),
            ):
                download(COMPANY_GSTIN, YEAR)

        # the upload JSON: what the tool writes from the GSTR-9 Report (Export_JSON)
        response = get_upload_json(COMPANY_GSTIN, YEAR)
        self.assertEqual(response["filename"], f"GSTR-9-{COMPANY_GSTIN}-{YEAR}.json")
        payload = response["data"]
        self.assertEqual((payload["gstin"], payload["fp"]), (COMPANY_GSTIN, "032025"))
        self.assertEqual(
            list(payload),
            [
                "gstin",
                "fp",
                "table4",
                "table5",
                "table6",
                "table7",
                "table8",
                "table10",
                "table16",
                "table17",
                "table18",
            ],
        )

        # amounts a row cannot carry are left out; a credit note positive; no totals
        table4 = payload["table4"]
        self.assertEqual(table4["b2b"], {"txval": 200, "iamt": 36, "camt": 0, "samt": 0, "csamt": 0})
        self.assertEqual(table4["exp"], {"txval": 0, "iamt": 0, "csamt": 0})
        self.assertEqual(table4["cr_nt"], {"txval": 100, "iamt": 18, "camt": 0, "samt": 0, "csamt": 0})
        self.assertNotIn("amd_pos", table4)
        self.assertEqual(payload["table5"]["zero_rtd"], {"txval": 0})

        # Table 6 rows by type and described reversals are lists; the rules 42 and 43 reversal goes in rule42
        self.assertEqual(
            payload["table6"]["supp_non_rchrg"][0],
            {"itc_typ": "ip", "iamt": 0, "camt": 90, "samt": 90, "csamt": 0},
        )
        self.assertEqual([entry["itc_typ"] for entry in payload["table6"]["iog"]], ["ip", "cg"])
        self.assertEqual(
            payload["table7"]["other"],
            [{"desc": "Other reversals", "iamt": 0, "camt": 7, "samt": 7, "csamt": 0}],
        )
        self.assertIn("rule42", payload["table7"])
        self.assertNotIn("rule43", payload["table7"])
        self.assertEqual(payload["table16"], {"comp_supp": {"txval": 250}})

        # HSN: no description; a service has no unit or quantity, goods carry the unit's code
        items = {item["hsn_sc"]: item for item in payload["table17"]["items"]}
        self.assertEqual(
            items.pop("999900"),
            {"hsn_sc": "999900", "txval": 200, "rt": 18, "iamt": 0, "camt": 18, "samt": 18, "csamt": 0},
        )
        self.assertEqual(
            list(items.values()),
            [
                {
                    "hsn_sc": "61149090",
                    "uqc": "NOS",
                    "qty": 1,
                    "txval": 100,
                    "rt": 18,
                    "iamt": 18,
                    "camt": 0,
                    "samt": 0,
                    "csamt": 0,
                }
            ],
        )

        # chosen tables, as the page posts them: only those are in the JSON
        response = get_upload_json(COMPANY_GSTIN, YEAR, tables='["table5"]')
        self.assertEqual(response["filename"], f"GSTR-9-{COMPANY_GSTIN}-{YEAR}-table5.json")
        self.assertEqual(list(response["data"]), ["gstin", "fp", "table5"])

        response = get_upload_json(COMPANY_GSTIN, YEAR, tables='["table5", "table17"]')
        self.assertEqual(response["filename"], f"GSTR-9-{COMPANY_GSTIN}-{YEAR}-multi-table.json")
        self.assertEqual(list(response["data"]), ["gstin", "fp", "table5", "table17"])

        # no table, or one the form does not have, is refused
        for tables in ([], ["table9"]):
            with self.assertRaisesRegex(frappe.ValidationError, "Choose one or more GSTR-9 tables"):
                get_upload_json(COMPANY_GSTIN, YEAR, tables=tables)

        # the page opens with the tables last chosen
        set_table_preference('["table5", "table17"]')
        self.assertEqual(
            frappe.parse_json(frappe.defaults.get_user_default(TABLES_DEFAULT_KEY)), ["table5", "table17"]
        )
        frappe.defaults.clear_user_default(TABLES_DEFAULT_KEY)

        # the tool refuses a negative amount in Tables 7 and 16
        self.make_purchase_invoice(
            supplier="_Test Registered Composition Supplier", rate=300, qty=-1, is_return=1
        )
        gstr9.generate(COMPANY_GSTIN, YEAR, ITC_CLAIM_PERIOD, regenerate=True)
        with self.assertRaisesRegex(frappe.ValidationError, "16A"):
            get_upload_json(COMPANY_GSTIN, YEAR)

        # a year whose books file is gone, as after a restore without files, is not downloaded with empty HSN rows
        os.remove(get_file_doc("GST Return Log", LOG_NAME, "books").get_full_path())
        for download in (download_offline_tool_excel, download_details_excel, get_upload_json):
            with self.assertRaises(frappe.ValidationError):
                download(COMPANY_GSTIN, YEAR)

    def test_offline_tool_template_coverage(self):
        """A sheet, row code, Type or HSN column the maps miss is left empty in every download."""
        exporter = GSTR9Exporter
        workbook = openpyxl.load_workbook(get_data_file_path(exporter.template))
        self.assertEqual(
            set(workbook.sheetnames), {*exporter.TABLE_SHEETS, *exporter.HSN_SHEETS, *exporter.OTHER_SHEETS}
        )

        row_keys = {row.key for row in GSTR9_ROWS}
        filled_keys = set()
        for sheet, codes in exporter.TABLE_SHEETS.items():
            with self.subTest(sheet):
                ws = workbook[sheet]
                columns, rows = exporter.read_table(ws, codes)
                tool_codes = {
                    str(ws.cell(row, 2).value).strip()
                    for row in range(rows[0][0], ws.max_row + 1)
                    if ws.cell(row, 2).value is not None
                }
                self.assertEqual(tool_codes - set(codes), set())
                self.assertEqual({key for _row, key in rows} - row_keys, set())
                self.assertLessEqual(
                    {ItemField.CGST, ItemField.SGST, ItemField.IGST, ItemField.CESS}, set(columns)
                )
                filled_keys.update(key for _row, key in rows)

        # Table 6's split rows are found by their Type
        self.assertLessEqual({key for key in row_keys if "-" in key}, filled_keys)

        # the JSON has a key for every row a user of the tool may type in, and none for a total
        typed_rows = set()
        for sheet, codes in exporter.TABLE_SHEETS.items():
            ws = workbook[sheet]
            columns, rows = exporter.read_table(ws, codes)
            typed_rows.update(
                key.partition("-")[0]
                for row, key in rows
                if any(not ws.cell(row, column).protection.locked for column in columns.values())
            )
        self.assertEqual(typed_rows, set(UploadJSON.JSON_KEYS))
        self.assertEqual(set(UploadJSON.JSON_TABLES), {*exporter.TABLE_SHEETS, *exporter.HSN_SHEETS})

        for sheet in exporter.HSN_SHEETS:
            with self.subTest(sheet):
                ws = workbook[sheet]
                labels = column_labels(ws, header_extent(ws)[0]).values()
                self.assertEqual([label for label in labels if label and label not in exporter.FIELDS], [])

    def make_purchase_invoice(self, **data):
        return create_purchase_invoice(
            posting_date="2024-06-15", set_posting_time=1, itc_claim_period="062024", **data
        )

    def make_sales_invoice(self, **data):
        return create_sales_invoice(
            **{
                "customer": "_Test Registered Customer",
                "posting_date": "2024-06-10",
                "set_posting_time": 1,
                **data,
            }
        )


def get_records(ws):
    """A sheet's rows as dicts keyed by its header row."""
    rows = ws.iter_rows(values_only=True)
    headers = next(rows)
    return [dict(zip(headers, row, strict=True)) for row in rows]
