# Copyright (c) 2026, Resilient Tech and contributors
# For license information, please see license.txt

"""GSTR-9: the year's books worked out in one background job and kept in the GST Return Log."""

import re

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils.background_jobs import get_job, is_job_enqueued

from india_compliance.gst_india.doctype.gst_return_log.gst_return_log import (
    DOCTYPE as RETURN_LOG,
)
from india_compliance.gst_india.doctype.gst_return_log.gst_return_log import (
    get_gst_return_log,
)
from india_compliance.gst_india.utils import get_gstin_list, validate_gstin_permission
from india_compliance.gst_india.utils.gstr_9.books import GSTR9Books
from india_compliance.gst_india.utils.gstr_9.summary import get_parts, get_summary
from india_compliance.gst_returns.fields.gstr9 import ITC_CLAIM_PERIOD, POSTING_DATE, SOURCES, TOTALS

DOCTYPE = "GSTR-9"
MONTHS = 12

# a large year runs for minutes; the long queue's default limit would cut it short
JOB_TIMEOUT = 60 * 60


class GSTR9(Document):
    @frappe.whitelist()
    @validate_gstin_permission(doctype=RETURN_LOG)
    def generate(self, company_gstin: str, year: str, filter_by: str, regenerate: bool = False):
        """The saved summary of the year; otherwise queue its books and say it is in progress."""
        # validate
        frappe.has_permission(DOCTYPE, throw=True)

        if filter_by not in (ITC_CLAIM_PERIOD, POSTING_DATE):
            frappe.throw(_("Filter By {0} is not supported").format(filter_by), title=_("Invalid Filter By"))

        # the company comes from the page: one GSTIN can sit on addresses of more than one company
        if company_gstin not in get_gstin_list(self.company):
            frappe.throw(
                _("GSTIN {0} does not belong to Company {1}").format(company_gstin, self.company),
                title=_("Invalid GSTIN"),
            )

        log = get_gst_return_log(get_log_name(company_gstin, year), company=self.company)

        # one run per GSTIN and year: a second click waits on this lock, then finds it "In Progress"
        frappe.db.get_value(RETURN_LOG, log.name, "name", for_update=True)
        log.reload()

        # a run whose worker died has no job left, so it starts again below
        if log.status == "In Progress" and is_job_enqueued(log.name):
            # the page follows a run only by the Filter By it shows
            return {"in_progress": True, "filter_by": get_job(log.name).kwargs["kwargs"]["filter_by"]}

        # saved
        if not regenerate and log.status == "Generated" and (summary := log.get_json_for("books_summary")):
            if summary["filter_by"] != filter_by:
                return {"saved_filter_by": summary["filter_by"]}

            # a summary whose books file is gone (a partial restore) is generated again below
            if books := log.get_json_for("books"):
                # the page drills down in the browser: what each total adds up, and where each row comes from
                return {
                    **summary,
                    "books": books,
                    "parts": {key: get_parts(key) for key in TOTALS},
                    "sources": SOURCES,
                }

        # queue
        frappe.has_permission(RETURN_LOG, "write", throw=True)
        log.db_set({"company": self.company, "generation_status": "In Progress"})
        frappe.enqueue(
            generate_books,
            log_name=log.name,
            filter_by=filter_by,
            queue="long",
            timeout=JOB_TIMEOUT,
            job_id=log.name,
            deduplicate=True,
            enqueue_after_commit=True,
            now=frappe.flags.in_test,
        )

        return {"in_progress": True, "filter_by": filter_by}


def generate_books(log_name, filter_by):
    log = frappe.get_doc(RETURN_LOG, log_name)
    year = get_year(log.return_period)
    # sent to the page's room, not the user who started the run: every user with the page open hears it, and
    # keeps only the messages of the GSTIN, year and Filter By it shows
    message = {"company_gstin": log.gstin, "year": year, "filter_by": filter_by}

    def publish_progress(completed):
        frappe.publish_realtime(
            "gstr9_progress",
            message={**message, "completed": completed, "total": MONTHS},
            doctype=DOCTYPE,
            docname=DOCTYPE,
        )

    try:
        books = GSTR9Books(log.company, log.gstin, year, filter_by).get_books(on_month=publish_progress)
        rows = get_summary(books, filter_by)

        # update_json_for stamps the saved dict with its "creation" time
        log.update_json_for("books", books)
        log.update_json_for(
            "books_summary", {"rows": rows, "filter_by": filter_by, "creation": books["creation"]}
        )

    except Exception as e:
        # Postgres takes no write after a failed statement until the transaction rolls back
        frappe.db.rollback()
        log.update_status("Failed", commit=True)
        frappe.publish_realtime(
            "gstr9_failed", message={**message, "error": str(e)}, doctype=DOCTYPE, docname=DOCTYPE
        )
        raise

    log.update_status("Generated")
    # after commit: the page reads the log as soon as it hears this
    frappe.publish_realtime(
        "gstr9_generated", message=message, doctype=DOCTYPE, docname=DOCTYPE, after_commit=True
    )


def get_log_name(company_gstin, year):
    if not re.fullmatch(r"\d{4}-\d{2}", year or "") or str(int(year[:4]) + 1)[-2:] != year[-2:]:
        frappe.throw(_("Year {0} must look like 2025-26").format(year), title=_("Invalid Year"))

    # the portal names the annual return after March of the year's end
    return f"GSTR9-03{int(year[:4]) + 1}-{company_gstin}"


def get_year(return_period):
    """'032026' -> '2025-26'"""
    end = int(return_period[2:])
    return f"{end - 1}-{str(end)[-2:]}"
