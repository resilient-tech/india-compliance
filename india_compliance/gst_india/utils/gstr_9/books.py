"""Books of one GSTIN for a GSTR-9 year: read month by month, one line per document under its GSTR-9 row."""

import frappe
from frappe.utils import add_days, add_months, add_years, flt, get_last_day, getdate

from india_compliance.gst_india.utils.gstr_1.gstr_1_books_map import GSTR1BooksData
from india_compliance.gst_india.utils.gstr_1.sections import _shared as s
from india_compliance.gst_india.utils.gstr_9.purchases import Purchases
from india_compliance.gst_india.utils.gstr_9.sales import Sales
from india_compliance.gst_returns.fields.gstr1 import ItemField
from india_compliance.gst_returns.fields.gstr9 import AMOUNT_FIELDS

# where the books come from; each reads its documents with add_month, and with add_year what it reads once
# for the year
DATA_SOURCES = (Sales, Purchases)

# what an item adds to the year's HSN row of the same code, unit and rate
HSN_SUMMED_FIELDS = ("qty", *s.BOOKS_COLUMNS.values())


class GSTR9Books:
    def __init__(self, company, company_gstin, year, filter_by):
        self.from_date = getdate(f"{year[:4]}-04-01")
        self.to_date = add_days(add_years(self.from_date, 1), -1)
        self.filters = frappe._dict(company=company, company_gstin=company_gstin, filter_by=filter_by)
        self.documents = {}
        self.hsn = {}

    def get_books(self, on_month=None):
        sources = [source(self) for source in DATA_SOURCES]

        # one month of item rows in memory at a time; the year keeps one line per document
        for months_into_year in range(12):
            self.month = add_months(self.from_date, months_into_year)
            self.filters.update(from_date=self.month, to_date=get_last_day(self.month))
            for source in sources:
                source.add_month()

            if on_month:
                on_month(months_into_year + 1)

        # few rows each, so one read for the year rather than one a month
        self.filters.update(from_date=self.from_date, to_date=self.to_date)
        for source in sources:
            source.add_year()

        return self.to_books()

    def is_this_year(self, date):
        return self.from_date <= getdate(date) <= self.to_date

    def add(self, key, row, voucher_type, voucher_no, party_gstin=None, party_name=None):
        """Add the row's amounts to its document under the GSTR-9 row `key`."""
        documents = self.documents.setdefault(key, {})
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

        # rounded once per document in to_books, as the document itself rounds its total
        for field in AMOUNT_FIELDS:
            document[field] += flt(row.get(field))

    def add_gstr1_row(self, key, row, voucher_type):
        """A row of the GSTR-1 query, which names cess `total_cess_amount`."""
        row[ItemField.CESS] = row.total_cess_amount
        # a sale is returned in the month it is posted
        row.itc_claim_period = getdate(row.posting_date).strftime("%m%Y")
        self.add(key, row, voucher_type, row.invoice_no, row.get("billing_address_gstin"), row.customer_name)

    def add_gstr3b_row(self, key, row):
        """A row of the GSTR-3B inward query."""
        self.add(
            key, row, row.voucher_type, row.voucher_no, row.get("supplier_gstin"), row.get("supplier_name")
        )

    def add_hsn(self, key, items):
        """Add the month's items to the year's under the GSTR-9 row `key`, one item per code, unit and rate."""
        year_items = self.hsn.setdefault(key, {})

        for item in items:
            if not item.get("hsn_sub_category"):
                continue

            group = (item.gst_hsn_code, item.uom, flt(item.gst_rate))
            # kept unrounded, so GSTR-1's HSN builder rounds the year once in to_books
            if year_item := year_items.get(group):
                for field in HSN_SUMMED_FIELDS:
                    year_item[field] += flt(item.get(field))
            else:
                year_items[group] = frappe._dict(
                    item, **{field: flt(item.get(field)) for field in HSN_SUMMED_FIELDS}
                )

    def to_books(self):
        return {
            **{
                key: [
                    {**document, **{field: flt(document[field], 2) for field in AMOUNT_FIELDS}}
                    for document in documents.values()
                ]
                for key, documents in self.documents.items()
            },
            **{
                key: [
                    row
                    for rows in GSTR1BooksData(self.filters).prepare_hsn_data(items.values()).values()
                    for row in rows.values()
                ]
                for key, items in self.hsn.items()
            },
        }
