import frappe
from frappe import _
from frappe.model.meta import get_field_precision
from frappe.utils import flt, getdate

from india_compliance.gst_india.constants import (
    GST_TAX_TYPES,
    IMPORT_GST_CATEGORIES,
    ISD_GST_CATEGORY,
    SERVICE_HSN_PREFIX,
    VALID_HSN_LENGTHS,
)
from india_compliance.gst_india.overrides.transaction import (
    _validate_hsn_codes,
    ignore_gst_validations,
    sync_address_dependent_fields_after_submit,
    validate_mandatory_fields,
    validate_transaction,
)
from india_compliance.gst_india.utils import (
    has_gst_taxes,
    is_api_enabled,
    is_import_of_goods,
    is_import_of_services,
    update_dashboard_with_gst_logs,
    validate_invoice_number,
)
from india_compliance.gst_india.utils.e_invoice import (
    auto_generate_e_invoice,
    before_invoice_cancel,
    get_e_invoice_info,
    validate_fields_and_set_status_for_e_invoice,
)
from india_compliance.gst_india.utils.e_waybill import get_e_waybill_info
from india_compliance.gst_india.utils.itc_claim import (
    _is_gstr3b_filed,
    format_period,
    set_or_validate_itc_claim_period,
    validate_itc_claim_period_on_update_after_submit,
)


def onload(doc, method=None):
    if doc.docstatus == 1 and doc.is_boe_applicable:
        doc.set_onload(
            "has_pending_boe_qty",
            any(item.pending_boe_qty > 0 for item in doc.items),
        )

    if not (doc.get("ewaybill") or doc.get("irn")):
        return

    gst_settings = frappe.get_cached_doc("GST Settings")

    if not is_api_enabled(gst_settings):
        return

    if (
        doc.get("ewaybill")
        and gst_settings.enable_e_waybill
        and (gst_settings.enable_e_waybill_from_pi or gst_settings.auto_cancel_e_waybill)
        and (e_waybill_info := get_e_waybill_info(doc))
    ):
        doc.set_onload("e_waybill_info", e_waybill_info)

    if gst_settings.enable_e_invoice and doc.get("irn") and (e_invoice_info := get_e_invoice_info(doc)):
        doc.set_onload("e_invoice_info", e_invoice_info)


def validate(doc, method=None):
    if validate_transaction(doc) is False:
        return

    validate_hsn_codes(doc)
    set_ineligibility_reason(doc)
    set_itc_classification(doc)
    set_boe_applicability(doc)
    set_is_isd_applicable(doc)
    notify_isd_invoice_creation(doc)
    notify_goods_in_isd_invoice(doc)
    validate_reverse_charge(doc)
    validate_supplier_invoice_number(doc)
    validate_with_inward_supply(doc)
    set_or_validate_itc_claim_period(doc)
    set_reconciliation_status(doc)
    set_pending_boe_qty(doc)
    validate_fields_and_set_status_for_e_invoice(doc)

    if doc.is_reverse_charge and not doc.supplier_gstin:
        validate_invoice_number(doc)


def on_submit(doc, method=None):
    gst_settings = frappe.get_cached_doc("GST Settings")
    if is_api_enabled(gst_settings):
        auto_generate_e_invoice(doc, gst_settings)


def before_cancel(doc, method=None):
    validate_gstr3b_filed_for_cancel(doc)

    if not (doc.get("irn") or doc.get("ewaybill")):
        return

    before_invoice_cancel(doc)


