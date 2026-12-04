from collections import defaultdict

import frappe
from frappe import _
from frappe.query_builder.functions import IfNull
from frappe.utils import flt, formatdate, get_link_to_form

from india_compliance.gst_india.constants import GST_TAX_TYPES, ITC_VOUCHER_TYPES
from india_compliance.gst_india.overrides.transaction import (
    is_indian_registered_company,
)
from india_compliance.gst_india.utils import get_gst_account_gst_tax_type_map, get_gstin_list
from india_compliance.gst_india.utils.itc_claim import _is_gstr3b_filed, format_period

REVERSAL_VOUCHER_TYPE, RECLAIM_VOUCHER_TYPE = ITC_VOUCHER_TYPES
RECLAIMABLE_REVERSAL_TYPE = "Others"
RECLAIMABLE_REVERSAL = "Reclaimable Reversal"
ITC_TOTAL_KEYS = (REVERSAL_VOUCHER_TYPE, RECLAIM_VOUCHER_TYPE, RECLAIMABLE_REVERSAL)


def is_link_used_as_reference_only(doc, row):
    return (
        doc.voucher_type in ITC_VOUCHER_TYPES
        and row.reference_type == "Purchase Invoice"
        and not row.party_type
        and is_indian_registered_company(doc)
    )


def set_gst_tax_type(doc, method=None):
    if not doc.accounts:
        return

    gst_tax_account_map = get_gst_account_gst_tax_type_map()
    if not gst_tax_account_map:
        return

    for tax in doc.accounts:
        # Setting as None if not GST Account
        tax.gst_tax_type = gst_tax_account_map.get(tax.account)


def validate(doc, method=None):
    if not is_indian_registered_company(doc):
        return

    set_gst_tax_type(doc)

    if not doc.company_gstin and has_gst_accounts(doc):
        set_or_validate_company_gstin(doc)

    validate_invoices_linked_for_itc(doc)


def before_cancel(doc, method=None):
    if doc.voucher_type not in ITC_VOUCHER_TYPES:
        return

    if _is_gstr3b_filed(doc.company_gstin, format_period(doc.posting_date)):
        frappe.throw(
            _("GSTR-3B for the month of {0} is filed, so {1} cannot be cancelled").format(
                frappe.bold(formatdate(doc.posting_date, "MMM YYYY")), doc.name
            ),
            title=_("GSTR-3B Filed"),
        )

    invoice_names = list(
        {row.reference_name for row in doc.accounts if is_link_used_as_reference_only(doc, row)}
    )
    if not invoice_names:
        return

    frappe.qb.get_query(
        "Purchase Invoice", filters={"name": ("in", invoice_names)}, for_update=True, order_by="name asc"
    ).run()

    totals = get_linked_itc_totals(doc, [], invoice_names)
    if doc.voucher_type == REVERSAL_VOUCHER_TYPE:
        validate_reclaimed_within_reversed_itc(totals)
    else:
        validate_reversed_within_eligible_itc(totals, invoice_names)


def set_or_validate_company_gstin(doc):
    gstin_list = get_gstin_list(doc.company)

    if len(gstin_list) == 1:
        doc.company_gstin = gstin_list[0]
    else:
        frappe.throw(_("Company GSTIN is mandatory if any GST account is present."))


def has_gst_accounts(doc):
    return any(row.gst_tax_type for row in doc.accounts)


def validate_invoices_linked_for_itc(doc):
    invoice_link_rows = [row for row in doc.accounts if is_link_used_as_reference_only(doc, row)]
    if not invoice_link_rows:
        return

    linked_invoices = {
        invoice.name: invoice
        for invoice in frappe.qb.get_query(
            "Purchase Invoice",
            filters={"name": ("in", list({row.reference_name for row in invoice_link_rows}))},
            fields=["name", "docstatus", "company", "company_gstin", "is_return"],
            for_update=True,
            order_by="name asc",
        ).run(as_dict=True)
    }

    for row in invoice_link_rows:
        invoice = linked_invoices.get(row.reference_name)
        if not invoice or invoice.docstatus != 1:
            frappe.throw(
                _("Row #{0}: Purchase Invoice {1} is not submitted").format(row.idx, row.reference_name)
            )

        if invoice.is_return:
            frappe.throw(
                _("Row #{0}: Purchase Invoice {1} is a return and cannot be linked").format(
                    row.idx, row.reference_name
                )
            )

        if invoice.company != doc.company:
            frappe.throw(
                _("Row #{0}: Purchase Invoice {1} belongs to Company {2}").format(
                    row.idx, row.reference_name, invoice.company
                )
            )

        if invoice.company_gstin != doc.company_gstin:
            frappe.throw(
                _("Row #{0}: Purchase Invoice {1} belongs to Company GSTIN {2}").format(
                    row.idx, row.reference_name, invoice.company_gstin
                )
            )

    validate_itc_limits(doc, invoice_link_rows, list(linked_invoices))


