# Copyright (c) 2022, Resilient Tech and contributors
# For license information, please see license.txt

from enum import Enum

import frappe
from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import (
    get_accounting_dimensions,
)
from frappe import _
from frappe.query_builder import Case
from frappe.query_builder.custom import ConstantColumn
from frappe.query_builder.functions import Abs, IfNull, Max, Sum
from frappe.utils import add_months, add_years, cint, format_date, get_first_day, getdate, rounded
from pypika.terms import LiteralValue
from rapidfuzz import fuzz, process

from india_compliance.gst_india.constants import GST_TAX_TYPES, TAXABLE_GST_TREATMENTS
from india_compliance.gst_india.utils import get_gstin_list, get_party_for_gstin, get_periods_between_dates
from india_compliance.gst_india.utils.gstr_2 import (
    IMPORT_CATEGORY,
    ISD_CATEGORY,
    NON_RECONCILE_CATEGORY,
    ReturnType,
    get_gstin_name,
)
from india_compliance.gst_india.utils.itc_claim import (
    SUPPORTED_DOCTYPES,
    get_gst_fy_start,
    set_itc_claim_period_on_match,
)


class Fields(Enum):
    FISCAL_YEAR = "fy"
    SUPPLIER_GSTIN = "supplier_gstin"
    COMPANY_GSTIN = "company_gstin"
    BILL_NO = "bill_no"
    BILL_DATE = "bill_date"
    PLACE_OF_SUPPLY = "place_of_supply"
    REVERSE_CHARGE = "is_reverse_charge"
    TAXABLE_VALUE = "taxable_value"
    CGST = "cgst"
    SGST = "sgst"
    IGST = "igst"
    CESS = "cess"
    TOTAL_GST = "total_gst"


class Rule(Enum):
    EXACT_MATCH = "Exact Match"
    FUZZY_MATCH = "Fuzzy Match"
    ROUNDING_DIFFERENCE = "Rounding Difference"  # <= 1 hardcoded


class MatchStatus(Enum):
    EXACT_MATCH = "Exact Match"
    SUGGESTED_MATCH = "Suggested Match"
    MISMATCH = "Mismatch"
    MANUAL_MATCH = "Manual Match"
    NOT_IN_2B = "Matched but Not in 2B"
    ONLY_IN_2A_2B = "Only in 2A/2B"
    ONLY_IN_BOOKS = "Only in Books"


# Summary of rules:
# E = exact, F = fuzzy, N = not compared, number = difference allowed

# GSTIN_RULES = [
#     {"Exact Match":     ["E", "E", "E", "E", "E", "E", 0, 0, 0, 0, 0]},
#     {"Suggested Match": ["E", "E", "E", "F", "E", "E", 0, 0, 0, 0, 0]},
#     {"Suggested Match": ["E", "E", "E", "E", "E", "E", 1, 1, 1, 1, 1]},
#     {"Suggested Match": ["E", "E", "E", "F", "E", "E", 1, 1, 1, 1, 1]},
#     {"Mismatch":        ["E", "E", "N", "E", "N", "N", "N", "N", "N", "N", "N"]},
#     {"Mismatch":        ["E", "E", "N", "F", "N", "N", "N", "N", "N", "N", "N"]},
#     {"Mismatch":        ["E", "E", "E", "N", "E", "E", 1, 1, 1, 1, 1]},
# ]

# PAN level runs on what is left, keyed by pan, so supplier gstin always differs.
# It compares total gst in place of the cgst / sgst / igst split.

# PAN_RULES = [
#     {"Mismatch":       ["E", "N", "E", "E", "E", "E", 1, 1, 1]},
#     {"Mismatch":       ["E", "N", "E", "F", "E", "E", 1, 1, 1]},
#     {"Mismatch":       ["E", "N", "N", "F", "N", "N", "N", "N", "N"]},
#     {"Mismatch":       ["E", "N", "E", "N", "E", "E", 1, 1, 1]},
# ]

# categories covering more than one document type: (inward supply doc_type, purchase is_return)
CDNR_DOC_TYPES = (("Debit Note", 0), ("Credit Note", 1))
ISD_DOC_TYPES = (("ISD Invoice", 0), ("ISD Credit Note", 1))

DOC_TYPES_BY_CATEGORY = {
    "CDNR": CDNR_DOC_TYPES,
    **dict.fromkeys(ISD_CATEGORY, ISD_DOC_TYPES),
}

# 2A/2B reports note values as positive. Credit notes reduce ITC, so they are signed
# negative to match the books, where they are booked as return invoices.
CREDIT_NOTE_DOC_TYPES = ("Credit Note", "ISD Credit Note")

