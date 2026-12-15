from collections import defaultdict

import frappe
from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import get_accounting_dimensions
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, get_last_day, getdate, now_datetime, today
from frappe.utils.background_jobs import is_job_enqueued

from india_compliance.gst_india.doctype.gst_return_log.gst_return_log import (
    get_compressed_data,
    get_decompressed_data,
)
from india_compliance.gst_india.overrides.journal_entry import (
    RECLAIM_VOUCHER_TYPE,
    RECLAIMABLE_REVERSAL_TYPE,
    REVERSAL_VOUCHER_TYPE,
)
from india_compliance.gst_india.utils import (
    get_all_gst_accounts,
    get_gst_accounts_by_type,
    get_gstin_list,
    get_month_or_quarter_dict,
    get_period,
    validate_company_access,
)
from india_compliance.gst_india.utils.itc_reversal.engine import (
    RECLAIM_AVAILABLE,
    REVERSAL_REQUIRED,
    get_invoice_rows,
    get_rows_for_period_basis,
    get_summary,
    leave_out_ignored,
)
from india_compliance.gst_india.utils.itc_reversal.queries import CLAIM_PERIOD_BASIS, PERIOD_BASES
from india_compliance.utils.change_log_utils import update_docs

DOCTYPE = "ITC Reversal and Reclaim"
GENERATED_EVENT = "itc_reversal_and_reclaim_generated"
ACTIONS = {
    REVERSAL_REQUIRED: (REVERSAL_VOUCHER_TYPE, "credit_in_account_currency"),
    RECLAIM_AVAILABLE: (RECLAIM_VOUCHER_TYPE, "debit_in_account_currency"),
}


class ITCReversalandReclaim(Document):
    pass


