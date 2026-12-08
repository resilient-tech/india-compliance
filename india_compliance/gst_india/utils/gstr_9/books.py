"""Books of one GSTIN for a GSTR-9 year: read month by month, one line per document under its GSTR-9 row."""

import frappe
from frappe.utils import add_days, add_months, add_years, flt, get_last_day, getdate

from india_compliance.gst_india.utils.gstr_1.sections import hsn
from india_compliance.gst_india.utils.gstr_9.sales import Sales
from india_compliance.gst_returns.fields.gstr1 import DocField, ItemField
from india_compliance.gst_returns.fields.gstr9 import AMOUNT_FIELDS

# where the books come from; each reads its documents with add_month, and with add_year what it reads once
# for the year
DATA_SOURCES = (Sales,)

# what a month's HSN row adds to the year's row of the same code, unit and rate
HSN_SUMMED_FIELDS = (DocField.QUANTITY, *hsn.VALUE_PARTS, DocField.DOC_VALUE)


class GSTR9Books:
    def __init__(self, company, company_gstin, year):
        self.from_date = getdate(f"{year[:4]}-04-01")
        self.to_date = add_days(add_years(self.from_date, 1), -1)
        self.filters = frappe._dict(company=company, company_gstin=company_gstin)
        self.documents = {}
        self.hsn = {}

    def get_books(self):
        sources = [source(self) for source in DATA_SOURCES]

        # one month of item rows in memory at a time; the year keeps one line per document
        for months_into_year in range(12):
            self.month = add_months(self.from_date, months_into_year)
            self.filters.update(from_date=self.month, to_date=get_last_day(self.month))
            for source in sources:
                source.add_month()

        # few rows each, so one read for the year rather than one a month
        self.filters.update(from_date=self.from_date, to_date=self.to_date)
        for source in sources:
            source.add_year()

        return self.to_books()

    def add(self, key, row, voucher_type, voucher_no, party_gstin=None, party_name=None):
        """Add the row's amounts to its document under the GSTR-9 row `key`."""
        documents = self.documents.setdefault(key, {})
        document = documents.get((voucher_type, voucher_no))

        if not document:
            document = documents[(voucher_type, voucher_no)] = {
                "voucher_type": voucher_type,
                "voucher_no": voucher_no,
                "posting_date": row.get("posting_date"),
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
        self.add(key, row, voucher_type, row.invoice_no, row.get("billing_address_gstin"), row.customer_name)

    def add_hsn(self, key, hsn_data):
        """Add a month's HSN rows, as GSTR-1 builds them, to the year's rows under the GSTR-9 row `key`."""
        year_rows = self.hsn.setdefault(key, {})

        for rows in hsn_data.values():
            for group, row in rows.items():
                if group not in year_rows:
                    year_rows[group] = row
                    continue

                for field in HSN_SUMMED_FIELDS:
                    year_rows[group][field] = flt(year_rows[group][field] + row[field], 2)

    def to_books(self):
        return {
            **{
                key: [
                    {**document, **{field: flt(document[field], 2) for field in AMOUNT_FIELDS}}
                    for document in documents.values()
                ]
                for key, documents in self.documents.items()
            },
            **{key: list(rows.values()) for key, rows in self.hsn.items()},
        }