GSTIN_RULES = (
    {
        "match_status": MatchStatus.EXACT_MATCH,
        "rule": {
            Fields.FISCAL_YEAR: Rule.EXACT_MATCH,
            Fields.SUPPLIER_GSTIN: Rule.EXACT_MATCH,
            Fields.COMPANY_GSTIN: Rule.EXACT_MATCH,
            Fields.BILL_NO: Rule.EXACT_MATCH,
            Fields.PLACE_OF_SUPPLY: Rule.EXACT_MATCH,
            Fields.REVERSE_CHARGE: Rule.EXACT_MATCH,
            Fields.TAXABLE_VALUE: Rule.EXACT_MATCH,
            Fields.CGST: Rule.EXACT_MATCH,
            Fields.SGST: Rule.EXACT_MATCH,
            Fields.IGST: Rule.EXACT_MATCH,
            Fields.CESS: Rule.EXACT_MATCH,
        },
    },
    {
        "match_status": MatchStatus.SUGGESTED_MATCH,
        "rule": {
            Fields.FISCAL_YEAR: Rule.EXACT_MATCH,
            Fields.SUPPLIER_GSTIN: Rule.EXACT_MATCH,
            Fields.COMPANY_GSTIN: Rule.EXACT_MATCH,
            Fields.BILL_NO: Rule.FUZZY_MATCH,
            Fields.PLACE_OF_SUPPLY: Rule.EXACT_MATCH,
            Fields.REVERSE_CHARGE: Rule.EXACT_MATCH,
            Fields.TAXABLE_VALUE: Rule.EXACT_MATCH,
            Fields.CGST: Rule.EXACT_MATCH,
            Fields.SGST: Rule.EXACT_MATCH,
            Fields.IGST: Rule.EXACT_MATCH,
            Fields.CESS: Rule.EXACT_MATCH,
        },
    },
    {
        "match_status": MatchStatus.SUGGESTED_MATCH,
        "rule": {
            Fields.FISCAL_YEAR: Rule.EXACT_MATCH,
            Fields.SUPPLIER_GSTIN: Rule.EXACT_MATCH,
            Fields.COMPANY_GSTIN: Rule.EXACT_MATCH,
            Fields.BILL_NO: Rule.EXACT_MATCH,
            Fields.PLACE_OF_SUPPLY: Rule.EXACT_MATCH,
            Fields.REVERSE_CHARGE: Rule.EXACT_MATCH,
            Fields.TAXABLE_VALUE: Rule.ROUNDING_DIFFERENCE,
            Fields.CGST: Rule.ROUNDING_DIFFERENCE,
            Fields.SGST: Rule.ROUNDING_DIFFERENCE,
            Fields.IGST: Rule.ROUNDING_DIFFERENCE,
            Fields.CESS: Rule.ROUNDING_DIFFERENCE,
        },
    },
    {
        "match_status": MatchStatus.SUGGESTED_MATCH,
        "rule": {
            Fields.FISCAL_YEAR: Rule.EXACT_MATCH,
            Fields.SUPPLIER_GSTIN: Rule.EXACT_MATCH,
            Fields.COMPANY_GSTIN: Rule.EXACT_MATCH,
            Fields.BILL_NO: Rule.FUZZY_MATCH,
            Fields.PLACE_OF_SUPPLY: Rule.EXACT_MATCH,
            Fields.REVERSE_CHARGE: Rule.EXACT_MATCH,
            Fields.TAXABLE_VALUE: Rule.ROUNDING_DIFFERENCE,
            Fields.CGST: Rule.ROUNDING_DIFFERENCE,
            Fields.SGST: Rule.ROUNDING_DIFFERENCE,
            Fields.IGST: Rule.ROUNDING_DIFFERENCE,
            Fields.CESS: Rule.ROUNDING_DIFFERENCE,
        },
    },
    {
        "match_status": MatchStatus.MISMATCH,
        "rule": {
            Fields.FISCAL_YEAR: Rule.EXACT_MATCH,
            Fields.SUPPLIER_GSTIN: Rule.EXACT_MATCH,
            # Fields.COMPANY_GSTIN: Rule.MISMATCH,
            Fields.BILL_NO: Rule.EXACT_MATCH,
            # Fields.PLACE_OF_SUPPLY: Rule.MISMATCH,
            # Fields.IS_REVERSE_CHARGE: Rule.MISMATCH,
            # Fields.TAXABLE_VALUE: Rule.MISMATCH,
            # Fields.CGST: Rule.MISMATCH,
            # Fields.SGST: Rule.MISMATCH,
            # Fields.IGST: Rule.MISMATCH,
            # Fields.CESS: Rule.MISMATCH,
        },
    },
    {
        "match_status": MatchStatus.MISMATCH,
        "rule": {
            Fields.FISCAL_YEAR: Rule.EXACT_MATCH,
            Fields.SUPPLIER_GSTIN: Rule.EXACT_MATCH,
            # Fields.COMPANY_GSTIN: Rule.MISMATCH,
            Fields.BILL_NO: Rule.FUZZY_MATCH,
            # Fields.PLACE_OF_SUPPLY: Rule.MISMATCH,
            # Fields.IS_REVERSE_CHARGE: Rule.MISMATCH,
            # Fields.TAXABLE_VALUE: Rule.MISMATCH,
            # Fields.CGST: Rule.MISMATCH,
            # Fields.SGST: Rule.MISMATCH,
            # Fields.IGST: Rule.MISMATCH,
            # Fields.CESS: Rule.MISMATCH,
        },
    },
    {
        "match_status": MatchStatus.MISMATCH,
        "rule": {
            Fields.FISCAL_YEAR: Rule.EXACT_MATCH,
            Fields.SUPPLIER_GSTIN: Rule.EXACT_MATCH,
            Fields.COMPANY_GSTIN: Rule.EXACT_MATCH,
            # Fields.BILL_NO: Rule.MISMATCH,
            Fields.PLACE_OF_SUPPLY: Rule.EXACT_MATCH,
            Fields.REVERSE_CHARGE: Rule.EXACT_MATCH,
            Fields.TAXABLE_VALUE: Rule.ROUNDING_DIFFERENCE,
            Fields.CGST: Rule.ROUNDING_DIFFERENCE,
            Fields.SGST: Rule.ROUNDING_DIFFERENCE,
            Fields.IGST: Rule.ROUNDING_DIFFERENCE,
            Fields.CESS: Rule.ROUNDING_DIFFERENCE,
        },
    },
)


PAN_RULES = (
    {
        "match_status": MatchStatus.MISMATCH,
        "rule": {
            Fields.FISCAL_YEAR: Rule.EXACT_MATCH,
            # Fields.SUPPLIER_GSTIN: Rule.MISMATCH,
            Fields.COMPANY_GSTIN: Rule.EXACT_MATCH,
            Fields.BILL_NO: Rule.EXACT_MATCH,
            Fields.PLACE_OF_SUPPLY: Rule.EXACT_MATCH,
            Fields.REVERSE_CHARGE: Rule.EXACT_MATCH,
            Fields.TAXABLE_VALUE: Rule.ROUNDING_DIFFERENCE,
            Fields.TOTAL_GST: Rule.ROUNDING_DIFFERENCE,
            Fields.CESS: Rule.ROUNDING_DIFFERENCE,
        },
    },
    {
        "match_status": MatchStatus.MISMATCH,
        "rule": {
            Fields.FISCAL_YEAR: Rule.EXACT_MATCH,
            # Fields.SUPPLIER_GSTIN: Rule.MISMATCH,
            Fields.COMPANY_GSTIN: Rule.EXACT_MATCH,
            Fields.BILL_NO: Rule.FUZZY_MATCH,
            Fields.PLACE_OF_SUPPLY: Rule.EXACT_MATCH,
            Fields.REVERSE_CHARGE: Rule.EXACT_MATCH,
            Fields.TAXABLE_VALUE: Rule.ROUNDING_DIFFERENCE,
            Fields.TOTAL_GST: Rule.ROUNDING_DIFFERENCE,
            Fields.CESS: Rule.ROUNDING_DIFFERENCE,
        },
    },
    {
        "match_status": MatchStatus.MISMATCH,
        "rule": {
            Fields.FISCAL_YEAR: Rule.EXACT_MATCH,
            # Fields.SUPPLIER_GSTIN: Rule.MISMATCH,
            # Fields.COMPANY_GSTIN: Rule.MISMATCH,
            Fields.BILL_NO: Rule.FUZZY_MATCH,
            # Fields.PLACE_OF_SUPPLY: Rule.MISMATCH,
            # Fields.IS_REVERSE_CHARGE: Rule.MISMATCH,
            # Fields.TAXABLE_VALUE: Rule.MISMATCH,
            # Fields.CGST: Rule.MISMATCH,
            # Fields.SGST: Rule.MISMATCH,
            # Fields.IGST: Rule.MISMATCH,
            # Fields.CESS: Rule.MISMATCH,
        },
    },
    {
        "match_status": MatchStatus.MISMATCH,
        "rule": {
            Fields.FISCAL_YEAR: Rule.EXACT_MATCH,
            # Fields.SUPPLIER_GSTIN: Rule.MISMATCH,
            Fields.COMPANY_GSTIN: Rule.EXACT_MATCH,
            # Fields.BILL_NO: Rule.MISMATCH,
            Fields.PLACE_OF_SUPPLY: Rule.EXACT_MATCH,
            Fields.REVERSE_CHARGE: Rule.EXACT_MATCH,
            Fields.TAXABLE_VALUE: Rule.ROUNDING_DIFFERENCE,
            Fields.TOTAL_GST: Rule.ROUNDING_DIFFERENCE,
            Fields.CESS: Rule.ROUNDING_DIFFERENCE,
        },
    },
)


