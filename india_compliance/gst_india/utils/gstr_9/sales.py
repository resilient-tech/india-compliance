"""Sales Invoices as GSTR-1 sorts them, and advances: Tables 4, 5, 10, 11 and 17 of GSTR-9."""

import frappe
from frappe.utils import add_days, add_months, getdate

from india_compliance.gst_india.utils.gstr3b.gstr3b_outward_data import GSTR3BOutwardInvoices
from india_compliance.gst_india.utils.gstr_1.gstr_1_data import GSTR1Invoices
from india_compliance.gst_india.utils.gstr_1.sections import cdnur
from india_compliance.gst_returns.fields.gstr1 import B2BInvoiceType, Category, ItemField, SubCategory
from india_compliance.gst_returns.fields.gstr9 import HSN_OUTWARD_ROW, NEXT_YEAR_MONTHS

# which row a sales category lands in, as GSTR-1 sorts the invoice
SALES_SUB_CATEGORY_ROWS = {
    SubCategory.B2CL.value: "4A",
    SubCategory.B2CS.value: "4A",
    SubCategory.B2B_REGULAR.value: "4B",
    SubCategory.EXPWP.value: "4C",
    SubCategory.SEZWP.value: "4D",
    SubCategory.DE.value: "4E",
    SubCategory.EXPWOP.value: "5A",
    SubCategory.SEZWOP.value: "5B",
    SubCategory.B2B_REVERSE_CHARGE.value: "5C",
}
SALES_CATEGORY_ROWS = {Category.ECOM_RCM.value: "5C1"}
NIL_EXEMPT_ROWS = {"Exempted": "5D", "Nil-Rated": "5E", "Non-GST": "5F"}

# credit / debit notes: on supplies with tax, and on supplies without (SEZ and exports without tax, reverse charge,
# nil-rated, exempted, non-GST)
CN_DN_ROWS = {"credit": "4I", "debit": "4J"}
TAX_FREE_CN_DN_ROWS = {"credit": "5H", "debit": "5I"}

# notes of next April to October against this year's sales
NEXT_YEAR_CN_DN_ROWS = {"credit": "11", "debit": "10"}

ADVANCES_ROW = "4F"


class Sales:
    """Sales Invoices, credit and debit notes, and advances, read through GSTR-1's and GSTR-3B's queries."""

    def __init__(self, books):
        self.books = books

    def add_monthly_data(self):
        """The month's Sales Invoices, credit notes and debit notes: Tables 4, 5 and 17."""
        gstr1 = GSTR1Invoices(self.books.filters)
        invoices = gstr1.get_invoices_for_item_wise_summary()
        # Table 17 is one list, without GSTR-1's split into B2B and B2C
        gstr1.process_invoices(invoices, bifurcate_hsn=False)

        for invoice in invoices:
            if gstr9_row := get_sales_row(invoice):
                self.add_sales_document(gstr9_row, invoice, "Sales Invoice")

        self.books.add_hsn_items(HSN_OUTWARD_ROW, invoices)

    def add_yearly_data(self):
        self.add_advances()
        self.add_next_year_credit_debit_notes()

    def add_advances(self):
        """4F: advances received less advances adjusted, as in GSTR-1 Tables 11A and 11B."""
        # GSTR-3B's rows keep one line per Payment Entry, with GSTR-9's amount names; a copy of the filters,
        # as it sets its own Filter By on them
        filters = frappe._dict(self.books.filters)
        for advance in GSTR3BOutwardInvoices(filters).get_advance_adjustment_invoices():
            self.add_sales_document(ADVANCES_ROW, advance, "Payment Entry")

    def add_next_year_credit_debit_notes(self):
        """10 and 11: notes posted in April to October of the next year against this year's invoices."""
        next_year = add_months(self.books.from_date, 12)
        filters = frappe._dict(
            self.books.filters,
            from_date=next_year,
            to_date=add_days(add_months(next_year, NEXT_YEAR_MONTHS), -1),
            year_from=self.books.from_date,
            year_to=self.books.to_date,
        )

        for note in NextYearCreditDebitNotes(filters).get_invoices_for_item_wise_summary():
            self.add_sales_document(NEXT_YEAR_CN_DN_ROWS[get_note_side(note)], note, "Sales Invoice")

    def add_sales_document(self, gstr9_row, row, voucher_type):
        """A row of the GSTR-1 query, which names cess `total_cess_amount`."""
        row[ItemField.CESS] = row.total_cess_amount
        # a sale is returned in the month it is posted
        row.itc_claim_period = getdate(row.posting_date).strftime("%m%Y")
        self.books.add_document(
            gstr9_row, row, voucher_type, row.invoice_no, row.get("billing_address_gstin"), row.customer_name
        )


def get_sales_row(invoice):
    if gstr9_row := SALES_CATEGORY_ROWS.get(invoice.invoice_category):
        return gstr9_row

    sub_category = invoice.invoice_sub_category
    is_cn_dn = sub_category in (SubCategory.CDNR.value, SubCategory.CDNUR.value)

    # Law: 4A is net of its notes (GSTR-1 Table 5 with Table 9); 4I and 4J cover only 4B to 4E;
    # Form GSTR-9 instructions, Notfn 74/2018-CT dt 31.12.2018
    if invoice.invoice_type == cdnur.LARGE_UNREGISTERED:
        return SALES_SUB_CATEGORY_ROWS[SubCategory.B2CL.value]

    # Law: notes on 5A to 5F go to 5H and 5I; netting them is an option only up to FY 2024-25;
    # Form GSTR-9 instructions, Notfn 13/2025-CT dt 17.09.2025
    if sub_category == SubCategory.NIL_EXEMPT.value and (invoice.is_return or invoice.is_debit_note):
        return TAX_FREE_CN_DN_ROWS[get_note_side(invoice)]

    if is_cn_dn and (
        invoice.invoice_type in (B2BInvoiceType.SEWOP.value, cdnur.EXPORT_WITHOUT_TAX)
        or invoice.is_reverse_charge
    ):
        return TAX_FREE_CN_DN_ROWS[get_note_side(invoice)]

    if is_cn_dn:
        return CN_DN_ROWS[get_note_side(invoice)]

    if sub_category == SubCategory.NIL_EXEMPT.value:
        return NIL_EXEMPT_ROWS.get(invoice.gst_treatment)

    return SALES_SUB_CATEGORY_ROWS.get(sub_category)


def get_note_side(invoice):
    return "debit" if invoice.is_debit_note else "credit"


class NextYearCreditDebitNotes(GSTR1Invoices):
    """Credit and debit notes against Sales Invoices of the GSTR-9 year."""

    def get_base_query(self):
        returned_si = frappe.qb.DocType("Sales Invoice", alias="returned_si")
        return (
            super()
            .get_base_query()
            .where((self.si.is_return == 1) | (self.si.is_debit_note == 1))
            .where(returned_si.posting_date[self.filters.year_from : self.filters.year_to])
        )
