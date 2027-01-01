"""The GSTR-9 summary: each row's documents added up, then the sub-totals and checks between rows."""

from frappe.utils import flt

from india_compliance.gst_returns.fields.gstr1 import ItemField
from india_compliance.gst_returns.fields.gstr9 import (
    AMOUNT_FIELDS,
    CLAIM_PERIOD_ROWS,
    DIFFERENCE_ROWS,
    GSTR9_ROWS,
    HEADINGS,
    HSN_AMOUNT_FIELDS,
    HSN_ROWS,
    ITC_CLAIM_PERIOD,
    SECTION_TOTALS,
    SOURCES,
    TAX_ONLY_ROWS,
    TAXABLE_ONLY_ROWS,
    TOTALS,
)

TAX_FIELDS = tuple(field for field in AMOUNT_FIELDS if field != ItemField.TAXABLE_VALUE)
DOCUMENT_FIELDS = {field: field for field in AMOUNT_FIELDS}


def get_summary(books, filter_by):
    # rows
    filled = set(SOURCES)
    # by posting date, when ITC was claimed is unknown: those rows stay blank, not 0
    if filter_by != ITC_CLAIM_PERIOD:
        filled -= CLAIM_PERIOD_ROWS

    totals = {row.key: dict.fromkeys(AMOUNT_FIELDS, 0) for row in GSTR9_ROWS}
    for key, documents in books.items():
        fields = HSN_AMOUNT_FIELDS if key in HSN_ROWS else DOCUMENT_FIELDS
        for document in documents:
            for field, name in fields.items():
                totals[key][field] += flt(document[name])

    # a reverse charge sale (5C) keeps its tax in books, which 5N must not add
    for key in TAXABLE_ONLY_ROWS:
        totals[key].update(dict.fromkeys(TAX_FIELDS, 0))

    # sub-totals and checks; a check needs both of its sides, a sub-total any one part
    for key, (added, subtracted) in TOTALS.items():
        has_parts = [part in filled for part in (*added, *subtracted)]
        if all(has_parts) if key in DIFFERENCE_ROWS else any(has_parts):
            filled.add(key)

        for field in AMOUNT_FIELDS:
            totals[key][field] = sum(totals[part][field] for part in added) - sum(
                totals[part][field] for part in subtracted
            )

    return [get_summary_row(row, totals, filled, books) for row in GSTR9_ROWS]


def get_parts(key, sign=1):
    """The rows with documents that a sub-total or check adds up, each with the sign it is added with."""
    if key not in TOTALS:
        return [(key, sign)]

    added, subtracted = TOTALS[key]
    return [part for k in added for part in get_parts(k, sign)] + [
        part for k in subtracted for part in get_parts(k, -sign)
    ]


def get_summary_row(row, totals, filled, books):
    # a section heading shows its section's total; a row books cannot fill (amendments, TRAN credits,
    # rules 37 to 39...) shows no amount, not a zero
    amounts_of = SECTION_TOTALS.get(row.key) if row.key in HEADINGS else row.key
    summary_row = {
        **row._asdict(),
        "no_of_records": len(books.get(row.key, ())),
        "is_books_row": row.key in filled or row.key in HEADINGS,
        **dict.fromkeys(AMOUNT_FIELDS),
    }

    if amounts_of not in filled:
        return summary_row

    summary_row.update({field: flt(value, 2) for field, value in totals[amounts_of].items()})

    if row.key.startswith(TAX_ONLY_ROWS):
        summary_row[ItemField.TAXABLE_VALUE] = None

    if row.key in TAXABLE_ONLY_ROWS:
        summary_row.update(dict.fromkeys(TAX_FIELDS))

    return summary_row