class InwardSupply:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)

        self.GSTR2 = frappe.qb.DocType("GST Inward Supply")

    def get_all(self, additional_fields=None, names=None, only_names=False):
        query = self.with_period_filter(additional_fields, include_not_in_2b=True)
        if only_names and not names:
            return

        elif names:
            query = query.where(self.GSTR2.name.isin(names))

        return query.run(as_dict=True)

    def get_unmatched(self, category, amended_category, doc_type=None):
        categories = [category, amended_category or None]
        query = self.with_period_filter()
        query = query.where(IfNull(self.GSTR2.match_status, "") == "").where(
            self.GSTR2.classification.isin(categories)
        )

        if doc_type:
            query = query.where(self.GSTR2.doc_type == doc_type)

        data = query.run(as_dict=True)

        for doc in data:
            doc.fy = BaseUtil.get_fy(doc.bill_date)

        return BaseUtil.get_dict_for_key("supplier_gstin", data)

    def with_period_filter(self, additional_fields=None, include_not_in_2b=False):
        query = self.get_query(additional_fields)
        periods = BaseUtil._get_periods(self.from_date, self.to_date)

        if self.gst_return == "GSTR 2B":
            condition = self.GSTR2.return_period_2b.isin(periods)

            if include_not_in_2b:
                # linked but in no 2B; an amendment's original may already be in 2B
                condition |= (
                    (IfNull(self.GSTR2.return_period_2b, "") == "")
                    & (self.GSTR2.is_amended == 0)
                    & (IfNull(self.GSTR2.link_name, "") != "")
                    & self.GSTR2.sup_return_period.isin(periods)
                )

            query = query.where(condition)
        else:
            query = query.where(
                (self.GSTR2.return_period_2b.isin(periods))
                | (self.GSTR2.sup_return_period.isin(periods))
                | (self.GSTR2.other_return_period.isin(periods))
            )

        return query

    def get_query(self, additional_fields=None):
        """
        Query without filtering for return period
        """
        fields = self.get_fields(additional_fields)
        query = (
            frappe.qb.from_(self.GSTR2)
            .where(IfNull(self.GSTR2.match_status, "") != "Amended")
            # download-only categories (TDS/TCS) are stored but never reconciled
            .where(self.GSTR2.classification.notin(NON_RECONCILE_CATEGORY))
            .select(*fields, ConstantColumn("GST Inward Supply").as_("doctype"))
        )

        if self.company_gstin == "All":
            if self.company:
                gstin_list = get_gstin_list(self.company)
                query = query.where(self.GSTR2.company_gstin.isin(gstin_list))
            else:
                query = query.where(self.GSTR2.company_gstin.notnull())

        else:
            query = query.where(self.company_gstin == self.GSTR2.company_gstin)

        if self.include_ignored == 0:
            query = query.where(IfNull(self.GSTR2.action, "") != "Ignore")

        return query

    def get_fields(self, additional_fields=None):
        fields = [
            "bill_no",
            "bill_date",
            "name",
            "supplier_gstin",
            "company_gstin",
            "is_reverse_charge",
            "place_of_supply",
        ]

        if additional_fields:
            fields += additional_fields

        fields = [self.GSTR2[field] for field in fields]
        fields += self.get_tax_fields()

        return fields

    def get_tax_fields(self):
        fields = (*GST_TAX_TYPES[:-1], "taxable_value")
        return [
            Case()
            .when(self.GSTR2.doc_type.isin(CREDIT_NOTE_DOC_TYPES), -self.GSTR2[field])
            .else_(self.GSTR2[field])
            .as_(field)
            for field in fields
        ]


class PurchaseInvoice:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)

        self.PI = frappe.qb.DocType("Purchase Invoice")
        self.PI_ITEM = frappe.qb.DocType("Purchase Invoice Item")

    def get_all(self, additional_fields=None, names=None, only_names=False):
        return BaseUtil._get_all(self, self.PI, additional_fields, names, only_names)

    def get_unmatched(self, category, is_return=0):
        gst_category = (
            (
                "Registered Regular",
                "Tax Deductor",
                "Tax Collector",
                "Input Service Distributor",
            )
            if category in ("B2B", "CDNR", "ISD", "ECOM")
            else ("SEZ", "Overseas", "UIN Holders")
        )

        query = (
            self.get_query(is_return=is_return)
            .where(IfNull(self.PI.reconciliation_status, "").notin(("Reconciled", "Match Found")))
            .where(self.PI.posting_date[self.from_date : self.to_date])
            .where(self.PI.gst_category.isin(gst_category))
            .where(self.PI.is_return == is_return)
        )

        data = query.run(as_dict=True)

        for doc in data:
            doc.fy = BaseUtil.get_fy(doc.bill_date or doc.posting_date)

        return data

    def get_query(self, additional_fields=None, is_return=False, ignore_company_gstin=False):
        fields = self.get_fields(additional_fields, is_return)

        query = (
            frappe.qb.from_(self.PI)
            .left_join(self.PI_ITEM)
            .on(self.PI_ITEM.parent == self.PI.name)
            .where(self.PI.docstatus == 1)
            .where(IfNull(self.PI.reconciliation_status, "") != "Not Applicable")
            .where(self.PI.is_out_of_scope_of_gst == 0)
            .where(self.PI_ITEM.parenttype == "Purchase Invoice")
            .where(self.PI_ITEM.gst_treatment.isin(TAXABLE_GST_TREATMENTS))
            .groupby(self.PI.name)
            .select(
                *fields,
                ConstantColumn("Purchase Invoice").as_("doctype"),
            )
        )

        return BaseUtil._apply_filters(self, self.PI, query, ignore_company_gstin)

    def get_fields(self, additional_fields=None, is_return=False):
        tax_fields = [self.query_tax_amount(f"{tax_type}_amount").as_(tax_type) for tax_type in GST_TAX_TYPES]

        fields = [
            "name",
            "supplier_gstin",
            "company_gstin",
            "bill_no",
            "place_of_supply",
            "is_reverse_charge",
            "itc_classification",
            Sum(self.PI_ITEM.taxable_value).as_("taxable_value"),
            *tax_fields,
        ]

        if is_return:
            # return is initiated by the customer. So bill date may not be available or known.
            fields += [self.PI.posting_date.as_("bill_date")]
        else:
            fields += [
                # Default to posting date if bill date is not available.
                Case()
                .when(
                    self.PI.bill_date.isnull(),
                    self.PI.posting_date,
                )
                .else_(self.PI.bill_date)
                .as_("bill_date")
            ]

        if additional_fields:
            fields += additional_fields

        return fields

    def query_tax_amount(self, field):
        return Sum(getattr(self.PI_ITEM, field))

    @staticmethod
    def query_matched_purchase_invoice(from_date=None, to_date=None):
        GSTR2 = frappe.qb.DocType("GST Inward Supply")
        PI = frappe.qb.DocType("Purchase Invoice")

        query = (
            frappe.qb.from_(GSTR2)
            .select("link_name")
            .where(GSTR2.link_doctype == "Purchase Invoice")
            .join(PI)
            .on(PI.name == GSTR2.link_name)
        )

        if from_date and to_date:
            query = query.where(PI.posting_date[from_date:to_date])

        return query


