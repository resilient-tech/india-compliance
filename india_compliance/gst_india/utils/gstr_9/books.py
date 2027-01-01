"""Books of one GSTIN for a GSTR-9 year: read month by month, one line per document under its GSTR-9 row."""

import frappe
from frappe.utils import add_days, add_months, add_years, flt, get_last_day, getdate

from india_compliance.gst_india.utils.gstr_1.gstr_1_books_map import GSTR1BooksData
from india_compliance.gst_india.utils.gstr_1.sections import _shared as s
from india_compliance.gst_india.utils.gstr_9.purchases import Purchases
from india_compliance.gst_india.utils.gstr_9.sales import Sales
from india_compliance.gst_returns.fields.gstr9 import AMOUNT_FIELDS

# where the books come from; each reads its documents with add_monthly_data, and with add_yearly_data what it
# reads once for the year
DATA_SOURCES = (Sales, Purchases)

# what an item adds to the year's HSN row of the same code, unit and rate
HSN_SUMMED_FIELDS = ("qty", *s.BOOKS_COLUMNS.values())


class GSTR9Books:
    def __init__(self, company, company_gstin, year, filter_by):
        self.from_date = getdate(f"{year[:4]}-04-01")
        self.to_date = add_days(add_years(self.from_date, 1), -1)
        self.filters = frappe._dict(company=company, company_gstin=company_gstin, filter_by=filter_by)
        self.row_documents = {}
        self.hsn = {}

    def get_books(self, on_month=None):
        sources = [source(self) for source in DATA_SOURCES]

        # one month of item rows in memory at a time; the year keeps one line per document
        for months_into_year in range(12):
            self.month = add_months(self.from_date, months_into_year)
            self.filters.update(from_date=self.month, to_date=get_last_day(self.month))
            for source in sources:
                source.add_monthly_data()

            if on_month:
                on_month(months_into_year + 1)

        # few rows each, so one read for the year rather than one a month
        self.filters.update(from_date=self.from_date, to_date=self.to_date)
        for source in sources:
            source.add_yearly_data()

        return {**self.get_row_documents(), **self.get_hsn_rows()}

    def is_this_year(self, date):
        return self.from_date <= getdate(date) <= self.to_date

    def add_document(self, gstr9_row, row, voucher_type, voucher_no, party_gstin=None, party_name=None):
        """Add the row's amounts to its document under `gstr9_row`."""
        documents = self.row_documents.setdefault(gstr9_row, {})
        document = documents.get((voucher_type, voucher_no))

        if not document:
            document = documents[(voucher_type, voucher_no)] = {
                "voucher_type": voucher_type,
                "voucher_no": voucher_no,
                "posting_date": row.get("posting_date"),
                "itc_claim_period": row.get("itc_claim_period"),
                "party_gstin": party_gstin,
                "party_name": party_name,
                **dict.fromkeys(AMOUNT_FIELDS, 0),
            }

        # rounded once per document in get_row_documents, as the document itself rounds its total
        for field in AMOUNT_FIELDS:
            document[field] += flt(row.get(field))

    def add_hsn_items(self, gstr9_row, items):
        """Add the month's items to the year's under `gstr9_row`, one item per code, unit and rate."""
        year_items = self.hsn.setdefault(gstr9_row, {})

        for item in items:
            if not item.get("hsn_sub_category"):
                continue

            group = (item.gst_hsn_code, item.uom, flt(item.gst_rate))
            # kept unrounded, so GSTR-1's HSN builder rounds the year once in get_hsn_rows
            if year_item := year_items.get(group):
                for field in HSN_SUMMED_FIELDS:
                    year_item[field] += flt(item.get(field))
            else:
                year_items[group] = frappe._dict(
                    item, **{field: flt(item.get(field)) for field in HSN_SUMMED_FIELDS}
                )

    def get_row_documents(self):
        return {
            gstr9_row: [
                {**document, **{field: flt(document[field], 2) for field in AMOUNT_FIELDS}}
                for document in documents.values()
            ]
            for gstr9_row, documents in self.row_documents.items()
        }

    def get_hsn_rows(self):
        hsn_data = GSTR1BooksData(self.filters)
        return {
            gstr9_row: [
                row for rows in hsn_data.prepare_hsn_data(items.values()).values() for row in rows.values()
            ]
            for gstr9_row, items in self.hsn.items()
        }
