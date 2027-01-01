"""Purchases as GSTR-3B sorts them: Tables 4G, 6, 7, 8, 13, 16A and 18 of GSTR-9."""

import frappe
from frappe.utils import add_days, add_months, getdate

from india_compliance.gst_india.report.summary_of_itc_availed.summary_of_itc_availed import (
    Category,
    ITCAvailedCategory,
    SubCategory,
)
from india_compliance.gst_india.utils.gstr3b.gstr3b_inward_data import (
    ITC_AVAILABLE,
    ITC_RECLAIMED,
    ITC_REVERSED,
    GSTR3BInwardInvoices,
)
from india_compliance.gst_india.utils.itc_claim import SUPPORTED_DOCTYPES
from india_compliance.gst_returns.fields.gstr9 import (
    HSN_INWARD_ROW,
    ITC_CLAIM_PERIOD,
    NEXT_YEAR_MONTHS,
    POSTING_DATE,
)

# the doctypes with items, as the HSN-wise summary of inward supplies reads them
ITEM_DOCTYPES = ("Purchase Invoice", "Bill of Entry")

# the Summary of ITC Availed report's split of ITC claimed in the year
CATEGORIES = ITCAvailedCategory()
ITC_CATEGORY_ROWS = {
    Category.INWARD_DOMESTIC: "6B",
    Category.UNREG_RCM: "6C",
    Category.REG_RCM: "6D",
    Category.IMPORT_GOODS: "6E",
    Category.IMPORT_SERVICES: "6F",
    Category.ITC_FROM_ISD: "6G",
}
ITC_SUB_CATEGORY_ROWS = {
    SubCategory.INPUTS: "IN",
    SubCategory.CAPITAL_GOODS: "CG",
    SubCategory.INPUT_SERVICES: "IS",
}
NEXT_YEAR_ITC_ROWS = {Category.INWARD_DOMESTIC: "8C", Category.IMPORT_GOODS: "8H1"}

# Journal Entry Reversal Type; rules 42 and 43 share one value, so 7C and 7D stay together
REVERSAL_TYPE_ROWS = {"As per rules 42 & 43 of CGST Rules": "7C+7D", "Others": "7H"}


class GSTR9Purchases(GSTR3BInwardInvoices):
    """GSTR-3B's inward rows, with what GSTR-9 also shows or splits by: the supplier's name, ITC Claim
    Period and Is Fixed Asset."""

    def get_base_purchase_query(self):
        return (
            super()
            .get_base_purchase_query()
            .select(self.PI.supplier_name, self.PI.itc_claim_period, self.PI_ITEM.is_fixed_asset)
        )

    def get_base_boe_query(self):
        item = frappe.qb.DocType("Item")
        return (
            super()
            .get_base_boe_query()
            .left_join(item)
            .on(item.name == self.BOE_ITEM.item_code)
            .select(self.BOE.itc_claim_period, item.is_fixed_asset)
        )

    def get_base_isd_query(self):
        return (
            super()
            .get_base_isd_query()
            .select(
                self.ISD.party_gstin.as_("supplier_gstin"),
                self.ISD.party.as_("supplier_name"),
                self.ISD.itc_claim_period,
            )
        )


class PostedPurchases(GSTR9Purchases):
    """Purchases GSTR-9 counts in the year they are posted, whenever their ITC is claimed."""

    def get_base_purchase_query(self):
        return (
            super()
            .get_base_purchase_query()
            .where(
                (self.PI.is_reverse_charge == 1)
                | (self.PI.itc_classification == "Import Of Goods")
                | (self.PI.gst_category == "Registered Composition")
            )
        )


class NextYearClaims(GSTR9Purchases):
    """ITC on purchases of the GSTR-9 year, claimed in the next year."""

    def apply_itc_period_filter(self, query, doc):
        return (
            super()
            .apply_itc_period_filter(query, doc)
            .where(doc.posting_date[self.filters.year_from : self.filters.year_to])
        )