class BillOfEntry:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)

        self.BOE = frappe.qb.DocType("Bill of Entry")
        self.BOE_ITEM = frappe.qb.DocType("Bill of Entry Item")
        self.PI = frappe.qb.DocType("Purchase Invoice")

    def get_all(self, additional_fields=None, names=None, only_names=False):
        return BaseUtil._get_all(self, self.BOE, additional_fields, names, only_names)

    def get_unmatched(self, category):
        gst_category = "SEZ" if category == "IMPGSEZ" else "Overseas"

        query = (
            self.get_query()
            .where(self.PI.gst_category == gst_category)
            .where(IfNull(self.BOE.reconciliation_status, "").notin(("Reconciled", "Match Found")))
            .where(self.BOE.posting_date[self.from_date : self.to_date])
        )

        data = query.run(as_dict=True)

        for doc in data:
            doc.fy = BaseUtil.get_fy(doc.bill_date or doc.posting_date)

        return data

    def get_query(self, additional_fields=None, ignore_company_gstin=False):
        fields = self.get_fields(additional_fields)

        query = (
            frappe.qb.from_(self.BOE)
            .left_join(self.BOE_ITEM)
            .on(self.BOE_ITEM.parent == self.BOE.name)
            .join(self.PI)
            .on(self.BOE_ITEM.purchase_invoice == self.PI.name)
            .where(self.BOE.docstatus == 1)
            .where(IfNull(self.BOE.reconciliation_status, "") != "Not Applicable")
            .where(self.BOE_ITEM.parenttype == "Bill of Entry")
            .where(self.BOE_ITEM.gst_treatment.isin(TAXABLE_GST_TREATMENTS))
            .groupby(self.BOE.name)
            .select(*fields, ConstantColumn("Bill of Entry").as_("doctype"))
        )

        return BaseUtil._apply_filters(self, self.BOE, query, ignore_company_gstin)

    def get_fields(self, additional_fields=None):
        tax_fields = [self.query_tax_amount(f"{tax_type}_amount").as_(tax_type) for tax_type in GST_TAX_TYPES]

        fields = [
            self.BOE.name,
            self.BOE.bill_of_entry_no.as_("bill_no"),
            self.BOE.total_taxable_value.as_("taxable_value"),
            self.BOE.bill_of_entry_date.as_("bill_date"),
            self.BOE.posting_date,
            self.BOE.company_gstin,
            Max(self.PI.supplier).as_("supplier"),
            Max(self.PI.supplier_name).as_("supplier_name"),
            Max(self.PI.is_reverse_charge).as_("is_reverse_charge"),
            *tax_fields,
        ]

        # In IMPGSEZ supplier details are avaialble in 2A
        purchase_fields = ["supplier_gstin", "gst_category", "place_of_supply"]

        for field in purchase_fields:
            fields.append(
                Max(Case().when(self.PI.gst_category == "SEZ", getattr(self.PI, field)).else_(None)).as_(
                    field
                )
            )

        # Add only boe fields
        if additional_fields:
            boe_fields = frappe.db.get_table_columns("Bill of Entry")
            for field in additional_fields:
                if field in boe_fields:
                    fields.append(getattr(self.BOE, field))

        return fields

    def query_tax_amount(self, field):
        return Abs(Sum(getattr(self.BOE_ITEM, field)))

    @staticmethod
    def query_matched_bill_of_entry(from_date=None, to_date=None):
        GSTR2 = frappe.qb.DocType("GST Inward Supply")
        BOE = frappe.qb.DocType("Bill of Entry")

        query = (
            frappe.qb.from_(GSTR2)
            .select("link_name")
            .where(GSTR2.link_doctype == "Bill of Entry")
            .join(BOE)
            .on(BOE.name == GSTR2.link_name)
        )

        if from_date and to_date:
            query = query.where(BOE.posting_date[from_date:to_date])

        return query


class ISDInvoice:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)

        self.ISD = frappe.qb.DocType("ISD Recipient Invoice")
        self.ISD_ITEM = frappe.qb.DocType("ISD Source Item")

    def get_all(self, additional_fields=None, names=None, only_names=False):
        return BaseUtil._get_all(self, self.ISD, additional_fields, names, only_names)

    def get_unmatched(self, is_return=0):
        query = (
            self.get_query()
            .where(self.ISD.posting_date[self.from_date : self.to_date])
            .where(self.ISD.is_credit_note == cint(is_return))
            .where(self.ISD.name.notin(ISDInvoice.query_match_isd_invoices(self.from_date, self.to_date)))
        )

        data = query.run(as_dict=True)

        for doc in data:
            doc.fy = BaseUtil.get_fy(doc.bill_date or doc.posting_date)

        return data

    def get_query(self, additional_fields=None, ignore_company_gstin=False):
        fields = self.get_fields(additional_fields)

        query = (
            frappe.qb.from_(self.ISD)
            .left_join(self.ISD_ITEM)
            .on(
                (self.ISD_ITEM.parent == self.ISD.name)
                & (self.ISD_ITEM.parenttype == "ISD Recipient Invoice")
            )
            .where(self.ISD.docstatus == 1)
            .where(IfNull(self.ISD.reconciliation_status, "") != "Not Applicable")
            .groupby(self.ISD.name)
            .select(*fields, ConstantColumn("ISD Recipient Invoice").as_("doctype"))
        )

        return BaseUtil._apply_filters(self, self.ISD, query, ignore_company_gstin)

    def get_fields(self, additional_fields=None):
        tax_fields = [
            self.query_tax_amount(f"distributed_{tax_type}").as_(tax_type) for tax_type in GST_TAX_TYPES
        ]

        # gstr2a does not provide place of supply for ISD Invoices
        fields = [
            self.ISD.name,
            Case()
            .when(
                IfNull(self.ISD.isd_distribution_invoice_reference, "") != "",
                self.ISD.isd_distribution_invoice_reference,
            )
            .else_(self.ISD.external_isd_invoice_number)
            .as_("bill_no"),
            self.ISD.party_gstin.as_("supplier_gstin"),
            self.ISD.company_gstin,
            self.ISD.posting_date.as_("bill_date"),
            self.ISD.posting_date,
            LiteralValue("NULL").as_("place_of_supply"),
            LiteralValue(0).as_("taxable_value"),
            LiteralValue(0).as_("is_reverse_charge"),
            *tax_fields,
        ]

        # Add only ISD Recipient Invoice fields
        if additional_fields:
            isd_fields = frappe.db.get_table_columns("ISD Recipient Invoice")
            for field in additional_fields:
                if field in isd_fields:
                    fields.append(getattr(self.ISD, field))

        return fields

    def query_tax_amount(self, field):
        return Sum(getattr(self.ISD_ITEM, field))

    @staticmethod
    def query_match_isd_invoices(from_date=None, to_date=None):
        GSTR2 = frappe.qb.DocType("GST Inward Supply")
        ISD = frappe.qb.DocType("ISD Recipient Invoice")

        query = (
            frappe.qb.from_(GSTR2)
            .select("link_name")
            .where(GSTR2.link_doctype == "ISD Recipient Invoice")
            .join(ISD)
            .on(ISD.name == GSTR2.link_name)
        )

        if from_date and to_date:
            query = query.where(ISD.posting_date[from_date:to_date])

        return query


