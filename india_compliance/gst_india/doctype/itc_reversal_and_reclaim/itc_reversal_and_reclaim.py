from collections import defaultdict

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.query_builder.functions import IfNull, Sum
from frappe.utils import add_days, flt, get_last_day, getdate, now_datetime, today
from frappe.utils.background_jobs import is_job_enqueued

from india_compliance.gst_india.constants import GST_TAX_TYPES
from india_compliance.gst_india.doctype.gst_return_log.gst_return_log import (
    get_compressed_data,
    get_decompressed_data,
)
from india_compliance.gst_india.overrides.journal_entry import (
    ITC_VOUCHER_TYPES,
    RECLAIM_VOUCHER_TYPE,
    RECLAIMABLE_REVERSAL_TYPE,
    REVERSAL_VOUCHER_TYPE,
    get_itc_amount,
)
from india_compliance.gst_india.utils import (
    MONTHS,
    get_all_gst_accounts,
    get_gst_accounts_by_type,
    get_gstin_list,
    get_period,
    validate_company_access,
)
from india_compliance.gst_india.utils.itc_claim import ITC_CLAIM_PERIOD_DEFERRED, compare_periods
from india_compliance.utils.change_log_utils import update_docs

DOCTYPE = "ITC Reversal and Reclaim"
GENERATED_EVENT = "itc_reversal_and_reclaim_generated"
PAYMENT_DAYS = 180
IMPORT_CLASSIFICATIONS = ("Import Of Goods", "Import Of Service")
POS_RESTRICTED = "ITC restricted due to PoS rules"
CLAIM_PERIOD_BASIS = "ITC Claim Period"

REVERSAL_REQUIRED = "Reversal Required"
ALREADY_REVERSED = "Already Reversed"
RECLAIM_AVAILABLE = "Reclaim Available"
ALREADY_RECLAIMED = "Already Reclaimed"
CATEGORIES = (
    REVERSAL_REQUIRED,
    ALREADY_REVERSED,
    RECLAIM_AVAILABLE,
    ALREADY_RECLAIMED,
)
ACTIONS = {
    REVERSAL_REQUIRED: (REVERSAL_VOUCHER_TYPE, "credit_in_account_currency"),
    RECLAIM_AVAILABLE: (RECLAIM_VOUCHER_TYPE, "debit_in_account_currency"),
}


class ITCReversalandReclaim(Document):
    pass


@frappe.whitelist()
def get_report(company: str, company_gstin: str, month: str, year: str) -> dict:
    frappe.has_permission(DOCTYPE, "read", throw=True)
    report = get_report_context(company, company_gstin, month, year)
    result = {"filing_status": report.filing_status}

    if is_job_enqueued(report.job_id):
        result["generation_status"] = "In Process"
    elif file := get_report_file(report):
        result["data"] = get_decompressed_data(file.get_content(encodings=[]))

    return result


@frappe.whitelist()
def generate_report(company: str, company_gstin: str, month: str, year: str) -> None:
    frappe.has_permission(DOCTYPE, "write", throw=True)
    enqueue_generation(get_report_context(company, company_gstin, month, year))


def enqueue_generation(report):
    frappe.enqueue(
        generate,
        queue="long",
        job_id=report.job_id,
        deduplicate=True,
        enqueue_after_commit=True,
        report=report,
    )


def generate(report):
    filters = {"company_gstin": report.company_gstin, "month": report.month, "year": report.year}

    try:
        rows = get_invoice_rows(report)
        save_data(
            report,
            {
                "rows": rows,
                "summary": get_summary(rows),
                "as_on": report.month_end,
                "generated_on": now_datetime(),
            },
        )
    except Exception:
        frappe.publish_realtime(GENERATED_EVENT, {**filters, "is_failed": True}, user=frappe.session.user)
        raise

    frappe.publish_realtime(GENERATED_EVENT, filters, user=frappe.session.user, after_commit=True)


def get_report_file(report):
    try:
        return frappe.get_doc(
            "File",
            {
                "attached_to_doctype": ("is", "not set"),
                "attached_to_field": report.data_key,
                "owner": "Administrator",
                "is_private": 1,
            },
        )
    except frappe.DoesNotExistError:
        frappe.clear_last_message()


