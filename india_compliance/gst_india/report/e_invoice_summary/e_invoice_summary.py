# Copyright (c) 2013, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _, scrub

from india_compliance.gst_india.constants.e_invoice import E_INVOICE_DOCTYPES

PARTY_TYPES = {"Sales Invoice": "Customer", "Purchase Invoice": "Supplier"}


def execute(filters=None):
    validate_filters(filters)

    columns = get_columns(filters)
    data = get_data(filters)

    return columns, data


def validate_filters(filters=None):
    if filters is None:
        filters = {}

    filters = frappe._dict(filters)

    settings = frappe.get_cached_doc("GST Settings")

    if not settings.enable_e_invoice:
        frappe.throw(
            _("e-Invoice is not enabled in GST Settings"),
            title=_("Invalid Filter"),
        )

    if not filters.from_date or not filters.to_date:
        frappe.throw(
            _("From Date & To Date is mandatory for generating e-Invoice Summary Report"),
            title=_("Invalid Filter"),
        )
    if filters.from_date > filters.to_date:
        frappe.throw(_("From Date must be before To Date"), title=_("Invalid Filter"))

    if filters.voucher_type and filters.voucher_type not in E_INVOICE_DOCTYPES:
        frappe.throw(
            _("Voucher Type must be one of {0}").format(
                ", ".join(_(doctype) for doctype in E_INVOICE_DOCTYPES)
            ),
            title=_("Invalid Filter"),
        )


def get_data(filters=None):
    # a party filter shows only that party's invoices, so the other voucher type has no rows
    party_filters = {party_type for party_type in PARTY_TYPES.values() if filters.get(scrub(party_type))}
    data = []

    for voucher_type in E_INVOICE_DOCTYPES:
        party_type = PARTY_TYPES[voucher_type]

        if filters.get("voucher_type") not in (None, "", voucher_type):
            continue

        if party_filters and party_type not in party_filters:
            continue

        if not frappe.has_permission(voucher_type, "report", throw=bool(filters.get("voucher_type"))):
            continue

        data.extend(get_invoices(voucher_type, party_type, filters))

    return sorted(data, key=lambda row: row.posting_date)


def get_invoices(voucher_type, party_type, filters):
    party_field = scrub(party_type)
<<<<<<< HEAD
    query_filters = [
        ["posting_date", "between", [filters.get("from_date"), filters.get("to_date")]],
        ["einvoice_status", "is", "set"],
        ["docstatus", "!=", 0],
        ["is_opening", "!=", "Yes"],
    ]
=======

    query = (
        frappe.qb.get_query(
            voucher_type,
            fields=[
                "name",
                "posting_date",
                "einvoice_status",
                party_field,
                "base_grand_total",
                "irn",
                "company",
            ],
            ignore_permissions=False,
        )
        .select(
            Case().when(invoice.is_return == 1, "Y").else_("N").as_("is_return"),
            Case().when(invoice.docstatus == 1, "Submitted").else_("Cancelled").as_("docstatus"),
        )
        .where(invoice.posting_date[filters.get("from_date") : filters.get("to_date")])
        .where(IfNull(invoice.einvoice_status, "") != "")
        .where(invoice.docstatus != 0)
        .where(invoice.is_out_of_scope_of_gst == 0)
    )