def validate_gstr3b_filed_for_cancel(doc):
    """Block cancelling a Purchase Invoice once GSTR-3B is filed for its posting period (#4375)."""
    if not doc.company_gstin:
        return

    gst_settings = frappe.get_cached_doc("GST Settings")
    if gst_settings.role_allowed_to_modify in frappe.get_roles() or frappe.session.user == "Administrator":
        return

    # Quarterly filers file against the quarter-end period (e.g. Apr-Jun as 062026),
    # so the invoice month alone misses the first two months of the quarter
    posting_date = getdate(doc.posting_date)
    quarter_end_month = ((posting_date.month - 1) // 3 + 1) * 3
    periods = {format_period(posting_date), f"{quarter_end_month:02d}{posting_date.year}"}
    filed_period = next((p for p in periods if _is_gstr3b_filed(doc.company_gstin, p)), None)

    if filed_period:
        frappe.throw(
            _("You are not allowed to cancel {0} as GSTR-3B has been filed for the period {1}").format(
                doc.doctype, frappe.bold(filed_period)
            ),
            title=_("Restricted Changes"),
        )


def before_update_after_submit(doc, method=None):
    sync_address_dependent_fields_after_submit(doc)

    if ignore_gst_validations(doc):
        return

    validate_itc_claim_period_on_update_after_submit(doc)


def on_cancel(doc, method=None):
    frappe.db.set_value(
        "GST Inward Supply",
        {"link_doctype": "Purchase Invoice", "link_name": doc.name},
        {
            "match_status": "",
            "link_name": "",
            "link_doctype": "",
            "action": "No Action",
        },
    )


def set_reconciliation_status(doc):
    reconciliation_status = "Not Applicable"

    if is_b2b_invoice(doc):
        reconciliation_status = "Unreconciled"

    doc.reconciliation_status = reconciliation_status


def set_pending_boe_qty(doc):
    for item in doc.items:
        item.pending_boe_qty = item.qty if doc.is_boe_applicable else 0


def set_boe_applicability(doc):
    boe_applicability = 0

    if doc.itc_classification == "Import Of Goods" and not has_gst_taxes(doc):
        boe_applicability = 1

    if doc.is_boe_applicable == boe_applicability:
        return

    doc.is_boe_applicable = boe_applicability
    frappe.msgprint(
        _("Bill of Entry can {0} for this invoice.").format(
            _("be generated") if boe_applicability else _("not be generated")
        ),
        alert=True,
        indicator="blue",
    )


def set_is_isd_applicable(doc):
    doc.is_isd_applicable = 0

    if (
        doc.is_reverse_charge
        or doc.is_opening == "Yes"
        or doc.ineligibility_reason == "ITC restricted due to PoS rules"
    ):
        return

    gst_category = frappe.db.get_value("Address", doc.billing_address, "gst_category")
    if gst_category == ISD_GST_CATEGORY:
        doc.is_isd_applicable = 1


def is_b2b_invoice(doc):
    return not (
        doc.supplier_gstin in ["", None]
        or doc.gst_category in ["Registered Composition", "Unregistered", "Overseas"]
        or doc.supplier_gstin == doc.company_gstin
        or doc.is_opening == "Yes"
    )


def set_itc_classification(doc):
    # If the document contains single goods item then it will be categorized as Import of Goods,
    if is_import_of_goods(doc):
        doc.itc_classification = "Import Of Goods"
    elif is_import_of_services(doc):
        doc.itc_classification = "Import Of Service"
    elif doc.is_reverse_charge:
        doc.itc_classification = "ITC on Reverse Charge"
    elif doc.gst_category == ISD_GST_CATEGORY:
        doc.itc_classification = "Input Service Distributor"
    else:
        doc.itc_classification = "All Other ITC"


def notify_isd_invoice_creation(doc):
    """
    Credit distributed by an ISD is claimed on an ISD Recipient Invoice.
    """
    if doc.gst_category != ISD_GST_CATEGORY or not doc.is_new():
        return

    frappe.msgprint(
        _(
            "Create an {0} to claim the credit distributed by this Input Service Distributor."
            " It is no longer claimed through the Purchase Invoice."
        ).format(frappe.bold(_("ISD Recipient Invoice"))),
        indicator="orange",
    )


def notify_goods_in_isd_invoice(doc):
    if not doc.is_isd_applicable:
        return

    goods_rows = [
        [item.idx, item.item_name, item.gst_hsn_code]
        for item in doc.items
        if item.gst_hsn_code and not item.gst_hsn_code.startswith(SERVICE_HSN_PREFIX)
    ]
    if not goods_rows:
        return

    frappe.msgprint(
        [
            _("Row #{0}: {1} - {2}").format(idx, frappe.bold(item_name), frappe.bold(hsn_code))
            for idx, item_name, hsn_code in goods_rows
        ],
        title=_("Non-Service Items found in ISD applicable invoice"),
        as_list=True,
        indicator="orange",
    )


def validate_supplier_invoice_number(doc):
    if (
        doc.bill_no
        or doc.gst_category == "Unregistered"
        # drafts made by code, like a supplier Subscription, get the bill no later
        or (doc.docstatus == 0 and doc.flags.ignore_mandatory)
        or not frappe.get_cached_value("GST Settings", "GST Settings", "require_supplier_invoice_no")
    ):
        return

    frappe.throw(
        _("As per your GST Settings, Bill No is mandatory for Purchase Invoice."),
        title=_("Missing Mandatory Field"),
    )


def get_dashboard_data(data):
    transactions = data.setdefault("transactions", [])
    reference_section = next((row for row in transactions if row.get("label") == "Reference"), None)

    if reference_section is None:
        reference_section = {"label": "Reference", "items": []}
        transactions.append(reference_section)

    reference_section["items"].append("Bill of Entry")
    reference_section["items"].append("ISD Distribution Invoice")

    update_dashboard_with_gst_logs(
        "Purchase Invoice",
        data,
        "e-Waybill Log",
        "e-Invoice Log",
        "Integration Request",
        "GST Inward Supply",
    )

    return data


def validate_with_inward_supply(doc):
    if not doc.get("_inward_supply"):
        return

    mismatch_fields = {}

    taxable_value_precision = get_field_precision(
        frappe.get_meta("GST Inward Supply").get_field("taxable_value")
    )
    tax_precision = get_field_precision(frappe.get_meta("GST Inward Supply").get_field("igst"))

    for field in (
        "company",
        "company_gstin",
        "supplier_gstin",
        "bill_no",
        "bill_date",
        "is_reverse_charge",
        "place_of_supply",
    ):
        if doc.get(field) != doc._inward_supply.get(field):
            mismatch_fields[field] = doc._inward_supply.get(field)

    # mismatch for taxable_value
    taxable_value = flt(sum(item.taxable_value for item in doc.items), taxable_value_precision)
    if taxable_value != doc._inward_supply.get("taxable_value"):
        mismatch_fields["Taxable Value"] = doc._inward_supply.get("taxable_value")

    # mismatch for taxes
    for tax in GST_TAX_TYPES[:-1]:
        tax_amount = get_tax_amount(doc.taxes, tax)
        if tax == "cess":
            tax_amount += get_tax_amount(doc.taxes, "cess_non_advol")

        if flt(tax_amount, tax_precision) == doc._inward_supply.get(tax):
            continue

        mismatch_fields[tax.upper()] = doc._inward_supply.get(tax)

    if mismatch_fields:
        message = (
            "Purchase Invoice does not match with related GST Inward Supply.<br>"
            "Following values are not matching from 2A/2B: <br>"
        )
        for field, value in mismatch_fields.items():
            message += f"<br>{field}: {value}"
        frappe.msgprint(
            _(message),
            title=_("Mismatch with GST Inward Supply"),
        )
    elif doc._action == "submit":
        frappe.msgprint(
            _("Invoice matched with GST Inward Supply"),
            alert=True,
            indicator="green",
        )


def get_tax_amount(taxes, gst_tax_type):
    if not (taxes or gst_tax_type):
        return 0

    return sum(
        flt(tax.base_tax_amount_after_discount_amount) for tax in taxes if tax.gst_tax_type == gst_tax_type
    )


def set_ineligibility_reason(doc):
    doc.ineligibility_reason = get_ineligibility_reason(doc)
    show_ineligibility_alert(doc.ineligibility_reason)


def show_ineligibility_alert(ineligibility_reason):
    if not ineligibility_reason:
        return

    frappe.msgprint(
        _("ITC Ineligible: {0}").format(frappe.bold(ineligibility_reason)),
        alert=True,
        indicator="orange",
    )


def get_ineligibility_reason(doc):
    if ignore_gst_validations(doc):
        return ""

    if (
        validate_mandatory_fields(doc, ("company_gstin", "place_of_supply", "gst_category"), throw=False)
        is False
    ):
        return ""

    ineligibility_reason = ""

    for item in doc.items:
        if item.is_ineligible_for_itc:
            ineligibility_reason = "Ineligible As Per Section 17(5)"
            break

    if (
        doc.place_of_supply not in ["96-Other Countries", "97-Other Territory"]
        and doc.place_of_supply[:2] != doc.company_gstin[:2]
    ):
        ineligibility_reason = "ITC restricted due to PoS rules"

    return ineligibility_reason


def validate_reverse_charge(doc):
    if doc.itc_classification != "Import Of Goods" or not doc.is_reverse_charge:
        return

    frappe.throw(_("Reverse Charge is not applicable on Import of Goods"))


def validate_hsn_codes(doc):
    # To determine whether BOE is applicable or not.
    if doc.gst_category not in IMPORT_GST_CATEGORIES:
        return

    _validate_hsn_codes(
        doc,
        valid_hsn_length=VALID_HSN_LENGTHS,
        throw=True,
        message=_("GST HSN Code is mandatory for {0} Purchase Invoice.<br>").format(doc.gst_category),
    )