def save_data(report, data):
    content = get_compressed_data(data)

    if file := get_report_file(report):
        file.save_file(content=content, overwrite=True)
        file.save(ignore_permissions=True)
        return

    frappe.get_doc(
        {
            "doctype": "File",
            "attached_to_field": report.data_key,
            "file_name": f"itc_reversal_{report.data_key}.json.gz",
            "is_private": 1,
            "content": content,
        }
    ).insert(ignore_permissions=True).db_set("owner", "Administrator")


def get_report_context(company, company_gstin, month, year):
    if not company:
        frappe.throw(_("Company is required"))

    if company_gstin not in get_gstin_list(company):
        frappe.throw(_("{0} is not a GSTIN of Company {1}").format(company_gstin, company))

    if month not in MONTHS:
        frappe.throw(_("{0} is not a valid month").format(month))

    if not year.isdigit():
        frappe.throw(_("{0} is not a valid year").format(year))

    validate_company_access(company, "Purchase Invoice")
    month_start = getdate(f"{year}-{get_period(month)[0]:02d}-01")
    month_end = get_last_day(month_start)
    return_period = get_period(month, year)
    data_key = frappe.scrub(f"{month}-{year}-{company_gstin}")
    filing_status = frappe.db.get_value(
        "GST Return Log",
        {"gstin": company_gstin, "return_period": return_period, "return_type": "GSTR3B"},
        "filing_status",
    )

    return frappe._dict(
        company=company,
        company_gstin=company_gstin,
        month=month,
        year=year,
        month_start=month_start,
        month_end=month_end,
        return_period=return_period,
        filing_status=filing_status or "Not Filed",
        data_key=data_key,
        job_id=f"itc_reversal_and_reclaim:{data_key}",
    )


def validate_not_filed(report):
    if report.filing_status == "Filed":
        frappe.throw(
            _("GSTR-3B for {0} {1} is filed. ITC Reversal and Reclaim can no longer change.").format(
                report.month, report.year
            ),
            title=_("GSTR-3B Filed"),
        )


def get_invoice_rows(report, invoice_names=None, for_update=False):
    invoices = get_invoices(report, invoice_names, for_update)
    if not invoices:
        return []

    names = [invoice.name for invoice in invoices]
    eligible_itc = get_eligible_itc(names)
    payments = get_payments(names)
    itc_entries = get_itc_entries(names, for_update)

    rows = []
    for invoice in invoices:
        row = get_invoice_row(
            report,
            invoice,
            eligible_itc[invoice.name],
            payments[invoice.name],
            itc_entries[invoice.name],
        )
        if any(row["totals"].values()):
            rows.append(row)

    return rows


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
            pi.itc_claim_period,
            pi.ignore_for_itc_reversal,
            pi.cost_center,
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
        .where(invoice_date <= add_days(report.month_end, -(PAYMENT_DAYS + 1)))
        .where(IfNull(pi.supplier_gstin, "").not_like(f"__{report.company_gstin[2:12]}%"))
    )

    if invoice_names is not None:
        query = query.where(pi.name.isin(invoice_names))

    if for_update:
        query = query.for_update()

    if frappe.get_cached_doc("GST Settings").itc_reversal_period_basis == CLAIM_PERIOD_BASIS:
        query = query.where(IfNull(pi.itc_claim_period, "").notin(("", ITC_CLAIM_PERIOD_DEFERRED)))

        return [
            invoice
            for invoice in query.run(as_dict=True)
            if compare_periods(invoice.itc_claim_period, report.return_period) <= 0
        ]

    return query.where(pi.posting_date <= report.month_end).run(as_dict=True)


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


