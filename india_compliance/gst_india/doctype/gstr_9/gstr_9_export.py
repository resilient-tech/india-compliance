# Copyright (c) 2026, Resilient Tech and contributors
# For license information, please see license.txt

"""GSTR-9 downloads: the GSTN offline tool's own workbook filled from books, and the documents behind it."""

from typing import ClassVar

import frappe
from frappe import _
from frappe.desk.utils import provide_binary_file
from frappe.utils import flt
from openpyxl.utils import get_column_letter

from india_compliance.gst_india.constants import SERVICE_HSN_PREFIX
from india_compliance.gst_india.doctype.gst_return_export.template_exporter import (
    NOT_FILLED,
    GovReturnExporter,
    merged_value,
    normalize_label,
)
from india_compliance.gst_india.doctype.gst_return_log.gst_return_log import (
    DOCTYPE as RETURN_LOG,
)
from india_compliance.gst_india.doctype.gstr_9.gstr_9 import DOCTYPE, get_log_name
from india_compliance.gst_india.utils import validate_gstin_permission
from india_compliance.gst_india.utils.exporter import AMOUNT_FORMAT, ExcelExporter, ExcelWidth
from india_compliance.gst_india.utils.gstr_9.summary import DOCUMENT_FIELDS
from india_compliance.gst_returns.fields.gstr1 import DocField, ItemField
from india_compliance.gst_returns.fields.gstr9 import (
    DIFFERENCE_ROWS,
    GSTR9_ROWS,
    HSN_AMOUNT_FIELDS,
    HSN_INWARD_ROW,
    HSN_OUTWARD_ROW,
    HSN_ROWS,
    SOURCES,
    TOTALS,
)

# the tool's macros read the GSTIN and the year here (start_row_home, fixed_col_home)
HOME_SHEET = "Home"
HOME_ROW = 7
HOME_GSTIN_COLUMN = 2
HOME_YEAR_COLUMN = 4

# a table sheet's row code; Table 6 splits B to E by its Type column
CODE_COLUMN = 2
TYPE_LABEL = "type"
ITC_TYPES = {"inputs": "-IN", "capital goods": "-CG", "input services": "-IS"}

# stored negative in books; the tool's own formulas subtract them (4M, 5L, 5N + 10 - 11), so it takes them positive
NEGATIVE_ROWS = frozenset(("4I", "4L", "5H", "5K", "11"))

# the tool turns into JSON only the HSN rows marked Add
HSN_ADD = "Add"

# rows the user describes in the tool; it refuses its own "Other reversals(specify)" once the row has amounts,
# and takes 1 to 30 characters (Validate_T7)
DESCRIPTION_COLUMN = 3
DESCRIPTIONS = {"7H": "Other reversals"}

# totals the tool's macros work out, so our copy, which has no macros, gets them as formulas of the form's sums
FORMULA_TOTALS = {key: TOTALS[key] for key in ("5N", "6A", "7J", "8B", "8H")}
TURNOVER_SHEET = "10 to 13 PY trans in current FY"
TURNOVER_LABEL = "total turnover"
TURNOVER_PARTS = (("5N", "10"), ("11",))

# Table 14 has a row for each tax; its payable is the tax of 10 less 11
DIFFERENTIAL_SHEET = "14 Differential tax"
DIFFERENTIAL_ROWS = {"A": ItemField.IGST, "B": ItemField.CGST, "C": ItemField.SGST, "D": ItemField.CESS}
DIFFERENTIAL_PAYABLE_COLUMN = 4
DIFFERENTIAL_PARTS = (("10",), ("11",))

# in the order of the GSTR-9 form, as on the page
AMOUNT_COLUMNS = {
    ItemField.TAXABLE_VALUE: "Taxable Value",
    ItemField.CGST: "Central Tax",
    ItemField.SGST: "State/UT Tax",
    ItemField.IGST: "Integrated Tax",
    ItemField.CESS: "Cess",
}