class BaseReconciliation:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)

    def get_all_inward_supply(self, additional_fields=None, names=None, only_names=False):
        return InwardSupply(
            company=self.company,
            company_gstin=self.company_gstin,
            from_date=self.from_date,
            to_date=self.to_date,
            gst_return=self.gst_return,
            include_ignored=self.include_ignored,
        ).get_all(additional_fields, names, only_names)

    def get_unmatched_inward_supply(self, category, amended_category, doc_type=None):
        return InwardSupply(
            company=self.company,
            company_gstin=self.company_gstin,
            from_date=self.from_date,
            to_date=self.to_date,
            gst_return=self.gst_return,
            include_ignored=self.include_ignored,
        ).get_unmatched(category, amended_category, doc_type)

    def query_inward_supply(self, additional_fields=None):
        return InwardSupply(
            company=self.company,
            company_gstin=self.company_gstin,
            include_ignored=self.include_ignored,
        ).get_query(additional_fields)

    def get_all_purchase_invoice(self, additional_fields=None, names=None, only_names=False):
        return PurchaseInvoice(
            company=self.company,
            company_gstin=self.company_gstin,
            from_date=self.from_date,
            to_date=self.to_date,
            include_ignored=self.include_ignored,
        ).get_all(additional_fields, names, only_names)

    @property
    def purchase_from_date(self):
        return get_gst_fy_start(add_years(getdate(self.from_date), -1))

    def get_unmatched_purchase(self, category, is_return=0):
        return PurchaseInvoice(
            company=self.company,
            company_gstin=self.company_gstin,
            from_date=self.purchase_from_date,
            to_date=self.to_date,
            include_ignored=self.include_ignored,
        ).get_unmatched(category, is_return)

    def query_purchase_invoice(self, additional_fields=None):
        return PurchaseInvoice(
            company=self.company,
            company_gstin=self.company_gstin,
            include_ignored=self.include_ignored,
        ).get_query(additional_fields)

    def get_all_bill_of_entry(self, additional_fields=None, names=None, only_names=False):
        return BillOfEntry(
            company=self.company,
            company_gstin=self.company_gstin,
            from_date=self.from_date,
            to_date=self.to_date,
            include_ignored=self.include_ignored,
        ).get_all(additional_fields, names, only_names)

    def get_unmatched_bill_of_entry(self, category):
        return BillOfEntry(
            company=self.company,
            company_gstin=self.company_gstin,
            from_date=self.purchase_from_date,
            to_date=self.to_date,
            include_ignored=self.include_ignored,
        ).get_unmatched(category)

    def query_bill_of_entry(self, additional_fields=None):
        return BillOfEntry(
            company=self.company,
            company_gstin=self.company_gstin,
            include_ignored=self.include_ignored,
        ).get_query(additional_fields)

    def get_all_isd_invoice(self, additional_fields=None, names=None, only_names=False):
        return ISDInvoice(
            company=self.company,
            company_gstin=self.company_gstin,
            from_date=self.from_date,
            to_date=self.to_date,
            include_ignored=self.include_ignored,
        ).get_all(additional_fields, names, only_names)

    def get_unmatched_isd_invoice(self, is_return=0):
        return ISDInvoice(
            company=self.company,
            company_gstin=self.company_gstin,
            from_date=self.purchase_from_date,
            to_date=self.to_date,
            include_ignored=self.include_ignored,
        ).get_unmatched(is_return)

    def query_isd_invoice(self, additional_fields=None):
        return ISDInvoice(
            company=self.company,
            company_gstin=self.company_gstin,
            include_ignored=self.include_ignored,
        ).get_query(additional_fields)

    def get_unmatched_purchase_or_bill_of_entry(self, category, is_return=0):
        """
        Returns dict of unmatched purchase, bill of entry or ISD Recipient Invoice data.
        """
        if category in ISD_CATEGORY:
            data = self.get_unmatched_isd_invoice(is_return) + self.get_unmatched_purchase(
                category, is_return
            )
        elif category in IMPORT_CATEGORY:
            data = self.get_unmatched_bill_of_entry(category)
        else:
            data = self.get_unmatched_purchase(category, is_return)

        return BaseUtil.get_dict_for_key("supplier_gstin", data)


class Reconciler(BaseReconciliation):
    def reconcile(self, category, amended_category):
        """
        Reconcile purchases and inward supplies for given category.
        """
        self.category = category

        for doc_type, is_return in DOC_TYPES_BY_CATEGORY.get(category, ((None, 0),)):
            # GSTIN Level matching
            inward_supplies = self.get_unmatched_inward_supply(category, amended_category, doc_type)
            if not inward_supplies:
                continue

            purchases = self.get_unmatched_purchase_or_bill_of_entry(category, is_return)
            self.reconcile_for_rules(GSTIN_RULES, purchases, inward_supplies)

            # GST is not reported in 2A for IMPG, and for ISD both sides are same-PAN by
            # definition, so PAN matching would only cross-link one ISD registration's credit
            # onto another's
            if category in ("IMPG", *ISD_CATEGORY):
                continue

            # PAN Level matching
            purchases = self.get_pan_level_data(purchases)
            inward_supplies = self.get_pan_level_data(inward_supplies)
            self.reconcile_for_rules(PAN_RULES, purchases, inward_supplies)

    def reconcile_for_rules(self, rules, purchases, inward_supplies):
        if not (purchases and inward_supplies):
            return

        for rule in rules:
            self.reconcile_for_rule(
                purchases,
                inward_supplies,
                rule.get("match_status").value,
                rule.get("rule"),
            )

    def reconcile_for_rule(self, purchases, inward_supplies, match_status, rules):
        """
        Sequentially reconcile invoices as per rules list.
        - Reconciliation only done between invoices of same GSTIN.
        - Where a match is found, update Inward Supply and Purchase Invoice.
        """

        matching_purchases = {}
        inward_supply_map = {}  # Maps inward_supply_name -> purchase_invoice_name

        for supplier_gstin in purchases:
            if not inward_supplies.get(supplier_gstin):
                continue

            for purchase_invoice_name, purchase in purchases[supplier_gstin].copy().items():
                for inward_supply_name, inward_supply in inward_supplies[supplier_gstin].copy().items():
                    # no bill no in this rule, so lean on the dates instead
                    if (
                        Fields.BILL_NO not in rules
                        and self.category != "CDNR"
                        and abs((purchase.bill_date - inward_supply.bill_date).days) > 10
                    ):
                        continue

                    if not self.is_doc_matching(purchase, inward_supply, rules):
                        continue

                    self.update_matching_doc(
                        match_status,
                        purchase.name,
                        inward_supply.name,
                        purchase.doctype,
                    )

                    matching_purchases.setdefault(purchase.doctype, []).append(purchase.name)

                    if purchase.doctype in SUPPORTED_DOCTYPES:
                        inward_supply_map[inward_supply.name] = purchase.name

                    # Remove from current data to ensure matching is done only once.
                    purchases[supplier_gstin].pop(purchase_invoice_name)
                    inward_supplies[supplier_gstin].pop(inward_supply_name)
                    break

        self.update_reconciliation_status(matching_purchases)
        self.update_itc_claim_period(matching_purchases, inward_supply_map)

    def is_doc_matching(self, purchase, inward_supply, rules):
        """
        Returns true if all fields match from purchase and inward supply as per rules.

        param purchase: purchase doc
        param inward_supply: inward supply doc
        param rules: dict of rule against field to match
        """

        for field, rule in rules.items():
            if not self.is_field_matching(purchase, inward_supply, field.value, rule):
                return False

        return True

    def is_field_matching(self, purchase, inward_supply, field, rule):
        """
        Returns true if the field matches from purchase and inward supply as per the rule.

        param purchase: purchase doc
        param inward_supply: inward supply doc
        param field: field to match
        param rule: rule applied to match
        """

        if rule == Rule.EXACT_MATCH:
            # normalize None == ""
            return (purchase.get(field) or "") == (inward_supply.get(field) or "")
        elif rule == Rule.FUZZY_MATCH:
            return self.fuzzy_match(purchase, inward_supply)
        elif rule == Rule.ROUNDING_DIFFERENCE:
            return self.get_amount_difference(purchase, inward_supply, field) <= 1

        frappe.throw(_("Invalid rule {0} for field {1}").format(rule, field))

    def fuzzy_match(self, purchase, inward_supply):
        """
        Returns true if the (cleaned) bill_no approximately match.
        - For a fuzzy match, month of invoice and inward supply should be same.
        - First check for partial ratio, with 100% confidence
        - Next check for approximate match, with 90% confidence
        """
        if not purchase.bill_no or not inward_supply.bill_no:
            return False

        if abs((purchase.bill_date - inward_supply.bill_date).days) > 10:
            return False

        if not purchase._bill_no:
            purchase._bill_no = BaseUtil.get_cleaner_bill_no(purchase.bill_no, purchase.fy)

        if not inward_supply._bill_no:
            inward_supply._bill_no = BaseUtil.get_cleaner_bill_no(inward_supply.bill_no, inward_supply.fy)

        partial_ratio = fuzz.partial_ratio(purchase._bill_no, inward_supply._bill_no)
        if float(partial_ratio) == 100:
            return True

        return float(process.extractOne(purchase._bill_no, [inward_supply._bill_no])[1]) >= 90.0

    def get_amount_difference(self, purchase, inward_supply, field):
        if field == "cess":
            BaseUtil.update_cess_amount(purchase)

        if field == "total_gst":
            BaseUtil.update_total_gst_amount(purchase)
            BaseUtil.update_total_gst_amount(inward_supply)

        return abs(purchase.get(field, 0) - inward_supply.get(field, 0))

    def update_matching_doc(self, match_status, purchase_invoice_name, inward_supply_name, link_doctype):
        """Update matching doc for records."""
        inward_supply_fields = {
            "match_status": match_status,
            "link_doctype": link_doctype,
            "link_name": purchase_invoice_name,
        }

        frappe.db.set_value("GST Inward Supply", inward_supply_name, inward_supply_fields)

    def update_reconciliation_status(self, matching_purchases: dict):
        """
        Update reconciliation status for matched invoices in purchase docs.

        param matching_purchases: dict of doctype and list of matched invoices
        """
        for doctype, doc_names in matching_purchases.items():
            frappe.db.set_value(
                doctype,
                {"name": ("in", doc_names)},
                "reconciliation_status",
                "Match Found",
            )

    def update_itc_claim_period(self, matching_docs: dict, inward_supply_map: dict):
        for doctype, doc_names in matching_docs.items():
            if not doc_names:
                continue

            # Filter inward_supply_map for this doctype
            doc_inward_map = {k: v for k, v in inward_supply_map.items() if v in doc_names}
            if doc_inward_map:
                set_itc_claim_period_on_match(doc_names, doc_inward_map, doctype=doctype)

    def get_pan_level_data(self, data):
        out = {}
        for gstin, invoices in data.items():
            if not gstin:
                continue

            pan = gstin[2:-3]
            out.setdefault(pan, {})
            out[pan].update(invoices)

        return out