def get_invoice_row(report, invoice, eligible_itc, payments, itc_entries):
    invoice_value = (
        flt(invoice.base_rounded_total)
        if flt(invoice.base_rounding_adjustment) and flt(invoice.base_rounded_total)
        else flt(invoice.base_grand_total)
    ) + flt(invoice.tds_amount)
    day_180 = add_days(invoice.invoice_date, PAYMENT_DAYS)

    def unpaid_ratio(on_date=None):
        unpaid = flt(
            sum(
                flt(payment.amount)
                for payment in payments
                if payment.voucher_no == invoice.name
                or not on_date
                or getdate(payment.posting_date) <= on_date
            ),
            2,
        )
        return min(unpaid / invoice_value, 1) if invoice_value else 0

    ratio_at_day_180 = unpaid_ratio(getdate(day_180))
    ratio_now = unpaid_ratio(report.month_end)
    ratio_latest = unpaid_ratio()

    all_reversed_itc, all_reversed_till_month_end = get_itc_totals(
        itc_entries, REVERSAL_VOUCHER_TYPE, report.month_end
    )
    reclaimable_entries = [
        entry for entry in itc_entries if entry.ineligibility_reason == RECLAIMABLE_REVERSAL_TYPE
    ]
    reversed_itc, reversed_till_month_end = get_itc_totals(
        reclaimable_entries, REVERSAL_VOUCHER_TYPE, report.month_end
    )
    reclaimed_itc, reclaimed_till_month_end = get_itc_totals(
        itc_entries, RECLAIM_VOUCHER_TYPE, report.month_end
    )
    day_before_month_start = add_days(report.month_start, -1)
    reversed_till_month_start = get_itc_totals(
        reclaimable_entries, REVERSAL_VOUCHER_TYPE, day_before_month_start
    )[1]
    reclaimed_till_month_start = get_itc_totals(itc_entries, RECLAIM_VOUCHER_TYPE, day_before_month_start)[1]

    amounts = {category: {} for category in CATEGORIES}
    for tax_type in GST_TAX_TYPES:
        net_reversed = reversed_itc[tax_type] - reclaimed_itc[tax_type]
        net_reversed_till_month_end = reversed_till_month_end[tax_type] - reclaimed_till_month_end[tax_type]

        reclaimed_but_unpaid = min(
            eligible_itc[tax_type] * ratio_latest - all_reversed_itc[tax_type] + reclaimed_itc[tax_type],
            eligible_itc[tax_type] * ratio_now
            - all_reversed_till_month_end[tax_type]
            + reclaimed_till_month_end[tax_type],
        )

        amounts[REVERSAL_REQUIRED][tax_type] = (
            0
            if invoice.ignore_for_itc_reversal
            else max(
                eligible_itc[tax_type] * ratio_at_day_180 - all_reversed_itc[tax_type],
                reclaimed_but_unpaid,
                0,
            )
        )
        amounts[ALREADY_REVERSED][tax_type] = (
            reversed_till_month_end[tax_type] - reversed_till_month_start[tax_type]
        )
        amounts[RECLAIM_AVAILABLE][tax_type] = (
            0 if ratio_now else max(min(net_reversed, net_reversed_till_month_end), 0)
        )
        amounts[ALREADY_RECLAIMED][tax_type] = (
            reclaimed_till_month_end[tax_type] - reclaimed_till_month_start[tax_type]
        )

    for category in CATEGORIES:
        amounts[category] = {tax_type: flt(value, 2) for tax_type, value in amounts[category].items()}

    return {
        "purchase_invoice": invoice.name,
        "supplier": invoice.supplier,
        "supplier_gstin": invoice.supplier_gstin,
        "bill_no": invoice.bill_no,
        "cost_center": invoice.cost_center,
        "invoice_date": invoice.invoice_date,
        "day_180": day_180,
        "invoice_value": invoice_value,
        "eligible_itc": flt(sum(eligible_itc.values()), 2),
        "unpaid_at_day_180": flt(invoice_value * ratio_at_day_180, 2),
        "unpaid_now": flt(invoice_value * ratio_now, 2),
        "amounts": amounts,
        "totals": {category: flt(sum(amounts[category].values()), 2) for category in CATEGORIES},
    }


def get_itc_totals(itc_entries, voucher_type, till_date=None):
    till_date = getdate(till_date) if till_date else None
    total = dict.fromkeys(GST_TAX_TYPES, 0)
    total_till_date = dict.fromkeys(GST_TAX_TYPES, 0)

    for entry in itc_entries:
        if entry.voucher_type != voucher_type:
            continue

        amount = get_itc_amount(entry, voucher_type)

        total[entry.gst_tax_type] += amount
        if not till_date or getdate(entry.posting_date) <= till_date:
            total_till_date[entry.gst_tax_type] += amount

    return total, total_till_date


def get_summary(rows):
    summary = []
    for category in CATEGORIES:
        category_rows = [row for row in rows if row["totals"][category]]
        tax_totals = {
            tax_type: flt(sum(row["amounts"][category][tax_type] for row in category_rows), 2)
            for tax_type in GST_TAX_TYPES
        }
        summary.append(
            {
                "description": category,
                "no_of_invoices": len(category_rows),
                **tax_totals,
                "total": flt(sum(tax_totals.values()), 2),
            }
        )

    return summary


