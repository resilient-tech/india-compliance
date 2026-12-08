import frappe
from frappe.query_builder.functions import IfNull

from india_compliance.gst_india.constants import (
    OUT_OF_SCOPE_OPENING_ENTRY,
    OUT_OF_SCOPE_SAME_GSTIN,
)

PARTY_GSTIN_FIELDS = {
    "Sales Invoice": "billing_address_gstin",
    "Purchase Invoice": "supplier_gstin",
}


def execute():
    """Tick Out of Scope of GST on past opening and same-GSTIN invoices, as a save now does."""
    companies = frappe.get_all("Company", {"country": "India"}, pluck="name")
    if not companies:
        return

    for doctype, party_gstin_field in PARTY_GSTIN_FIELDS.items():
        doc = frappe.qb.DocType(doctype)
        rules = {
            OUT_OF_SCOPE_OPENING_ENTRY: doc.is_opening == "Yes",
            OUT_OF_SCOPE_SAME_GSTIN: (IfNull(doc.company_gstin, "") != "")
            & (doc.company_gstin == doc[party_gstin_field]),
        }

        # opening first, as on save; a reason already set stays
        for reason, condition in rules.items():
            (
                frappe.qb.update(doc)
                .set(doc.is_out_of_scope_of_gst, 1)
                .set(doc.out_of_scope_reason, reason)
                .where(doc.company.isin(companies))
                .where(IfNull(doc.out_of_scope_reason, "") == "")
                .where(condition)
            ).run()