@frappe.whitelist()
def get_report(
    company: str,
    company_gstin: str,
    month: str,
    year: str,
    period_basis: str = CLAIM_PERIOD_BASIS,
    include_ignored: bool = False,
) -> dict:
    frappe.has_permission(DOCTYPE, "read", throw=True)
    report = get_report_context(company, company_gstin, month, year, period_basis)
    result = {"filing_status": report.filing_status}

    if is_job_enqueued(report.job_id):
        result["generation_status"] = "In Process"
    elif file := get_report_file(report):
        data = get_decompressed_data(file.get_content(encodings=[]))
        rows = get_rows_for_period_basis(data["rows"], report.period_basis)
        if not include_ignored:
            rows = leave_out_ignored(rows)

        result["data"] = {**data, "rows": rows, "summary": get_summary(rows)}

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
        save_data(
            report,
            {
                "rows": get_invoice_rows(report),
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


def get_report_context(company, company_gstin, month, year, period_basis=CLAIM_PERIOD_BASIS):
    if not company:
        frappe.throw(_("Company is required"))

    if company_gstin not in get_gstin_list(company):
        frappe.throw(_("{0} is not a GSTIN of Company {1}").format(company_gstin, company))

    if month not in get_month_or_quarter_dict():
        frappe.throw(_("{0} is not a valid month or quarter").format(month))

    if not year.isdigit():
        frappe.throw(_("{0} is not a valid year").format(year))

    if period_basis not in PERIOD_BASES:
        frappe.throw(_("{0} is not a valid ITC month basis").format(period_basis))

    validate_company_access(company, "Purchase Invoice")
    first_month, last_month = get_period(month)
    month_start = getdate(f"{year}-{first_month:02d}-01")
    month_end = get_last_day(f"{year}-{last_month:02d}-01")
    return_period = get_period(month, year)
    abbr = frappe.get_cached_value("Company", company, "abbr")
    data_key = frappe.scrub(f"{month}-{year}-{company_gstin}-{abbr}")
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
        period_basis=period_basis,
        filing_status=filing_status or "Not Filed",
        data_key=data_key,
        job_id=f"itc_reversal_and_reclaim:{data_key}",
    )


@frappe.whitelist()
def create_journal_entry(
    company: str,
    company_gstin: str,
    month: str,
    year: str,
    category: str,
    invoices: str | list,
    reversal_account: str,
    posting_date: str,
    period_basis: str = CLAIM_PERIOD_BASIS,
) -> dict:
    if category not in ACTIONS:
        frappe.throw(_("Invalid action {0}").format(category))

    invoices = frappe.parse_json(invoices)
    if not invoices:
        frappe.throw(_("Select at least one invoice"))

    frappe.has_permission(DOCTYPE, "write", throw=True)
    frappe.has_permission("Journal Entry", "create", throw=True)
    frappe.has_permission("Journal Entry", "write", throw=True)
    report = get_report_context(company, company_gstin, month, year, period_basis)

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

    account = frappe.get_cached_value(
        "Account", reversal_account, ("company", "account_currency", "account_type"), as_dict=True
    )
    if not account or account.company != report.company:
        frappe.throw(_("Account {0} does not belong to Company {1}").format(reversal_account, report.company))

    company_currency = frappe.get_cached_value("Company", report.company, "default_currency")
    if (account.account_currency or company_currency) != company_currency or account.account_type in (
        "Receivable",
        "Payable",
    ):
        frappe.throw(
            _("Reversal Account must be in {0} and must not be a Receivable or Payable account").format(
                company_currency
            ),
            title=_("Invalid Reversal Account"),
        )

    if reversal_account in get_all_gst_accounts(report.company):
        frappe.throw(_("Reversal Account cannot be a GST account"), title=_("Invalid Reversal Account"))

    due_rows = [
        row
        for row in get_rows_for_period_basis(
            get_invoice_rows(report, invoice_names=invoices, for_update=True), report.period_basis
        )
        if row["totals"][category]
    ]
    rows = [row for row in leave_out_ignored(due_rows) if row["totals"][category]]
    ignored_invoices = len(due_rows) - len(rows)
    if not rows:
        if ignored_invoices:
            frappe.throw(
                _(
                    "Nothing to post: {0} of the selected invoice(s) are ignored for ITC reversal. Regenerate the report to see the latest figures."
                ).format(ignored_invoices),
                title=_("No Amount Due"),
            )

        frappe.throw(_("Nothing to post for the selected invoices"), title=_("No Amount Due"))

    journal_entries = [
        make_journal_entry(report, category, row, reversal_account, posting_date) for row in rows
    ]
    enqueue_generation(report)

    return {"journal_entries": journal_entries, "ignored_invoices": ignored_invoices}


def make_journal_entry(report, category, row, reversal_account, posting_date):
    voucher_type, amount_field = ACTIONS[category]
    reversal_amount_field = (
        "debit_in_account_currency"
        if amount_field == "credit_in_account_currency"
        else "credit_in_account_currency"
    )
    gst_accounts = get_gst_accounts_by_type(report.company, "Input")
    remark = (
        _(
            "ITC reversed under Rule 37(1) of the CGST Rules, 2017 for Purchase Invoice {0}, not paid within 180 days of the invoice date, as per ITC Reversal and Reclaim for {1} {2}"
        )
        if voucher_type == REVERSAL_VOUCHER_TYPE
        else _(
            "ITC reclaimed under Rule 37(2) of the CGST Rules, 2017 for Purchase Invoice {0}, paid to the supplier after the reversal, as per ITC Reversal and Reclaim for {1} {2}"
        )
    )

    journal_entry = frappe.new_doc("Journal Entry")
    journal_entry.update(
        {
            "voucher_type": voucher_type,
            "company": report.company,
            "company_gstin": report.company_gstin,
            "posting_date": posting_date,
            "user_remark": remark.format(row["purchase_invoice"], _(report.month), report.year),
        }
    )
    if voucher_type == REVERSAL_VOUCHER_TYPE:
        journal_entry.ineligibility_reason = RECLAIMABLE_REVERSAL_TYPE

    dimension_fields = ("cost_center", "project", *get_accounting_dimensions())
    tax_rows = defaultdict(list)
    for tax in frappe.get_all(
        "Purchase Taxes and Charges",
        filters={"parenttype": "Purchase Invoice", "parent": row["purchase_invoice"]},
        fields=["account_head", "base_tax_amount_after_discount_amount", *dimension_fields],
        order_by="idx",
    ):
        tax_rows[tax.account_head].append(tax)

    reversal_amounts = defaultdict(float)
    for tax_type, amount in row["amounts"][category].items():
        if not amount:
            continue

        account = gst_accounts[f"{tax_type}_account"]
        for dimensions, part in divide_among_tax_rows(amount, tax_rows[account], dimension_fields).items():
            reversal_amounts[dimensions] += part
            journal_entry.append(
                "accounts",
                {
                    "account": account,
                    amount_field: part,
                    "reference_type": "Purchase Invoice",
                    "reference_name": row["purchase_invoice"],
                    **dict(zip(dimension_fields, dimensions, strict=True)),
                },
            )

    default_cost_center = frappe.get_cached_value("Company", report.company, "cost_center")
    for dimensions, amount in reversal_amounts.items():
        values = dict(zip(dimension_fields, dimensions, strict=True))
        values["cost_center"] = values["cost_center"] or default_cost_center
        journal_entry.append(
            "accounts",
            {"account": reversal_account, reversal_amount_field: flt(amount, 2), **values},
        )

    journal_entry.insert()
    journal_entry._submit()

    return journal_entry.name


def divide_among_tax_rows(amount, tax_rows, dimension_fields):
    total = sum(tax.base_tax_amount_after_discount_amount for tax in tax_rows)
    if not total:
        return {(None,) * len(dimension_fields): amount}

    parts = defaultdict(float)
    running_tax = divided = 0
    for tax in tax_rows:
        running_tax += tax.base_tax_amount_after_discount_amount
        divided_so_far = flt(amount * running_tax / total, 2)
        parts[tuple(tax[field] for field in dimension_fields)] += flt(divided_so_far - divided, 2)
        divided = divided_so_far

    return parts


@frappe.whitelist()
def ignore_invoices(company: str, company_gstin: str, month: str, year: str, invoices: str | list) -> None:
    frappe.has_permission(DOCTYPE, "write", throw=True)
    report = get_report_context(company, company_gstin, month, year)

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
