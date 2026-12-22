from collections import defaultdict

import frappe
from frappe.query_builder.functions import IfNull, Sum
from frappe.utils import add_days, flt, getdate

from india_compliance.gst_india.constants import GST_TAX_TYPES, ITC_VOUCHER_TYPES
from india_compliance.gst_india.utils.itc_claim import ITC_CLAIM_PERIOD_DEFERRED, compare_periods

PAYMENT_DAYS = 180
IMPORT_CLASSIFICATIONS = ("Import Of Goods", "Import Of Service")
POS_RESTRICTED = "ITC restricted due to PoS rules"
CLAIM_PERIOD_BASIS = "ITC Claim Period"
POSTING_DATE_BASIS = "Posting Date"
PERIOD_BASES = (CLAIM_PERIOD_BASIS, POSTING_DATE_BASIS)


def get_invoices(report, invoice_names=None, for_update=False):
    pi = frappe.qb.DocType("Purchase Invoice")
    taxes = frappe.qb.DocType("Purchase Taxes and Charges")
    invoice_date = IfNull(pi.bill_date, pi.posting_date)
    tds_amount = (
        frappe.qb.from_(taxes)
        .select(Sum(taxes.base_tax_amount_after_discount_amount))
        .where(taxes.parenttype == "Purchase Invoice")
        .where(taxes.parent == pi.name)
        .where(taxes.is_tax_withholding_account == 1)
        .where(taxes.add_deduct_tax == "Deduct")
    )

    query = (
        frappe.qb.from_(pi)
        .select(
            pi.name,
            pi.supplier,
            pi.supplier_gstin,
            pi.bill_no,
            invoice_date.as_("invoice_date"),
            pi.posting_date,
            pi.itc_claim_period,
            pi.ignore_for_itc_reversal,
            pi.base_grand_total,
            pi.base_rounded_total,
            pi.base_rounding_adjustment,
            tds_amount.as_("tds_amount"),
        )
        .where(pi.docstatus == 1)
        .where(pi.company == report.company)
        .where(pi.company_gstin == report.company_gstin)
        .where(pi.is_return == 0)
        .where(pi.is_opening != "Yes")
        .where(pi.is_reverse_charge == 0)
        .where(IfNull(pi.itc_classification, "").notin(IMPORT_CLASSIFICATIONS))
        .where(IfNull(pi.ineligibility_reason, "") != POS_RESTRICTED)
        .where(IfNull(pi.supplier_gstin, "").not_like(f"__{report.company_gstin[2:12]}%"))
    )

    if report.invoice_dates:
        query = query.where(invoice_date.between(*report.invoice_dates))
    else:
        query = query.where(invoice_date <= add_days(report.month_end, -(PAYMENT_DAYS + 1)))

    if invoice_names is not None:
        query = query.where(pi.name.isin(invoice_names))

    if for_update:
        query = query.for_update()

    invoices = query.run(as_dict=True)
    for invoice in invoices:
        invoice.period_bases = []
        if invoice.itc_claim_period not in (None, "", ITC_CLAIM_PERIOD_DEFERRED) and (
            compare_periods(invoice.itc_claim_period, report.return_period) <= 0
        ):
            invoice.period_bases.append(CLAIM_PERIOD_BASIS)

        if getdate(invoice.posting_date) <= report.month_end:
            invoice.period_bases.append(POSTING_DATE_BASIS)

    return [invoice for invoice in invoices if invoice.period_bases]


def get_eligible_itc(names):
    item = frappe.qb.DocType("Purchase Invoice Item")
    rows = (
        frappe.qb.from_(item)
        .select(item.parent, *(item[f"{tax_type}_amount"] for tax_type in GST_TAX_TYPES))
        .where(item.parent.isin(names))
        .where(item.parenttype == "Purchase Invoice")
        .where(item.is_ineligible_for_itc == 0)
        .run(as_dict=True)
    )

    eligible_itc = defaultdict(lambda: dict.fromkeys(GST_TAX_TYPES, 0))
    for row in rows:
        for tax_type in GST_TAX_TYPES:
            eligible_itc[row.parent][tax_type] += flt(row[f"{tax_type}_amount"])

    return eligible_itc


def get_payments(names):
    ple = frappe.qb.DocType("Payment Ledger Entry")
    rows = (
        frappe.qb.from_(ple)
        .select(ple.against_voucher_no, ple.voucher_no, ple.posting_date, ple.amount)
        .where(ple.against_voucher_type == "Purchase Invoice")
        .where(ple.against_voucher_no.isin(names))
        .where(ple.delinked == 0)
        .run(as_dict=True)
    )

    payments = defaultdict(list)
    for row in rows:
        payments[row.against_voucher_no].append(row)

    return payments


def get_itc_entries(names, for_update=False):
    je = frappe.qb.DocType("Journal Entry")
    jea = frappe.qb.DocType("Journal Entry Account")
    query = (
        frappe.qb.from_(jea)
        .join(je)
        .on(je.name == jea.parent)
        .select(
            jea.parent,
            jea.reference_name,
            je.voucher_type,
            je.ineligibility_reason,
            je.posting_date,
            jea.gst_tax_type,
            jea.debit,
            jea.credit,
        )
        .where(je.docstatus == 1)
        .where(je.voucher_type.isin(ITC_VOUCHER_TYPES))
        .where(jea.reference_type == "Purchase Invoice")
        .where(jea.reference_name.isin(names))
        .where(IfNull(jea.gst_tax_type, "").isin(GST_TAX_TYPES))
    )
    if for_update:
        query = query.for_update()

    itc_entries = defaultdict(list)
    for row in query.run(as_dict=True):
        itc_entries[row.reference_name].append(row)

    return itc_entries