class ReconciledData(BaseReconciliation):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.gstin_party_map = frappe._dict()
        self.gstin_map = frappe._dict()
        self.dimension_fields = [*get_accounting_dimensions(), "cost_center", "project"]

    def get_consolidated_data(
        self,
        purchase_names: list | None = None,
        inward_supply_names: list | None = None,
        prefix: str | None = None,
    ):
        data = self.get(purchase_names, inward_supply_names)
        for doc in data:
            purchase = doc.pop("_purchase_invoice", frappe._dict())
            inward_supply = doc.pop("_inward_supply", frappe._dict())

            purchase.bill_date = format_date(purchase.bill_date)
            inward_supply.bill_date = format_date(inward_supply.bill_date)

            doc.update({f"purchase_{key}": value for key, value in purchase.items()})
            doc.update({f"{prefix}_{key}": value for key, value in inward_supply.items()})
            if doc.supplier_gstin:
                doc.pan = doc.supplier_gstin[2:-3]

        return data

    def get_manually_matched_data(self, purchase_name: str | None, inward_supply_name: str | None):
        """
        Get manually matched data for given purchase invoice and inward supply.
        This can be used to show comparison of matched values.
        """
        inward_supply_names = [inward_supply_name] if inward_supply_name else None
        purchase_names = [purchase_name] if purchase_name else None

        inward_supplies = self.get_all_inward_supply(names=inward_supply_names, only_names=True)
        purchases = self.get_all_purchase_invoice_and_bill_of_entry("", purchase_names, only_names=True)

        reconciliation_data = [
            frappe._dict(
                {
                    "_inward_supply": (inward_supplies[0] if inward_supplies else frappe._dict()),
                    "_purchase_invoice": purchases.get(purchase_name, frappe._dict()),
                }
            )
        ]
        self.process_data(reconciliation_data, retain_doc=True)
        return reconciliation_data[0]

    def get(self, purchase_names: list | None = None, inward_supply_names: list | None = None):
        """
        Get Reconciliation data based on standard filters
        Returns
            - Inward Supply: for the return month as per 2A and 2B
            - Purchase Invoice: All invoices matching with inward supply (irrespective of purchase period choosen)
                Unmatched Purchase Invoice for the period choosen

        """

        retain_doc = only_names = False
        if inward_supply_names or purchase_names:
            retain_doc = only_names = True

        inward_supplies = self.get_all_inward_supply(names=inward_supply_names, only_names=only_names)
        purchases_and_bill_of_entry = self.get_all_purchase_invoice_and_bill_of_entry(
            inward_supplies, purchase_names, only_names
        )

        reconciliation_data = []
        for doc in inward_supplies:
            purchase = purchases_and_bill_of_entry.pop(doc.link_name, frappe._dict())

            # not in 2B and its purchase is not loaded, as when cancelled or ignored
            if doc.is_not_in_2b and not purchase:
                continue

            reconciliation_data.append(frappe._dict({"_inward_supply": doc, "_purchase_invoice": purchase}))

        for doc in purchases_and_bill_of_entry.values():
            reconciliation_data.append(frappe._dict({"_purchase_invoice": doc}))

        self.process_data(reconciliation_data, retain_doc=retain_doc)

        return reconciliation_data

    def get_all_inward_supply(self, additional_fields=None, names=None, only_names=False):
        inward_supply_fields = [
            "supplier_name",
            "company_gstin",
            "classification",
            "doc_type",
            "match_status",
            "action",
            "link_doctype",
            "link_name",
            "is_supplier_return_filed",
            "gstr_1_filled",
            "gstr_3b_filled",
            "itc_availability",
            "reason_itc_unavailability",
            "irn_source",
            "irn_number",
            "irn_gen_date",
            "return_period_2b",
        ]

        inward_supplies = super().get_all_inward_supply(inward_supply_fields, names, only_names) or []

        if self.gst_return == "GSTR 2B":
            for doc in inward_supplies:
                doc.is_not_in_2b = not doc.return_period_2b

        return inward_supplies

    def get_all_purchase_invoice_and_bill_of_entry(self, inward_supplies, purchase_names, only_names=False):
        purchase_fields = [
            "supplier",
            "supplier_name",
            "company_gstin",
            "is_return",
            "gst_category",
            "reconciliation_status",
            "itc_claim_period",
            *self.dimension_fields,
        ]

        boe_names = purchase_names
        isd_names = purchase_names

        if not only_names:
            purchase_names = set()
            boe_names = set()
            isd_names = set()
            for doc in inward_supplies:
                if doc.link_doctype == "Purchase Invoice":
                    purchase_names.add(doc.link_name)

                elif doc.link_doctype == "Bill of Entry":
                    boe_names.add(doc.link_name)

                elif doc.link_doctype == "ISD Recipient Invoice":
                    isd_names.add(doc.link_name)

        purchases = super().get_all_purchase_invoice(purchase_fields, purchase_names, only_names) or []

        bill_of_entries = super().get_all_bill_of_entry(purchase_fields, boe_names, only_names) or []

        isd_invoices = super().get_all_isd_invoice(purchase_fields, isd_names, only_names) or []

        if not purchases and not bill_of_entries and not isd_invoices:
            return {}

        purchases.extend(bill_of_entries)
        purchases.extend(isd_invoices)

        return {doc.name: doc for doc in purchases}

    def process_data(self, reconciliation_data: list, retain_doc: bool = False):
        """
        Process reconciliation data to add additional fields or update differences.
        Cases:
            - Missing in Purchase Invoice
            - Missing in Inward Supply
            - Update differences

        params:
            - reconciliation_data: list of reconciliation data
            Format:
                [
                    {
                        "_purchase_invoice": purchase invoice doc,
                        "_inward_supply": inward supply doc,
                    },
                    ...
                ]

            - retain_doc: retain vs pop doc from reconciliation data

        """
        default_dict = {
            "supplier": "",
            "supplier_name": "",
            "supplier_gstin": "",
            "purchase_company_gstin": "",
            "inward_supply_company_gstin": "",
            "bill_no": "",
            "bill_date": "",
            "match_status": "",
            "purchase_invoice_name": "",
            "inward_supply_name": "",
            "taxable_value_difference": "",
            "tax_difference": "",
            "differences": "",
            "action": "",
            "classification": "",
            "is_reverse_charge": "",
            "is_supplier_return_filed": "",
            "gstr_1_filled": "",
            "gstr_3b_filled": "",
            "itc_availability": "",
            "reason_itc_unavailability": "",
            "return_period_2b": "",
            "itc_claim_period": "",
            "irn_source": "",
            "irn_number": "",
            "irn_gen_date": "",
            "gstin_status": "",
            "gstin_cancelled_date": "",
        }

        self.gstin_map = self.get_gstin_status_map(reconciliation_data)

        for data in reconciliation_data:
            data.update(default_dict)
            method = data.get if retain_doc else data.pop

            purchase = method("_purchase_invoice", frappe._dict())
            inward_supply = method("_inward_supply", frappe._dict())

            self.update_fields(data, purchase, inward_supply)
            self.update_amount_difference(data, purchase, inward_supply)
            self.update_differences(data, purchase, inward_supply)

            # after update_differences, which skips rows that are not matched
            if inward_supply.get("is_not_in_2b"):
                data.match_status = MatchStatus.NOT_IN_2B.value

            if retain_doc and purchase:
                BaseUtil.update_cess_amount(purchase)

        # IMS and 2A rows carry no name; another 2B row for the GSTIN may
        unknown_rows = [
            data for data in reconciliation_data if data.supplier_name == "Unknown" and data.supplier_gstin
        ]
        if unknown_rows:
            names = self.get_inward_supply_names({data.supplier_gstin for data in unknown_rows})
            for data in unknown_rows:
                if name := names.get(data.supplier_gstin):
                    data.supplier_name = name

    def update_fields(self, data, purchase, inward_supply):
        # Update accounting dimension fields
        for dimension in self.dimension_fields:
            data[dimension] = purchase.get(dimension) or ""

        for field in (
            "supplier_gstin",
            "bill_no",
            "bill_date",
            "is_reverse_charge",
        ):
            data[field] = purchase.get(field) or inward_supply.get(field)

        party = purchase or self.guess_supplier(data.supplier_gstin)
        gstin_info = self.gstin_map.get(data.supplier_gstin, frappe._dict())

        supplier_name = (
            party.get("supplier_name") or inward_supply.get("supplier_name") or get_gstin_name(gstin_info)
        )

        data.update(
            {
                "supplier": party.get("supplier") or "",
                "supplier_name": supplier_name or "Unknown",
                "supplier_gstin": data.supplier_gstin or supplier_name or "",
                "purchase_company_gstin": purchase.get("company_gstin") or "",
                "inward_supply_company_gstin": inward_supply.get("company_gstin") or "",
                "purchase_doctype": purchase.get("doctype"),
                "purchase_invoice_name": purchase.get("name"),
                "inward_supply_name": inward_supply.get("name"),
                "match_status": inward_supply.get("match_status"),
                "action": inward_supply.get("action"),
                "classification": inward_supply.get("classification") or self.guess_classification(purchase),
                "is_supplier_return_filed": inward_supply.is_supplier_return_filed,
                "gstr_1_filled": inward_supply.get("gstr_1_filled"),
                "gstr_3b_filled": inward_supply.get("gstr_3b_filled"),
                "itc_availability": inward_supply.get("itc_availability"),
                "reason_itc_unavailability": inward_supply.get("reason_itc_unavailability"),
                "return_period_2b": inward_supply.get("return_period_2b"),
                "itc_claim_period": purchase.get("itc_claim_period"),
                "irn_source": inward_supply.get("irn_source"),
                "irn_number": inward_supply.get("irn_number"),
                "irn_gen_date": format_date(inward_supply.get("irn_gen_date")),
                "gstin_status": gstin_info.get("status") or "",
                "gstin_cancelled_date": gstin_info.get("cancelled_date") or "",
            }
        )

        # supplier reported it, not in books
        if not purchase:
            data.match_status = MatchStatus.ONLY_IN_2A_2B.value

        # booked, supplier has not reported it
        elif not inward_supply:
            data.match_status = MatchStatus.ONLY_IN_BOOKS.value
            data.action = "Ignore" if purchase.get("reconciliation_status") == "Ignored" else "No Action"

    def get_gstin_status_map(self, reconciliation_data):
        supplier_gstins = {
            doc.get("_purchase_invoice", frappe._dict()).get("supplier_gstin")
            or doc.get("_inward_supply", frappe._dict()).get("supplier_gstin")
            for doc in reconciliation_data
        } - {None, ""}

        if not supplier_gstins:
            return frappe._dict()

        records = frappe.get_all(
            "GSTIN",
            filters={"name": ("in", list(supplier_gstins))},
            fields=["name", "status", "cancelled_date", "legal_name", "trade_name"],
        )
        return frappe._dict({r.name: r for r in records})

    def get_inward_supply_names(self, gstins):
        """2B name on each GSTIN's latest invoice, from any company's inward supplies."""
        GIS = frappe.qb.DocType("GST Inward Supply")
        named = (
            frappe.qb.from_(GIS)
            .select(GIS.supplier_gstin, GIS.supplier_name)
            .where(GIS.supplier_gstin.isin(gstins))
            .where(IfNull(GIS.supplier_name, "") != "")
            .groupby(GIS.supplier_gstin, GIS.supplier_name)
            .orderby(Max(GIS.bill_date))
            .run(as_dict=True)
        )
        # earliest invoice first, so the latest invoice's name is written last
        return frappe._dict({row.supplier_gstin: row.supplier_name for row in named})

    def update_amount_difference(self, data, purchase, inward_supply):
        data.taxable_value_difference = rounded(
            inward_supply.get("taxable_value", 0) - purchase.get("taxable_value", 0),
            2,
        )

        data.tax_difference = rounded(
            BaseUtil.get_total_tax(inward_supply) - BaseUtil.get_total_tax(purchase),
            2,
        )

    def update_differences(self, data, purchase, inward_supply):
        if not (self.is_exact_or_suggested_match(data) or self.is_mismatch_or_manual_match(data)):
            return

        differences = []

        if not self.is_mismatch_or_manual_match(data) and self.has_rounding_difference(data):
            differences.append("Rounding Difference")

        for field in Fields:
            if purchase.get(field.value) != inward_supply.get(field.value):
                differences.append(field.name)

        data.differences = ", ".join(differences)

    def guess_supplier(self, gstin):
        """Supplier behind a GSTIN, for invoices that are not booked in the system."""
        if gstin not in self.gstin_party_map:
            supplier = get_party_for_gstin(gstin)
            self.gstin_party_map[gstin] = frappe._dict(
                supplier=supplier,
                supplier_name=supplier and frappe.db.get_value("Supplier", supplier, "supplier_name"),
            )

        return self.gstin_party_map[gstin]

    @staticmethod
    def guess_classification(doc):
        GST_CATEGORIES = {
            "Registered Regular": "B2B",
            "SEZ": "IMPGSEZ",
            "Overseas": "IMPG",
            "UIN Holders": "B2B",
            "Tax Deductor": "B2B",
            "Tax Collector": "B2B",
            "Input Service Distributor": "B2B",
        }

        classification = GST_CATEGORIES.get(doc.gst_category)
        if doc.is_return and classification == "B2B":
            classification = "CDNR"

        if not classification and doc.get("doctype") == "Bill of Entry":
            classification = "IMPG"

        if not classification and doc.get("doctype") == "ISD Recipient Invoice":
            classification = "ISD"

        if doc.itc_classification == "Input Service Distributor":
            classification = "ISD"

        return classification

    @staticmethod
    def is_exact_or_suggested_match(data):
        return data.match_status in (
            MatchStatus.EXACT_MATCH.value,
            MatchStatus.SUGGESTED_MATCH.value,
        )

    @staticmethod
    def is_mismatch_or_manual_match(data):
        return data.match_status in (
            MatchStatus.MISMATCH.value,
            MatchStatus.MANUAL_MATCH.value,
        )

    @staticmethod
    def has_rounding_difference(data):
        return abs(data.taxable_value_difference) > 0.01 or abs(data.tax_difference) > 0.01


