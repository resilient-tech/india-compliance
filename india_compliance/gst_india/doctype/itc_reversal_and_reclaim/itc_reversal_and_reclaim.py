import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import get_last_day, getdate, now_datetime
from frappe.utils.background_jobs import is_job_enqueued

from india_compliance.gst_india.doctype.gst_return_log.gst_return_log import (
    get_compressed_data,
    get_decompressed_data,
)
from india_compliance.gst_india.utils import (
    get_gstin_list,
    get_month_or_quarter_dict,
    get_period,
    validate_company_access,
)
from india_compliance.gst_india.utils.itc_reversal.engine import (
    get_invoice_rows,
    get_rows_for_period_basis,
    get_summary,
)
from india_compliance.gst_india.utils.itc_reversal.queries import CLAIM_PERIOD_BASIS, PERIOD_BASES

DOCTYPE = "ITC Reversal and Reclaim"
GENERATED_EVENT = "itc_reversal_and_reclaim_generated"


class ITCReversalandReclaim(Document):
    pass


@frappe.whitelist()
def get_report(
    company: str, company_gstin: str, month: str, year: str, period_basis: str = CLAIM_PERIOD_BASIS
) -> dict:
    frappe.has_permission(DOCTYPE, "read", throw=True)
    report = get_report_context(company, company_gstin, month, year, period_basis)
    result = {"filing_status": report.filing_status}

    if is_job_enqueued(report.job_id):
        result["generation_status"] = "In Process"
    elif file := get_report_file(report):
        data = get_decompressed_data(file.get_content(encodings=[]))
        rows = get_rows_for_period_basis(data["rows"], report.period_basis)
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