def get_generated_year(gstin, year):
    """The generated year's summary rows by key, and its books."""
    log_name = get_log_name(gstin, year)
    log = frappe.get_doc(RETURN_LOG, log_name) if frappe.db.exists(RETURN_LOG, log_name) else None
    summary = log.get_json_for("books_summary") if log else None

    rows = {row["key"]: row for row in (summary or {}).get("rows", [])}
    # without its books file the HSN sheets would read as nothing to declare
    books = log.get_json_for("books") if rows else None
    if not books:
        frappe.throw(_("Generate GSTR-9 for {0} before downloading it").format(year))

    # a Regenerate ending between the two reads leaves the summary of one run with the books of the next
    if books.get("creation") != summary.get("creation"):
        frappe.throw(_("GSTR-9 for {0} was regenerated while downloading. Download it again.").format(year))

    return rows, books


def goods_only(field):
    """Services (HSN 99) leave the column blank, as the tool checks (Validate_T17)."""

    def computed(source, exporter):
        if not str(source.get(DocField.HSN_CODE) or "").startswith(SERVICE_HSN_PREFIX):
            return source.get(field)

    return computed


class GSTR9Exporter(GovReturnExporter):
    """Our copy of the GSTN GSTR-9 offline tool v2.2 (28.09.2026), filled where a user of the tool may type."""

    return_type = "GSTR9"
    template = "gstr9_offline_tool_v2.2.xlsx"

    # sheet: the tool's row code -> our row; totals are listed too, the tool locks their cells
    TABLE_SHEETS: ClassVar[dict] = {
        "4 Outward": {
            "A": "4A",
            "B": "4B",
            "C": "4C",
            "D": "4D",
            "E": "4E",
            "F": "4F",
            "G": "4G",
            "G1": "4G1",
            "H": "4H",
            "I": "4I",
            "J": "4J",
            "K": "4K",
            "L": "4L",
            "M": "4M",
            "N": "4N",
        },
        "5 Outward": {
            "A": "5A",
            "B": "5B",
            "C": "5C",
            "C1": "5C1",
            "D": "5D",
            "E": "5E",
            "F": "5F",
            "G": "5G",
            "H": "5H",
            "I": "5I",
            "J": "5J",
            "K": "5K",
            "L": "5L",
            "M": "5M",
            "N": "5N",
        },
        "6 ITC availed": {
            "A": "6A",
            "A1": "6A1",
            "A2": "6A2",
            "B": "6B",
            "C": "6C",
            "D": "6D",
            "E": "6E",
            "F": "6F",
            "G": "6G",
            "H": "6H",
            "I": "6I",
            "J": "6J",
            "K": "6K",
            "L": "6L",
            "M": "6M",
            "N": "6N",
            "O": "6O",
        },
        "7 ITC Rev": {
            "A": "7A",
            "A1": "7A1",
            "A2": "7A2",
            "B": "7B",
            "C": "7C+7D",
            "D": NOT_FILLED,  # rules 42 and 43 share one Reversal Type in India Compliance; both are in C
            "E": "7E",
            "F": "7F",
            "G": "7G",
            "H1": "7H",
            "I": "7I",
            "J": "7J",
        },
        "8 Other ITC": {
            "A": "8A",
            "B": "8B",
            "C": "8C",
            "D": "8D",
            "E": "8E",
            "F": "8F",
            "G": "8G",
            "H": "8H",
            "H1": "8H1",
            "I": "8I",
            "J": "8J",
            "K": "8K",
        },
        "10 to 13 PY trans in current FY": {"10": "10", "11": "11", "12": "12", "13": "13"},
        "16 Comp DS & Goods sent on appr": {"A": "16A", "B": "16B", "C": "16C"},
    }

    # last part of a table sheet's header -> our amount
    AMOUNT_LABELS: ClassVar[dict] = {
        "taxable value": ItemField.TAXABLE_VALUE,
        "central tax": ItemField.CGST,
        "state tax / ut tax": ItemField.SGST,
        "integrated tax": ItemField.IGST,
        "cess": ItemField.CESS,
    }

    HSN_SHEETS: ClassVar[dict] = {"17 HSN Outward": HSN_OUTWARD_ROW, "18 HSN Inward": HSN_INWARD_ROW}

    # HSN sheets' columns, keyed as their headers read
    FIELDS: ClassVar[dict] = {
        "hsn code*": DocField.HSN_CODE,
        "description": DocField.DESCRIPTION,
        "uqc *": goods_only(DocField.UOM),
        "total quantity*": goods_only(DocField.QUANTITY),
        "total taxable value *": DocField.TAXABLE_VALUE,
        "is supply applicable for concessional rate of tax*": NOT_FILLED,  # books carry no concessional rate
        "rate of tax *": DocField.TAX_RATE,
        "integrated tax": DocField.IGST,
        "central tax": DocField.CGST,
        "state/ut tax": DocField.SGST,
        "cess": DocField.CESS,
        "action*": lambda source, exporter: HSN_ADD,
    }

    OTHER_SHEETS: ClassVar[dict] = {
        "Read Me FY 17-18 to FY 23-24": NOT_FILLED,  # the tool's instructions
        "Read Me FY 24-25": NOT_FILLED,
        "Read Me FY 25-26": NOT_FILLED,
        HOME_SHEET: NOT_FILLED,  # GSTIN and year only, in fill_readme
        "9 Tax Paid": NOT_FILLED,  # tax paid comes from the filed GSTR-3B, not books
        DIFFERENTIAL_SHEET: NOT_FILLED,  # payable is a formula, in _fill_formula_totals; tax paid is not in books
        "15 Demand & Refunds": NOT_FILLED,  # demands and refunds are not in books
        "Master": NOT_FILLED,  # the tool's dropdown lists
    }

    def __init__(self, gstin, year):
        self.year = year
        # one period, the year: the file is named after it
        super().__init__(gstin, [year])

    def load_data(self):
        self.rows, self.books = get_generated_year(self.gstin, self.year)

    def fill(self):
        # the tool calculates in its macros; our copy has none, so Excel works out the totals as amounts change
        self.excel.wb.calculation.calcMode = "auto"
        # our row -> (sheet, sheet row, its amount columns)
        self.cells = {}
        for sheet, codes in self.TABLE_SHEETS.items():
            self._fill_table(self.excel.wb[sheet], codes)

        self._fill_formula_totals()

        for sheet, key in self.HSN_SHEETS.items():
            items = self.books.get(key) or []
            self.render(sheet, lambda labels, sheet=sheet, items=items: self.rows_for(sheet, labels, items))

        return True

    def _fill_table(self, ws, codes):
        columns, rows = self.read_table(ws, codes)
        self.cells.update({key: (ws, row, columns) for row, key in rows})

        # only where the tool lets a user type: it locks totals and the taxes a row cannot carry
        for row, key in rows:
            values = {column: self._amount(key, field) for field, column in columns.items()}
            for column, value in values.items():
                cell = ws.cell(row, column)
                if value is not None and not cell.protection.locked:
                    cell.value = value

            if key in DESCRIPTIONS and any(value is not None for value in values.values()):
                ws.cell(row, DESCRIPTION_COLUMN).value = DESCRIPTIONS[key]

    def _fill_formula_totals(self):
        # the tool's 7I takes 7E off again, against its own label (Sum of A to H); the portal's 7I counts it
        ws, row, columns = self.cells["7I"]
        for column in columns.values():
            cell = ws.cell(row, column)
            cell.value = cell.value.removesuffix(f"-{cell.column_letter}{self.cells['7E'][1]}")

        for key, parts in FORMULA_TOTALS.items():
            ws, row, columns = self.cells[key]
            fields = [field for field in columns if self._amount(key, field) is not None]
            self._set_formula(ws, row, {field: columns[field] for field in fields}, parts)

        # a check books have one side of stays blank, as on the page: 8D needs the portal's 8A
        for key in DIFFERENCE_ROWS:
            ws, row, columns = self.cells[key]
            for field, column in columns.items():
                if self._amount(key, field) is None:
                    ws.cell(row, column).value = None

        # the turnover row has no code: it is found by its description
        ws = self.excel.wb[TURNOVER_SHEET]
        row = next(
            row
            for row in range(1, ws.max_row + 1)
            if normalize_label(ws.cell(row, DESCRIPTION_COLUMN).value).startswith(TURNOVER_LABEL)
        )
        self._set_formula(ws, row, self.cells["10"][2], TURNOVER_PARTS)

        ws = self.excel.wb[DIFFERENTIAL_SHEET]
        for row in range(1, ws.max_row + 1):
            if field := DIFFERENTIAL_ROWS.get(self._code(ws, row)):
                self._set_formula(ws, row, {field: DIFFERENTIAL_PAYABLE_COLUMN}, DIFFERENTIAL_PARTS)

    def _set_formula(self, ws, row, columns, parts):
        added, subtracted = parts
        for field, column in columns.items():
            terms = [f"+{ref}" for key in added for ref in self._cell_refs(key, field)]
            terms += [f"-{ref}" for key in subtracted for ref in self._cell_refs(key, field)]
            if terms:
                ws.cell(row, column).value = "=" + "".join(terms).removeprefix("+")

    def _cell_refs(self, key, field):
        # the tool has no 6B to 6E row, only one for each of its Types
        if key not in self.cells:
            return [ref for part in TOTALS[key][0] for ref in self._cell_refs(part, field)]

        ws, row, columns = self.cells[key]
        return [f"'{ws.title}'!{get_column_letter(columns[field])}{row}"] if field in columns else []

    @classmethod
    def read_table(cls, ws, codes):
        """A table sheet's amount columns, and its rows as (sheet row, our row)."""
        first_row = next(row for row in range(1, ws.max_row + 1) if cls._code(ws, row) in codes)

        # headers: the rows above the first row code
        columns, type_column = {}, None
        for column in range(1, ws.max_column + 1):
            for row in range(1, first_row):
                label = normalize_label(merged_value(ws, row, column))
                if label in cls.AMOUNT_LABELS:
                    columns[cls.AMOUNT_LABELS[label]] = column
                elif label == TYPE_LABEL:
                    type_column = column

        # rows
        rows, code = [], None
        for row in range(first_row, ws.max_row + 1):
            itc_type = type_column and ITC_TYPES.get(normalize_label(ws.cell(row, type_column).value))
            # 6B's Capital Goods and Input Services rows carry their Type, not a code
            if row_code := cls._code(ws, row):
                code = row_code
            elif not itc_type:
                continue

            if key := codes.get(code):
                rows.append((row, key + (itc_type or "")))

        return columns, rows

    @staticmethod
    def _code(ws, row):
        value = ws.cell(row, CODE_COLUMN).value
        return str(value).strip() if value is not None else None

    def _amount(self, key, field):
        value = (self.rows.get(key) or {}).get(field)
        if value is None:
            return None

        value = flt(value, 2)
        # or 0: a negated 0 is -0.0, which a spreadsheet can show as -0.00
        return (-value or 0.0) if key in NEGATIVE_ROWS else value

    def fill_readme(self):
        home = self.excel.wb[HOME_SHEET]
        self.set_merged(home, HOME_ROW, HOME_GSTIN_COLUMN, self.gstin)
        self.set_merged(home, HOME_ROW, HOME_YEAR_COLUMN, self.year)


