import frappe
from frappe import _
from frappe.utils import add_days, getdate

from india_compliance.gst_india.utils import get_gstin_list, validate_company_access
from india_compliance.gst_india.utils.itc_claim import format_period
from india_compliance.gst_india.utils.itc_reversal.engine import (
    ALREADY_RECLAIMED,
    ALREADY_REVERSED,
    RECLAIM_AVAILABLE,
    REVERSAL_REQUIRED,
    get_invoice_rows,
    get_rows_for_period_basis,
    leave_out_ignored,
)
from india_compliance.gst_india.utils.itc_reversal.queries import CLAIM_PERIOD_BASIS, PAYMENT_DAYS


def execute(filters=None):
    filters = frappe._dict(filters or {})
    from_date, to_date = getdate(filters.from_date), getdate(filters.to_date)

    # validate
    if from_date > to_date:
        frappe.throw(_("From Date cannot be after To Date"))

    if filters.company_gstin not in get_gstin_list(filters.company):
        frappe.throw(_("{0} is not a GSTIN of Company {1}").format(filters.company_gstin, filters.company))

    validate_company_access(filters.company, "Purchase Invoice")

    # rows, as on today
    today = getdate()
    if not filters.include_invoices_under_180_days:
        to_date = min(to_date, add_days(today, -(PAYMENT_DAYS + 1)))

    rows = get_invoice_rows(
        frappe._dict(
            company=filters.company,
            company_gstin=filters.company_gstin,
            month_end=today,
            return_period=format_period(today),
            invoice_dates=(from_date, to_date),
        )
    )
    # invoices paid in full within 180 days never need a reversal
    rows = [row for row in rows if row["unpaid_at_day_180"]]
    # ITC not claimed yet has nothing to reverse
    rows = get_rows_for_period_basis(rows, CLAIM_PERIOD_BASIS)
    if not filters.include_ignored_invoices:
        rows = leave_out_ignored(rows)

    columns = get_columns(filters.include_ignored_invoices)
    currency = frappe.get_cached_value("Company", filters.company, "default_currency")
    data = []
    for row in rows:
        row.update({frappe.scrub(category): total for category, total in row["totals"].items()})
        data.append(
            {column["fieldname"]: row[column["fieldname"]] for column in columns} | {"currency": currency}
        )

    return columns, data


def get_columns(with_is_ignored):
    columns = [
        {
            "fieldname": "purchase_invoice",
            "label": _("Purchase Invoice"),
            "fieldtype": "Link",
            "options": "Purchase Invoice",
            "width": 170,
        },
        {
            "fieldname": "supplier",
            "label": _("Supplier"),
            "fieldtype": "Link",
            "options": "Supplier",
            "width": 170,
        },
        {"fieldname": "supplier_gstin", "label": _("Supplier GSTIN"), "fieldtype": "Data", "width": 160},
        {"fieldname": "bill_no", "label": _("Bill No"), "fieldtype": "Data", "width": 120},
        {"fieldname": "invoice_date", "label": _("Invoice Date"), "fieldtype": "Date", "width": 120},
        {"fieldname": "day_180", "label": _("ITC Due Date"), "fieldtype": "Date", "width": 120},
        {
            "fieldname": "days_to_itc_due",
            "label": _("Age"),
            "fieldtype": "Int",
            "disable_total": True,
            "width": 80,
        },
        {
            "fieldname": "invoice_value",
            "label": _("Invoice Value"),
            "fieldtype": "Currency",
            "options": "currency",
            "width": 130,
        },
        {
            "fieldname": "eligible_itc",
            "label": _("Eligible ITC"),
            "fieldtype": "Currency",
            "options": "currency",
            "width": 130,
        },
        {
            "fieldname": "unpaid_now",
            "label": _("Unpaid"),
            "fieldtype": "Currency",
            "options": "currency",
            "width": 130,
        },
    ]
    if with_is_ignored:
        columns.append(
            {"fieldname": "is_ignored", "label": _("Is Ignored"), "fieldtype": "Check", "width": 100}
        )

    return columns + [
        {
            "fieldname": frappe.scrub(category),
            "label": label,
            "fieldtype": "Currency",
            "options": "currency",
            "width": 160,
        }
        for category, label in (
            (REVERSAL_REQUIRED, _("Reversal Required")),
            (ALREADY_REVERSED, _("Already Reversed")),
            (RECLAIM_AVAILABLE, _("Reclaim Available")),
            (ALREADY_RECLAIMED, _("Already Reclaimed")),
        )
    ]