>>>>>>> b7a1403 (feat(gst): allow marking transactions Out of Scope of GST (#4482))

    if filters.get("company"):
        query_filters.append(["company", "=", filters.get("company")])

    if filters.get("status"):
        query_filters.append(["einvoice_status", "=", filters.get("status")])

    # most invoices need no IRN, so they show only when asked for
    elif not filters.get("show_not_applicable"):
        query_filters.append(["einvoice_status", "!=", "Not Applicable"])

    if filters.get(party_field):
        query_filters.append([party_field, "=", filters.get(party_field)])

    rows = frappe.get_list(
        voucher_type,
        filters=query_filters,
        fields=[
            "name",
            "posting_date",
            "einvoice_status",
            party_field,
            "base_grand_total",
            "irn",
            "company",
            "is_return",
            "docstatus",
        ],
    )

    # not joined: permission conditions may name columns the log also has
    logs = {}
    if irns := [row.irn for row in rows if row.irn]:
        logs = {
            log.name: log
            for log in frappe.get_all(
                "e-Invoice Log",
                filters={"name": ("in", irns)},
                fields=["name", "acknowledgement_number", "acknowledged_on"],
            )
        }

    for row in rows:
        log = logs.get(row.irn) or {}
        # copied after the run, so a masked party stays masked
        row.update(
            {
                scrub(voucher_type): row.name,
                "invoice": row.pop("name"),
                "voucher_type": voucher_type,
                "party": row.get(party_field),
                "party_type": party_type,
                "acknowledgement_number": log.get("acknowledgement_number"),
                "acknowledged_on": log.get("acknowledged_on"),
                "is_return": "Y" if row.is_return else "N",
                "docstatus": "Submitted" if row.docstatus == 1 else "Cancelled",
            }
        )

    return rows


@frappe.whitelist()
def get_e_invoice_count(filters: str | dict | None = None):
    filters = frappe.parse_json(filters) or {}
    results = [
        frappe.get_list(
            voucher_type,
            filters=filters,
            fields=["count(*) as count", "min(posting_date) as from_date", "max(posting_date) as to_date"],
            order_by=None,
        )[0]
        for voucher_type in E_INVOICE_DOCTYPES
        if frappe.has_permission(voucher_type, "report")
    ]

    # dates of the counted invoices, so the report lists every invoice the card counts
    route_options = {"status": filters.get("einvoice_status")}
    if counted := [result for result in results if result.count]:
        route_options["from_date"] = min(result.from_date for result in counted)
        route_options["to_date"] = max(result.to_date for result in counted)

    return {
        "value": sum(result.count for result in results),
        "fieldtype": "Int",
        "route": ["query-report", "e-Invoice Summary"],
        "route_options": route_options,
    }


def get_columns(filters=None):
    if filters.get("company"):
        company_currency = frappe.get_cached_value("Company", filters.get("company"), "default_currency")

    else:
        company_currency = "Company:company:default_currency"

    if voucher_type := filters.get("voucher_type"):
        party_type = PARTY_TYPES[voucher_type]
        invoice_columns = [
            {
                "fieldtype": "Link",
                "fieldname": scrub(voucher_type),
                "label": _(voucher_type),
                "options": voucher_type,
                "width": 130,
            }
        ]
        party_column = {
            "fieldtype": "Link",
            "fieldname": scrub(party_type),
            "options": party_type,
            "label": _(party_type),
        }

    else:
        invoice_columns = [
            {
                "fieldtype": "Link",
                "fieldname": "voucher_type",
                "label": _("Voucher Type"),
                "options": "DocType",
                "width": 130,
            },
            {
                "fieldtype": "Dynamic Link",
                "fieldname": "invoice",
                "label": _("Invoice"),
                "options": "voucher_type",
                "width": 130,
            },
        ]
        party_column = {
            "fieldtype": "Dynamic Link",
            "fieldname": "party",
            "options": "party_type",
            "label": _("Party"),
        }

    columns = [
        {
            "fieldtype": "Date",
            "fieldname": "posting_date",
            "label": _("Posting Date"),
            "width": 0,
        },
        *invoice_columns,
        {
            "fieldtype": "Data",
            "fieldname": "einvoice_status",
            "label": _("e-Invoice Status"),
            "width": 130,
        },
        party_column,
        {
            "fieldtype": "Data",
            "fieldname": "is_return",
            "label": _("Is Return"),
            "width": 85,
        },
        {
            "fieldtype": "Data",
            "fieldname": "acknowledgement_number",
            "label": _("Acknowledgement Number"),
            "width": 110,
        },
        {
            "fieldtype": "Datetime",
            "fieldname": "acknowledged_on",
            "label": _("Acknowledged On (IST)"),
            "width": 110,
        },
        {"fieldtype": "Data", "fieldname": "irn", "label": _("IRN No."), "width": 250},
        {
            "fieldtype": "Currency",
            "options": company_currency,
            "fieldname": "base_grand_total",
            "label": _("Grand Total"),
            "width": 120,
        },
        {
            "fieldtype": "Data",
            "fieldname": "docstatus",
            "label": _("Document Status"),
            "width": 100,
        },
    ]

    if not filters.get("company"):
        columns.append(
            {
                "fieldtype": "Link",
                "fieldname": "company",
                "options": "Company",
                "label": _("Company"),
                "width": 120,
            },
        )

    return columns
