from india_compliance.gst_india.report.hsn_wise_summary_of_outward_supplies.hsn_wise_summary_of_outward_supplies import (
    get_columns,
    process_hsn_data,
    validate_filters,
)
from india_compliance.gst_india.utils.gstr3b.gstr3b_inward_data import (
    ITC_REVERSED,
    GSTR3BInwardInvoices,
)


def execute(filters=None):
    if not filters:
        filters = {}

    validate_filters(filters)

    columns = get_columns(filters)
    data = get_data(filters)

    return columns, data


def get_data(filters):
    inward_invoices = GSTR3BInwardInvoices(filters)
    hsn_code = filters.get("gst_hsn_code")
    invoices = []

    for doctype in ("Purchase Invoice", "Bill of Entry"):
        invoices.extend(
            invoice
            for invoice in inward_invoices.get_data(doctype)
            # GSTR-3B repeats an ineligible invoice under this category to reverse its ITC
            if invoice.invoice_category != ITC_REVERSED and (not hsn_code or invoice.gst_hsn_code == hsn_code)
        )

    return process_hsn_data(invoices)