class Purchases:
    """Purchase Invoices, Bills of Entry, ISD Recipient Invoices and ITC Journal Entries, read through
    GSTR-3B's inward query."""

    def __init__(self, books):
        self.books = books

    def add_monthly_data(self):
        """The month's ITC, by Filter By: Tables 6 and 7, and the month's items for 18."""
        hsn_rows = []

        for row in GSTR9Purchases(self.books.filters).get_all_data():
            if gstr9_row := self.get_itc_row(row):
                self.add_purchase_document(gstr9_row, row)

            if row.voucher_type in ITEM_DOCTYPES and row.invoice_category != ITC_REVERSED:
                # GSTR-1's HSN builder names cess so
                row.total_cess_amount = row.cess_amount
                hsn_rows.append(row)

        self.books.add_hsn_items(HSN_INWARD_ROW, hsn_rows)

    def add_yearly_data(self):
        self.add_posted_purchases()

        # by posting date a bill is claimed in the year it is posted
        if self.books.filters.filter_by == ITC_CLAIM_PERIOD:
            self.add_next_year_claims()

    def get_itc_row(self, row):
        if row.invoice_category == ITC_RECLAIMED:
            return "6H"

        if row.invoice_category == ITC_REVERSED and row.voucher_type == "Journal Entry":
            return REVERSAL_TYPE_ROWS.get(row.ineligibility_reason)

        if row.invoice_category == ITC_REVERSED:
            # Law: Table 7 reverses ITC of the year only; FAQ 27, GSTN FAQ on GSTR-9 for FY 2024-25 dt 17.12.2025
            return "7E" if self.books.is_this_year(row.posting_date) else None

        # GSTR-3B also gives a reclaim Journal Entry as ITC Available; it counts once, in 6H
        if row.invoice_category != ITC_AVAILABLE or row.voucher_type == "Journal Entry":
            return None

        if getdate(row.posting_date) < self.books.from_date:
            return "6A1"

        category = CATEGORIES.get_category(row)
        gstr9_row = ITC_CATEGORY_ROWS[category]
        if sub_category := ITC_SUB_CATEGORY_ROWS.get(CATEGORIES.get_subcategory(row, category)):
            return f"{gstr9_row}-{sub_category}"

        return gstr9_row

    def add_posted_purchases(self):
        """4G: tax paid on reverse charge, as GSTR-3B 3.1(d); 8G: IGST paid on imports of goods; 16A: bought
        from composition suppliers."""
        purchases = PostedPurchases(frappe._dict(self.books.filters, filter_by=POSTING_DATE))

        for doctype in ITEM_DOCTYPES:
            for row in purchases.get_data(doctype):
                # GSTR-3B repeats an ineligible item to reverse its ITC; the item itself is already here
                if row.invoice_category == ITC_REVERSED:
                    continue

                if row.is_reverse_charge:
                    self.add_purchase_document("4G", row)

                if row.itc_classification == "Import Of Goods":
                    self.add_purchase_document("8G", row)

                if row.gst_category == "Registered Composition":
                    self.add_purchase_document("16A", row)

    def add_next_year_claims(self):
        """8C, 8H1 and 13: ITC claimed in April to October of the next year."""
        next_year = add_months(self.books.from_date, 12)
        claims = NextYearClaims(
            frappe._dict(
                self.books.filters,
                filter_by=ITC_CLAIM_PERIOD,
                from_date=next_year,
                to_date=add_days(add_months(next_year, NEXT_YEAR_MONTHS), -1),
                year_from=self.books.from_date,
                year_to=self.books.to_date,
            )
        )

        # only documents with an ITC Claim Period; a Journal Entry has none, so it never counts here
        for doctype in sorted(SUPPORTED_DOCTYPES):
            for row in claims.get_data(doctype):
                if row.invoice_category != ITC_AVAILABLE:
                    continue

                if gstr9_row := NEXT_YEAR_ITC_ROWS.get(CATEGORIES.get_category(row)):
                    self.add_purchase_document(gstr9_row, row)

                self.add_purchase_document("13", row)

    def add_purchase_document(self, gstr9_row, row):
        self.books.add_document(
            gstr9_row,
            row,
            row.voucher_type,
            row.voucher_no,
            row.get("supplier_gstin"),
            row.get("supplier_name"),
        )
