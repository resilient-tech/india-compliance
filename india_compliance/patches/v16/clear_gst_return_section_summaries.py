import frappe

from india_compliance.gst_india.utils.gstr_utils import ReturnType


def execute():
    """
    Drop cached GST Return Log section summaries built before credit notes were
    netted in section totals (#5161). Summaries rebuild lazily from stored raw
    data on next open (ReturnAdapter.get_summaries).
    """
    frappe.db.set_value(
        "GST Return Log",
        {
            "return_type": ("in", [ReturnType.GSTR2A.value, ReturnType.GSTR2B.value]),
            "section_summary": ("is", "set"),
        },
        "section_summary",
        None,
        update_modified=False,
    )
