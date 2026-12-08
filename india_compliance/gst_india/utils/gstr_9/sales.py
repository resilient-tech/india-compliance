"""Sales Invoices as GSTR-1 sorts them, and advances: Tables 4, 5, 10, 11 and 17 of GSTR-9."""

import frappe
from frappe.utils import add_days, add_months

from india_compliance.gst_india.utils.gstr3b.gstr3b_outward_data import GSTR3BOutwardInvoices
from india_compliance.gst_india.utils.gstr_1.gstr_1_books_map import GSTR1BooksData
from india_compliance.gst_india.utils.gstr_1.gstr_1_data import GSTR1Invoices
from india_compliance.gst_india.utils.gstr_1.sections import cdnur
from india_compliance.gst_returns.fields.gstr1 import B2BInvoiceType, SubCategory
from india_compliance.gst_returns.fields.gstr9 import (
    ADVANCES_ROW,
    HSN_OUTWARD_ROW,
    NEXT_YEAR_MONTHS,
    NEXT_YEAR_NOTE_ROWS,
    NIL_EXEMPT_ROWS,
    NOTE_ROWS,
    SALES_CATEGORY_ROWS,
    SALES_SUB_CATEGORY_ROWS,
    TAX_FREE_NOTE_ROWS,
)

NOTE_SUB_CATEGORIES = (SubCategory.CDNR.value, SubCategory.CDNUR.value)

# notes on these supplies carry no tax, so they go to Table 5
TAX_FREE_NOTE_TYPES = (B2BInvoiceType.SEWOP.value, cdnur.EXPORT_WITHOUT_TAX)


def add_sales(books):
    """The month's Sales Invoices, credit notes and debit notes."""
    gstr1 = GSTR1Invoices(books.filters)
    invoices = gstr1.get_invoices_for_item_wise_summary()
    # Table 17 is one list, without GSTR-1's split into B2B and B2C
    gstr1.process_invoices(invoices, bifurcate_hsn=False)

    for invoice in invoices:
        if key := get_sales_row(invoice):
            books.add_gstr1_row(key, invoice, "Sales Invoice")

    books.add_hsn(HSN_OUTWARD_ROW, GSTR1BooksData(books.filters).prepare_hsn_data(invoices))


def get_sales_row(invoice):
    if key := SALES_CATEGORY_ROWS.get(invoice.invoice_category):
        return key

    if invoice.invoice_sub_category == SubCategory.NIL_EXEMPT.value:
        return NIL_EXEMPT_ROWS.get(invoice.gst_treatment)

    if invoice.invoice_sub_category in NOTE_SUB_CATEGORIES:
        is_tax_free = invoice.invoice_type in TAX_FREE_NOTE_TYPES or invoice.is_reverse_charge
        rows = TAX_FREE_NOTE_ROWS if is_tax_free else NOTE_ROWS
        return rows["debit" if invoice.is_debit_note else "credit"]

    return SALES_SUB_CATEGORY_ROWS.get(invoice.invoice_sub_category)


class NextYearNotes(GSTR1Invoices):
    """Credit and debit notes against Sales Invoices of the GSTR-9 year."""

    def get_base_query(self):
        returned_si = frappe.qb.DocType("Sales Invoice", alias="returned_si")
        return (
            super()
            .get_base_query()
            .where((self.si.is_return == 1) | (self.si.is_debit_note == 1))
            .where(returned_si.posting_date[self.filters.year_from : self.filters.year_to])
        )


def add_next_year_notes(books):
    """10 and 11: notes posted in April to October of the next year against this year's invoices."""
    next_year = add_months(books.from_date, 12)
    filters = frappe._dict(
        books.filters,
        from_date=next_year,
        to_date=add_days(add_months(next_year, NEXT_YEAR_MONTHS), -1),
        year_from=books.from_date,
        year_to=books.to_date,
    )

    for note in NextYearNotes(filters).get_invoices_for_item_wise_summary():
        books.add_gstr1_row(
            NEXT_YEAR_NOTE_ROWS["debit" if note.is_debit_note else "credit"], note, "Sales Invoice"
        )


def add_advances(books):
    """4F: advances received less advances adjusted, as in GSTR-1 Tables 11A and 11B."""
    # GSTR-3B's rows keep one line per Payment Entry, with GSTR-9's amount names
    for advance in GSTR3BOutwardInvoices(books.filters).get_advance_adjustment_invoices():
        books.add_gstr1_row(ADVANCES_ROW, advance, "Payment Entry")
