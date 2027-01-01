# Copyright (c) 2022, Resilient Tech and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, add_years, flt, get_link_to_form

from india_compliance.gst_india.constants import ORIGINAL_VS_AMENDED
from india_compliance.gst_india.utils.itc_claim import get_gst_fy_start


class GSTInwardSupply(Document):
    def before_save(self):
        if self.classification.endswith("A"):
            self.is_amended = True

        if self.gstr_1_filing_date:
            self.gstr_1_filled = True
            self.is_supplier_return_filed = True

        if self.previous_ims_action and not self.get("ims_action"):
            self.ims_action = self.previous_ims_action

        if self.match_status != "Amended" and (self.other_return_period or self.is_amended):
            update_docs_for_amendment(self)

    def on_trash(self):
        # an original links to its amendment, which keeps the purchase match
        if self.link_doctype == "GST Inward Supply":
            return

        if self.link_doctype and self.link_name:
            frappe.db.set_value(
                self.link_doctype,
                self.link_name,
                "reconciliation_status",
                "Unreconciled",
            )


def create_inward_supply(transaction, in_sync=()):
    if name := frappe.get_value("GST Inward Supply", get_inward_supply_filters(transaction)):
        gst_inward_supply = frappe.get_doc("GST Inward Supply", name)

        if name in in_sync and transaction.previous_ims_action != gst_inward_supply.ims_action:
            # action taken on the portal
            transaction.ims_action = transaction.previous_ims_action
        else:
            preserve_pending_itc_declaration(gst_inward_supply, transaction)
    else:
        gst_inward_supply = frappe.new_doc("GST Inward Supply")

    update_reco_action(gst_inward_supply, transaction)

    gst_inward_supply.update(transaction)
    return gst_inward_supply.save(ignore_permissions=True)


def get_inward_supply_filters(transaction):
    bill_date = transaction.bill_date
    if bill_date:
        fy_start = get_gst_fy_start(bill_date)
        bill_date = ("between", (fy_start, add_days(add_years(fy_start, 1), -1)))

    filters = {
        "bill_no": transaction.bill_no,
        "bill_date": bill_date,
        "classification": transaction.classification,
        "supplier_gstin": transaction.supplier_gstin,
    }

    # doc classification
    if transaction.get("doc_type"):
        filters["doc_type"] = transaction.doc_type

    # flat records (TDS/TCS) have no bill no/date; key them by period so a later
    # period doesn't overwrite an earlier one
    if not transaction.bill_no:
        filters["sup_return_period"] = transaction.sup_return_period

    # ISD can report eligible and ineligible ITC under one invoice number
    # they should be recorded as seperate inward supplies for Purchase Reconciliation to work correctly
    if transaction.classification in ("ISD", "ISDA"):
        filters["itc_availability"] = transaction.get("itc_availability") or ("is", "not set")

    return filters


def preserve_pending_itc_declaration(existing, transaction):
    # keep our un-uploaded declaration; portal sends stale values till we upload
    if not (existing.ims_action and existing.ims_action != existing.previous_ims_action):
        return

    numeric = ("itc_reduction_required", "declared_igst", "declared_cgst", "declared_sgst", "declared_cess")
    # portal already matches ours -> nothing pending
    if all(flt(existing.get(f)) == flt(transaction.get(f)) for f in numeric) and (
        existing.get("remarks") or ""
    ) == (transaction.get("remarks") or ""):
        return

    for field in (*numeric, "remarks"):
        transaction.pop(field, None)

    # ours differs -> keep it and re-upload
    transaction["is_declaration_pending_upload"] = 1


def update_reco_action(existing, transaction):
    """
    This function updates the invoice action based on the ims_action of invoice.
    1. If invoice is "Rejected" then mark action as "Ignore" only if invoice is not matched.
    2. And copy current action to previous action.
    3. If invoice is no longer "Rejected" then copy previous action back to action.
    """
    ims_action = transaction.ims_action or existing.ims_action or transaction.previous_ims_action

    # matched, or our own IMS action is yet to be uploaded
    if existing.link_name or ims_action != transaction.previous_ims_action:
        return

    if ims_action == "Rejected":
        # ignored by an earlier download of this rejection -> keep the action to go back to
        if existing.ims_action != "Rejected" or existing.action != "Ignore":
            transaction.previous_action = existing.action
        transaction.action = "Ignore"

    elif existing.ims_action == "Rejected" and existing.action == "Ignore" and existing.previous_action:
        transaction.action = existing.previous_action