class DetailsExcel:
    """The page's Detailed view: the summary, every document under its row, and the HSN rows."""

    DEFAULT_DATA_FORMAT: ClassVar[dict] = {"height": 15}

    def __init__(self, gstin, year):
        self.gstin = gstin
        self.year = year
        self.rows, self.books = get_generated_year(gstin, year)

    def export(self):
        excel = ExcelExporter()
        excel.remove_sheet("Sheet")

        for sheet_name, headers, data in (
            ("summary", self.get_summary_headers(), self.get_summary_data()),
            ("documents", self.get_document_headers(), self.get_document_data()),
            ("hsn", self.get_hsn_headers(), self.get_hsn_data()),
        ):
            excel.create_sheet(
                sheet_name=sheet_name,
                headers=headers,
                data=data,
                default_data_format=self.DEFAULT_DATA_FORMAT,
                add_totals=False,
            )

        excel.export(f"GSTR-9-Details-{self.gstin}-{self.year}")

    def get_summary_data(self):
        return [{**row, "source": SOURCES.get(key)} for key, row in self.rows.items()]

    def get_document_data(self):
        # a row's documents carry its table and description, so a filter on them gives the row's documents
        return [
            {**document, "table": row.table, "description": row.description}
            for row in GSTR9_ROWS
            if row.key not in HSN_ROWS
            for document in self.books.get(row.key, ())
        ]

    def get_hsn_data(self):
        return [
            {**item, "table": key}
            for key in (HSN_OUTWARD_ROW, HSN_INWARD_ROW)
            for item in self.books.get(key, ())
        ]

    def get_summary_headers(self):
        return [
            *self.get_row_headers(),
            *self.get_amount_headers(DOCUMENT_FIELDS),
            {
                "label": _("No. of Documents"),
                "fieldname": "no_of_records",
                "header_format": {"width": ExcelWidth.XS.value},
            },
            {"label": _("Source"), "fieldname": "source", "header_format": {"width": ExcelWidth.XXL.value}},
        ]

    def get_document_headers(self):
        return [
            *self.get_row_headers(),
            {"label": _("Voucher Type"), "fieldname": "voucher_type"},
            {"label": _("Voucher No"), "fieldname": "voucher_no"},
            {
                "label": _("Posting Date"),
                "fieldname": "posting_date",
                "header_format": {"width": ExcelWidth.SM.value},
            },
            {
                "label": _("ITC Claim Period"),
                "fieldname": "itc_claim_period",
                "header_format": {"width": ExcelWidth.SM.value},
            },
            {"label": _("Party GSTIN"), "fieldname": "party_gstin"},
            {
                "label": _("Party Name"),
                "fieldname": "party_name",
                "header_format": {"width": ExcelWidth.XXL.value},
            },
            *self.get_amount_headers(DOCUMENT_FIELDS),
        ]

    def get_hsn_headers(self):
        return [
            {"label": _("Table"), "fieldname": "table", "header_format": {"width": ExcelWidth.XS.value}},
            {"label": _("HSN Code"), "fieldname": DocField.HSN_CODE},
            {
                "label": _("Description"),
                "fieldname": DocField.DESCRIPTION,
                "header_format": {"width": ExcelWidth.XXL.value},
            },
            {"label": _("UQC"), "fieldname": DocField.UOM},
            {"label": _("Quantity"), "fieldname": DocField.QUANTITY},
            {
                "label": _("Rate"),
                "fieldname": DocField.TAX_RATE,
                "header_format": {"width": ExcelWidth.XS.value},
            },
            # GSTR-1's HSN rows name the amounts as a document's totals
            *self.get_amount_headers(HSN_AMOUNT_FIELDS),
        ]

    def get_row_headers(self):
        return [
            {"label": _("Table"), "fieldname": "table", "header_format": {"width": ExcelWidth.XS.value}},
            {
                "label": _("Description"),
                "fieldname": "description",
                "header_format": {"width": ExcelWidth.XXL.value},
            },
        ]

    def get_amount_headers(self, fieldnames):
        return [
            {
                "label": _(label),
                "fieldname": fieldnames[field],
                "data_format": {"number_format": AMOUNT_FORMAT},
            }
            for field, label in AMOUNT_COLUMNS.items()
        ]


@frappe.whitelist()
@validate_gstin_permission(doctype=RETURN_LOG)
def download_offline_tool_excel(company_gstin: str, year: str):
    frappe.has_permission(DOCTYPE, "export", throw=True)

    file_name, content = GSTR9Exporter(company_gstin, year).build()
    provide_binary_file(file_name.removesuffix(".xlsx"), "xlsx", content)


@frappe.whitelist()
@validate_gstin_permission(doctype=RETURN_LOG)
def download_details_excel(company_gstin: str, year: str):
    frappe.has_permission(DOCTYPE, "export", throw=True)
    DetailsExcel(company_gstin, year).export()