def prevent_cancel_of_invoice_linked_in_itc_entry(doc, method=None):
    journal_entry = frappe.qb.DocType("Journal Entry")
    journal_entry_account = frappe.qb.DocType("Journal Entry Account")

    linked_itc_entries = (
        frappe.qb.from_(journal_entry_account)
        .join(journal_entry)
        .on(journal_entry.name == journal_entry_account.parent)
        .select(journal_entry.name)
        .distinct()
        .where(journal_entry.docstatus == 1)
        .where(journal_entry.voucher_type.isin(ITC_VOUCHER_TYPES))
        .where(journal_entry_account.reference_type == doc.doctype)
        .where(journal_entry_account.reference_name == doc.name)
        .where(IfNull(journal_entry_account.party_type, "") == "")
        .run(pluck=True)
    )

    if linked_itc_entries:
        frappe.throw(
            _("Cancel ITC Journal Entry {0} before cancelling {1}").format(
                ", ".join(linked_itc_entries), doc.name
            ),
            title=_("Linked ITC Journal Entry"),
        )


def validate_itc_limits(doc, rows, invoice_names):
    totals = get_linked_itc_totals(doc, rows, invoice_names)
    validate_reversed_within_eligible_itc(totals, invoice_names)
    validate_reclaimed_within_reversed_itc(totals)


def get_linked_itc_totals(doc, rows, invoice_names):
    from india_compliance.gst_india.doctype.itc_reversal_and_reclaim.itc_reversal_and_reclaim import (
        get_itc_entries,
    )

    totals = defaultdict(lambda: dict.fromkeys(ITC_TOTAL_KEYS, 0))

    def add(invoice, row, voucher_type, reversal_type):
        amounts = totals[(invoice, row.gst_tax_type)]
        amount = get_itc_amount(row, voucher_type)
        amounts[voucher_type] += amount
        if voucher_type == REVERSAL_VOUCHER_TYPE and reversal_type == RECLAIMABLE_REVERSAL_TYPE:
            amounts[RECLAIMABLE_REVERSAL] += amount

    for invoice, entries in get_itc_entries(invoice_names).items():
        for entry in entries:
            if entry.parent != doc.name:
                add(invoice, entry, entry.voucher_type, entry.ineligibility_reason)

    for row in rows:
        if row.gst_tax_type in GST_TAX_TYPES:
            add(row.reference_name, row, doc.voucher_type, doc.ineligibility_reason)

    return totals


def validate_reversed_within_eligible_itc(totals, invoice_names):
    from india_compliance.gst_india.doctype.itc_reversal_and_reclaim.itc_reversal_and_reclaim import (
        get_eligible_itc,
    )

    eligible_itc = get_eligible_itc(invoice_names)
    for (invoice, tax_type), amounts in totals.items():
        net_reversed = amounts[REVERSAL_VOUCHER_TYPE] - amounts[RECLAIM_VOUCHER_TYPE]
        if flt(net_reversed - eligible_itc[invoice][tax_type], 2) > 0:
            frappe.throw(
                _("ITC reversed for {0} ({1}) cannot be more than its eligible ITC").format(
                    get_link_to_form("Purchase Invoice", invoice), tax_type.upper()
                )
            )


def validate_reclaimed_within_reversed_itc(totals):
    for (invoice, tax_type), amounts in totals.items():
        if flt(amounts[RECLAIM_VOUCHER_TYPE] - amounts[RECLAIMABLE_REVERSAL], 2) > 0:
            frappe.throw(
                _("ITC reclaimed for {0} ({1}) cannot be more than the ITC reversed").format(
                    get_link_to_form("Purchase Invoice", invoice), tax_type.upper()
                )
            )


def get_itc_amount(row, voucher_type):
    amount = flt(row.credit) - flt(row.debit)
    return amount if voucher_type == REVERSAL_VOUCHER_TYPE else -amount