def update_previous_ims_action(transaction):
    """
    After successfull upload of IMS Invoices,
    update the ims_action taken in previous_ims_action field.
    """
    frappe.db.set_value(
        "GST Inward Supply",
        get_inward_supply_filters(transaction),
        {
            "previous_ims_action": transaction.previous_ims_action or "No Action",
            # uploaded -> declaration in sync
            "is_declaration_pending_upload": 0,
        },
    )


def update_docs_for_amendment(doc):
    fields = [
        "name",
        "match_status",
        "action",
        "link_doctype",
        "link_name",
        "sup_return_period",
    ]
    if doc.is_amended:
        original = frappe.db.get_value(
            "GST Inward Supply",
            filters={
                "bill_no": doc.original_bill_no,
                "bill_date": doc.original_bill_date,
                "supplier_gstin": doc.supplier_gstin,
                "classification": get_other_classification(doc),
            },
            fieldname=fields,
            as_dict=True,
        )
        if not original:
            # handle amendment from amendments where original is not available
            original = frappe.db.get_value(
                "GST Inward Supply",
                filters={
                    "original_bill_no": doc.original_bill_no,
                    "original_bill_date": doc.original_bill_date,
                    "supplier_gstin": doc.supplier_gstin,
                    "classification": doc.classification,
                    "name": ["!=", doc.name],
                },
                fieldname=fields,
                as_dict=True,
            )
            if not original:
                return

        # handle future amendments
        if (
            original.match_status == "Amended"
            and original.link_name
            and original.link_name != doc.name
            and doc.is_new()
        ):
            frappe.db.set_value("GST Inward Supply", original.name, "link_name", doc.name)

            # new original
            original = frappe.db.get_value("GST Inward Supply", original.link_name, fields, as_dict=True)

        if original.match_status == "Amended":
            return

        # update_original_from_amended
        frappe.db.set_value(
            "GST Inward Supply",
            original.name,
            {
                "match_status": "Amended",
                "action": "No Action",
                "link_doctype": "GST Inward Supply",
                "link_name": doc.name,
            },
        )

        # update_amended_from_original
        doc.update(
            {
                "match_status": original.match_status,
                "action": original.action,
                "link_doctype": original.link_doctype,
                "link_name": original.link_name,
            }
        )
        if not doc.other_return_period:
            doc.other_return_period = original.sup_return_period

        ensure_valid_match(doc, original)

    else:
        # Handle case where original is imported after amended
        ensure_valid_match(doc, doc)
        if doc.match_status == "Amended":
            return

        doc.update(
            {
                "match_status": "Amended",
                "action": "No Action",
            }
        )
        amended = frappe.db.get_value(
            "GST Inward Supply",
            filters={
                "original_bill_no": doc.bill_no,
                "original_bill_date": doc.bill_date,
                "supplier_gstin": doc.supplier_gstin,
                "classification": get_other_classification(doc),
            },
            fieldname=fields,
            as_dict=True,
        )

        if not amended:
            return

        # update_original_from_amended
        doc.update(
            {
                "link_doctype": "GST Inward Supply",
                "link_name": amended.name,
            }
        )


def ensure_valid_match(doc, original):
    """
    Where receiver GSTIN is amended, company cannot claim credit for the original document.
    """

    if doc.amendment_type != "Receiver GSTIN Amended":
        return

    if original.link_doctype:
        frappe.msgprint(
            _(
                "You have claimend credit for {0} {1}  against GST Inward Supply {2} where receiver GSTIN is amended. The same has been reversed."
            ).format(
                original.link_doctype,
                get_link_to_form(original.link_doctype, original.link_name),
                get_link_to_form("GST Inward Supply", original.name),
            ),
            title=_("Invalid Match"),
        )

    doc.update(
        {
            "match_status": "Amended",
            "action": "No Action",
            "link_doctype": None,
            "link_name": None,
        }
    )


def get_other_classification(doc):
    if doc.is_amended:
        for row in ORIGINAL_VS_AMENDED:
            if row["original"] in doc.classification:
                return row["original"]

    for row in ORIGINAL_VS_AMENDED:
        if row["original"] == doc.classification:
            return row["amended"] or row["original"]
