from frappe.utils import add_days, date_diff, flt, getdate

from india_compliance.gst_india.constants import GST_TAX_TYPES
from india_compliance.gst_india.overrides.journal_entry import (
    RECLAIM_VOUCHER_TYPE,
    RECLAIMABLE_REVERSAL_TYPE,
    REVERSAL_VOUCHER_TYPE,
    get_itc_amount,
)
from india_compliance.gst_india.utils.itc_reversal.queries import (
    PAYMENT_DAYS,
    get_eligible_itc,
    get_invoices,
    get_itc_entries,
    get_payments,
)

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
        # a category's tax heads can cancel out, so its total alone can hide amounts
        if any(any(amounts.values()) for amounts in row["amounts"].values()) or row["days_to_itc_due"]:
            rows.append(row)

    return rows


def get_invoice_row(report, invoice, eligible_itc, payments, itc_entries):
    invoice_value = (
        flt(invoice.base_rounded_total)
        if flt(invoice.base_rounding_adjustment) and flt(invoice.base_rounded_total)
        else flt(invoice.base_grand_total)
    ) + flt(invoice.tds_amount)
    day_180 = add_days(invoice.invoice_date, PAYMENT_DAYS)
    # day 180 is the last day to pay, so it still counts
    days_to_itc_due = max(date_diff(day_180, report.month_end) + 1, 0)

    def unpaid_ratio(on_date=None):
        unpaid = flt(
            sum(
                flt(payment.amount)
                for payment in payments
                if (payment.voucher_no == invoice.name and flt(payment.amount) > 0)
                or not on_date
                or getdate(payment.posting_date) <= on_date
            ),
            2,
        )
        return max(min(unpaid / invoice_value, 1), 0) if invoice_value else 0

    ratio_at_day_180 = unpaid_ratio(getdate(day_180))
    ratio_now = unpaid_ratio(report.month_end)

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
    # no month start means everything up to month end
    reversed_till_month_start = reclaimed_till_month_start = dict.fromkeys(GST_TAX_TYPES, 0)
    if report.month_start:
        day_before_month_start = add_days(report.month_start, -1)
        reversed_till_month_start = get_itc_totals(
            reclaimable_entries, REVERSAL_VOUCHER_TYPE, day_before_month_start
        )[1]
        reclaimed_till_month_start = get_itc_totals(
            itc_entries, RECLAIM_VOUCHER_TYPE, day_before_month_start
        )[1]

    amounts = {category: {} for category in CATEGORIES}
    for tax_type in GST_TAX_TYPES:
        held_itc = eligible_itc[tax_type] - all_reversed_itc[tax_type] + reversed_itc[tax_type]
        held_itc_till_month_end = (
            eligible_itc[tax_type] - all_reversed_till_month_end[tax_type] + reversed_till_month_end[tax_type]
        )
        net_reversed = reversed_itc[tax_type] - reclaimed_itc[tax_type]
        net_reversed_till_month_end = reversed_till_month_end[tax_type] - reclaimed_till_month_end[tax_type]

        reclaimed_but_unpaid = min(
            held_itc * ratio_now - net_reversed,
            held_itc_till_month_end * ratio_now - net_reversed_till_month_end,
        )

        # Law: Rule 37(1) CGST Rules; Notfn 19/2022-CT dt 28.09.2022, w.e.f. 01.10.2022
        amounts[REVERSAL_REQUIRED][tax_type] = (
            0
            if days_to_itc_due
            else max(
                held_itc * ratio_at_day_180 - reversed_itc[tax_type],
                reclaimed_but_unpaid,
                0,
            )
        )
        amounts[ALREADY_REVERSED][tax_type] = (
            reversed_till_month_end[tax_type] - reversed_till_month_start[tax_type]
        )
        amounts[RECLAIM_AVAILABLE][tax_type] = max(
            min(
                net_reversed - held_itc * ratio_now,
                net_reversed_till_month_end - held_itc_till_month_end * ratio_now,
            ),
            0,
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
        "invoice_date": invoice.invoice_date,
        "day_180": day_180,
        "days_to_itc_due": days_to_itc_due,
        "invoice_value": invoice_value,
        "eligible_itc": flt(sum(eligible_itc.values()), 2),
        "unpaid_at_day_180": flt(invoice_value * ratio_at_day_180, 2),
        "unpaid_now": flt(invoice_value * ratio_now, 2),
        "is_ignored": bool(invoice.ignore_for_itc_reversal),
        "period_bases": invoice.period_bases,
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


def get_rows_for_period_basis(rows, period_basis):
    return [row for row in rows if period_basis in row["period_bases"]]


def leave_out_ignored(rows):
    return [row for row in rows if not row["is_ignored"]]


def get_summary(rows):
    summary = []
    for category in CATEGORIES:
        category_rows = [row for row in rows if any(row["amounts"][category].values())]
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