@frappe.whitelist()
def create_journal_entry(
    company: str,
    company_gstin: str,
    month: str,
    year: str,
    category: str,
    invoices: str | list,
    contra_account: str,
    posting_date: str,
) -> str:
    if category not in ACTIONS:
        frappe.throw(_("Invalid action {0}").format(category))

    invoices = frappe.parse_json(invoices)
    if not invoices:
        frappe.throw(_("Select at least one invoice"))

    frappe.has_permission(DOCTYPE, "write", throw=True)
    frappe.has_permission("Journal Entry", "create", throw=True)
    frappe.has_permission("Journal Entry", "write", throw=True)
    report = get_report_context(company, company_gstin, month, year)
    validate_not_filed(report)

    last_posting_date = min(getdate(today()), report.month_end)
    if not report.month_start <= getdate(posting_date) <= last_posting_date:
        frappe.throw(
            _("Posting Date must be between {0} and {1}").format(
                frappe.format(report.month_start, "Date"), frappe.format(last_posting_date, "Date")
            ),
            title=_("Invalid Posting Date"),
        )

    for invoice in invoices:
        frappe.has_permission("Purchase Invoice", "read", invoice, throw=True)

    if frappe.get_cached_value("Account", contra_account, "company") != report.company:
        frappe.throw(_("Account {0} does not belong to Company {1}").format(contra_account, report.company))

    if contra_account in get_all_gst_accounts(report.company):
        frappe.throw(_("Contra Account cannot be a GST account"), title=_("Invalid Contra Account"))

    rows = [
        row
        for row in get_invoice_rows(report, invoice_names=invoices, for_update=True)
        if row["totals"][category]
    ]
    if not rows:
        frappe.throw(_("Nothing to post for the selected invoices"), title=_("No Amount Due"))

    journal_entry = make_journal_entry(report, category, rows, contra_account, posting_date)
    enqueue_generation(report)

    return journal_entry


def make_journal_entry(report, category, rows, contra_account, posting_date):
    voucher_type, amount_field = ACTIONS[category]
    contra_amount_field = (
        "debit_in_account_currency"
        if amount_field == "credit_in_account_currency"
        else "credit_in_account_currency"
    )
    gst_accounts = get_gst_accounts_by_type(report.company, "Input")

    journal_entry = frappe.new_doc("Journal Entry")
    journal_entry.update(
        {
            "voucher_type": voucher_type,
            "company": report.company,
            "company_gstin": report.company_gstin,
            "posting_date": posting_date,
            "user_remark": _("{0} as per ITC Reversal and Reclaim for {1} {2}").format(
                _(voucher_type), _(report.month), report.year
            ),
        }
    )
    if voucher_type == REVERSAL_VOUCHER_TYPE:
        journal_entry.ineligibility_reason = RECLAIMABLE_REVERSAL_TYPE

    default_cost_center = frappe.get_cached_value("Company", report.company, "cost_center")
    cost_center_totals = defaultdict(float)
    for row in rows:
        for tax_type, amount in row["amounts"][category].items():
            if not amount:
                continue

            journal_entry.append(
                "accounts",
                {
                    "account": gst_accounts[f"{tax_type}_account"],
                    amount_field: amount,
                    "reference_type": "Purchase Invoice",
                    "reference_name": row["purchase_invoice"],
                },
            )
            cost_center_totals[row["cost_center"] or default_cost_center] += amount

    for cost_center, total in cost_center_totals.items():
        journal_entry.append(
            "accounts",
            {"account": contra_account, contra_amount_field: flt(total, 2), "cost_center": cost_center},
        )

    journal_entry.insert()
    journal_entry._submit()

    return journal_entry.name


@frappe.whitelist()
def ignore_invoices(company: str, company_gstin: str, month: str, year: str, invoices: str | list) -> None:
    frappe.has_permission(DOCTYPE, "write", throw=True)
    report = get_report_context(company, company_gstin, month, year)
    validate_not_filed(report)

    invoices = frappe.parse_json(invoices)
    if not invoices:
        return

    for invoice in invoices:
        frappe.has_permission("Purchase Invoice", "write", invoice, throw=True)

    update_docs(
        "Purchase Invoice",
        {invoice: {"ignore_for_itc_reversal": 1} for invoice in invoices},
        updater_reference={"doctype": DOCTYPE, "docname": DOCTYPE},
    )

    enqueue_generation(report)