class BaseUtil:
    @staticmethod
    def get_fy(date):
        if not date:
            return

        # Standard for India as per GST
        if date.month < 4:
            return f"{date.year - 1}-{date.year}"

        return f"{date.year}-{date.year + 1}"

    @staticmethod
    def get_cleaner_bill_no(bill_no, fy):
        """
        - Attempts to return bill number without financial year.
        - Removes trailing zeros from bill number.
        """

        fy = fy.split("-")
        replace_list = [
            f"{fy[0]}-{fy[1]}",
            f"{fy[0]}/{fy[1]}",
            f"{fy[0]}{fy[1]}",
            f"{fy[0]}-{fy[1][2:]}",
            f"{fy[0]}/{fy[1][2:]}",
            f"{fy[0]}{fy[1][2:]}",
            f"{fy[0][2:]}-{fy[1][2:]}",
            f"{fy[0][2:]}/{fy[1][2:]}",
            f"{fy[0][2:]}{fy[1][2:]}",
            "/",  # these are only special characters allowed in invoice
            "-",
        ]

        inv = bill_no
        for replace in replace_list:
            inv = inv.replace(replace, " ")
        inv = " ".join(inv.split()).lstrip("0")
        return inv

    @staticmethod
    def get_dict_for_key(key, args_list):
        new_dict = frappe._dict()
        for data in args_list:
            new_dict.setdefault(data[key], {})[data.name] = data

        return new_dict

    @staticmethod
    def get_total_tax(doc):
        total_tax = 0

        for tax in GST_TAX_TYPES:
            total_tax += doc.get(tax, 0)

        return total_tax

    @staticmethod
    def update_cess_amount(doc):
        if doc.get("cess_non_advol"):
            doc.cess = doc.get("cess", 0) + doc.get("cess_non_advol", 0)
            doc.cess_non_advol = 0

    @staticmethod
    def update_total_gst_amount(doc):
        if not doc.get("total_gst"):
            doc.total_gst = doc.cgst + doc.sgst + doc.igst

    @staticmethod
    def get_periods(date_range, return_type: ReturnType, company_gstin=None, reversed_order=False):
        """Returns a list of month (formatted as `MMYYYY`) in a fiscal year"""
        if not date_range:
            return []

        date_range = (getdate(date_range[0]), getdate(date_range[1]))
        end_date = min(date_range[1], BaseUtil._getdate(return_type))

        if get_first_day(date_range[0]) > end_date:
            return []

        # latest to oldest
        periods = tuple(
            BaseUtil._reversed(
                BaseUtil._get_periods(date_range[0], end_date),
                reversed_order,
            )
        )

        # Filter periods based on Filing Preference
        return BaseUtil.get_filtered_periods(return_type, periods, company_gstin)

    @staticmethod
    def _get_all(doc, doctype, additional_fields=None, names=None, only_names=False):
        if only_names and not names:
            return

        query = doc.get_query(additional_fields, ignore_company_gstin=True)

        if only_names:
            return query.where(doctype.name.isin(names)).run(as_dict=True)

        match_found = ("Reconciled", "Match Found")
        criterion = (
            BaseUtil.get_company_gstin_criterion(doctype, doc.company_gstin)
            & (doctype.posting_date[doc.from_date : doc.to_date])
            & (IfNull(doctype.reconciliation_status, "").notin(match_found))
        )

        if names:
            criterion |= doctype.name.isin(names)

        return query.where(criterion).run(as_dict=True)

    @staticmethod
    def _apply_filters(doc, doctype, query, ignore_company_gstin=False):
        if doc.company:
            query = query.where(doc.company == doctype.company)

        if doc.include_ignored == 0:
            query = query.where(IfNull(doctype.reconciliation_status, "") != "Ignored")

        if ignore_company_gstin:
            return query

        return query.where(BaseUtil.get_company_gstin_criterion(doctype, doc.company_gstin))

    @staticmethod
    def get_company_gstin_criterion(doctype, company_gstin):
        if company_gstin == "All":
            return IfNull(doctype.company_gstin, "") != ""

        return doctype.company_gstin == company_gstin

    @staticmethod
    def _get_periods(start_date, end_date):
        """Returns a list of month (formatted as `MMYYYY`) in given date range"""
        return get_periods_between_dates(start_date, end_date)

    @staticmethod
    def _reversed(lst, reverse):
        if reverse:
            return reversed(lst)
        return lst

    @staticmethod
    def _getdate(return_type):
        GSTR2B_GEN_DATE = 14
        if return_type == ReturnType.GSTR2B:
            if getdate().day >= GSTR2B_GEN_DATE:
                return add_months(getdate(), -1)
            else:
                return add_months(getdate(), -2)

        return getdate()

    @staticmethod
    def get_filtered_periods(return_type, periods, company_gstin=None):
        if return_type == ReturnType.GSTR2A:
            return periods

        gst_return_logs = frappe._dict(
            frappe.get_all(
                "GST Return Log",
                filters={
                    "return_type": "GSTR3B",
                    "return_period": ["in", periods],
                    "gstin": ["in", company_gstin],
                },
                fields=["return_period", "filing_preference"],
                as_list=True,
            )
        )

        if not gst_return_logs:
            return periods

        applicable_periods = []
        for return_period, filing_preference in gst_return_logs.items():
            month = cint(return_period[:2])

            # For Quarterly filing, only last month of quarter is applicable
            if filing_preference == "Quarterly":
                if month % 3 == 0:
                    applicable_periods.append(return_period)

            else:
                applicable_periods.append(return_period)

        return applicable_periods
