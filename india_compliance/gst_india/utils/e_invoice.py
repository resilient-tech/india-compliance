import json

import frappe
import jwt
from frappe import _
from frappe.desk.form.load import run_onload
from frappe.model.document import Document
from frappe.utils import (
    add_days,
    add_to_date,
    cstr,
    flt,
    format_date,
    get_datetime,
    getdate,
    random_string,
)

from india_compliance.exceptions import (
    AlreadyGeneratedError,
    GSPServerError,
    InvalidAuthTokenError,
    NotApplicableError,
)
from india_compliance.gst_india.api_classes.nic.e_invoice import EInvoiceAPI
from india_compliance.gst_india.api_classes.taxpayer_base import otp_handler
from india_compliance.gst_india.api_classes.taxpayer_e_invoice import (
    EInvoiceAPI as TaxpayerEInvoiceAPI,
)
from india_compliance.gst_india.constants import (
    CURRENCY_CODES,
    EXPORT_TYPES,
    GST_CATEGORIES,
    GSTIN_FORMAT,
    PORT_CODES,
    SERVICE_HSN_PREFIX,
    TAXABLE_GST_TREATMENTS,
    VALID_HSN_LENGTHS,
)
from india_compliance.gst_india.constants.e_invoice import (
    CANCEL_REASON_CODES,
    E_INVOICE_DOCTYPES,
    ITEM_LIMIT,
    RCM_SUPPLY_TYPES,
)
from india_compliance.gst_india.constants.e_waybill import (
    ADDRESS_FIELDS,
    ADDRESS_GSTIN_FIELD_MAP,
    SANDBOX_OTHER_PARTY,
    SANDBOX_SHIP_TO,
    SANDBOX_USER,
)
from india_compliance.gst_india.doctype.gst_settings.gst_settings import (
    get_e_invoice_applicability_date,
)
from india_compliance.gst_india.overrides.transaction import (
    ADDRESS_DEPENDENT_FIELDS,
    _validate_hsn_codes,
    ignore_gst_validations,
    validate_mandatory_fields,
)
from india_compliance.gst_india.utils import (
    are_goods_supplied,
    clear_server_down,
    commit,
    enqueue_portal_action,
    get_changed_fields,
    get_validated_country_code,
    handle_server_errors,
    has_changed,
    is_api_enabled,
    is_foreign_doc,
    is_overseas_doc,
    is_server_down,
    is_ship_to_gstin_applicable,
    load_doc,
    notify_user,
    parse_datetime,
    portal_is_busy,
    rollback_and_set_einvoice_status,
    run_after_response_or_enqueue,
    run_or_report_failure,
    throw_server_down,
    update_onload,
    validate_invoice_number,
)
from india_compliance.gst_india.utils.e_waybill import (
    _cancel_e_waybill,
    _get_e_waybill_threshold,
    auto_cancel_e_waybill,
    can_auto_cancel_e_waybill,
    generate_pending_e_waybills,
    get_address_map,
    log_and_process_e_waybill_generation,
)
from india_compliance.gst_india.utils.transaction_data import GSTTransactionData


@frappe.whitelist()
def enqueue_bulk_e_invoice_generation(docnames: str):
    """
    Enqueue bulk generation of e-Invoices for the given Sales Invoices.
    """

    frappe.has_permission("Sales Invoice", "submit", throw=True)

    gst_settings = frappe.get_cached_doc("GST Settings")
    if not is_api_enabled(gst_settings) or not gst_settings.enable_e_invoice:
        frappe.throw(_("Please enable e-Invoicing in GST Settings first"))

    docnames = frappe.parse_json(docnames) if docnames.startswith("[") else [docnames]
    rq_job = frappe.enqueue(
        "india_compliance.gst_india.utils.e_invoice.generate_e_invoices",
        queue="short" if len(docnames) < 5 else "long",
        timeout=len(docnames) * 240,  # 4 mins per e-Invoice
        docnames=docnames,
    )

    return rq_job.id


def generate_e_invoices(docnames, doctype="Sales Invoice"):
    """
    Bulk generate e-Invoices for the given invoices.
    Permission checks are done in the `generate_e_invoice` function.
    """

    frappe.flags.in_bulk_generation = True

    for docname in docnames:
        run_or_report_failure(
            generate_e_invoice,
            doctype,
            docname,
            _("e-Invoice generation failed"),
            doctype=doctype,
            docname=docname,
        )


@frappe.whitelist()
def generate_e_invoice(docname: str, throw: bool = True, doctype: str = "Sales Invoice"):
    """Permission check not required as load_doc checks permissions."""
    validate_e_invoice_doctype(doctype)
    doc = load_doc(doctype, docname, "submit")

    settings = frappe.get_cached_doc("GST Settings")

    try:
        if doc.irn:
            frappe.throw(
                _("e-Invoice has already been generated for {0} {1}").format(
                    _(doc.doctype), frappe.bold(doc.name)
                ),
                exc=AlreadyGeneratedError,
            )

        if (
            settings.e_invoice_reporting_time_limit_days
            and not (settings.sandbox_mode and doc.doctype == "Purchase Invoice")
            and getdate() > add_to_date(doc.posting_date, days=settings.e_invoice_reporting_time_limit_days)
        ):
            frappe.throw(
                _(
                    "e-Invoice cannot be generated because the posting date exceeds the reporting time limit of {0} days as specified in GST Settings."
                ).format(settings.e_invoice_reporting_time_limit_days),
            )

        data = EInvoiceData(doc).get_data()

        # after the real checks, so an outage doesn't mask a genuine error
        if is_server_down("e-Invoice"):
            throw_server_down()

        if portal_is_busy():
            return enqueue_portal_action(
                generate_e_invoice,
                doc,
                _("e-Invoice generation failed"),
                docname=docname,
                throw=False,
                doctype=doctype,
            )

        api = EInvoiceAPI.create(doc)
        result = api.generate_irn(data)

        # Handle Duplicate IRN
        if result.InfCd == "DUPIRN":
            current_gstin = data.get("BuyerDtls").get("Gstin")
            current_invoice_amount = data.get("ValDtls").get("TotInvVal")

            return handle_duplicate_irn_error(
                irn_data=result.Desc,
                current_gstin=current_gstin,
                current_invoice_amount=current_invoice_amount,
                doc=doc,
            )

        # Handle Invalid GSTIN Error
        if result.error_code in ("3028", "3029", "3001"):
            if result.error_code == "3001":
                gstin = data.get("BuyerDtls").get("Gstin")
            else:
                match = GSTIN_FORMAT.search(result.error_message)
                if not match:
                    frappe.throw(
                        _("Could not identify GSTIN from error: {0}").format(
                            result.error_message or _("Unknown error")
                        )
                    )

                gstin = match.group()

            response = api.sync_gstin_info(gstin)

            if response.Status != "ACT":
                frappe.throw(result.error_message, title=_("Error Generating e-Invoice"))

            result = api.generate_irn(data)

        if not result.Irn:
            frappe.throw(_("e-Invoice generation failed"))

    except GSPServerError as e:
        handle_server_errors(settings, doc, "e-Invoice", e)
        return

    except AlreadyGeneratedError as e:
        if throw:
            raise

        frappe.clear_last_message()
        notify_user(str(e), _("Warning"), indicator="yellow", alert=True)
        return

    except NotApplicableError as e:
        rollback_and_set_einvoice_status(doc, "Not Applicable")

        if throw:
            raise

        frappe.clear_last_message()
        notify_user(str(e), _("e-Invoice Not Applicable"), doc=doc)
        return

    except (frappe.ValidationError, frappe.MandatoryError) as e:
        rollback_and_set_einvoice_status(doc, "Failed")

        if throw:
            raise

        frappe.clear_last_message()
        notify_user(
            _(
                "e-Invoice auto-generation failed with error:<br>{0}<br><br>"
                "Please rectify this issue and generate e-Invoice manually."
            ).format(str(e)),
            _("Error Generating e-Invoice"),
            indicator="red",
            doc=doc,
        )
        return

    except Exception:
        rollback_and_set_einvoice_status(doc, "Failed")
        raise

    return log_and_process_e_invoice_generation(doc, result, api.sandbox_mode)


@frappe.whitelist()
def enqueue_generate_e_invoice(docname: str, doctype: str = "Sales Invoice"):
    """Queue manual e-Invoice generation in the background (#4845).

    Permission check not required as load_doc checks permissions.
    """
    validate_e_invoice_doctype(doctype)
    doc = load_doc(doctype, docname, "submit")

    run_after_response_or_enqueue(
        _generate_e_invoice_in_background,
        doc,
        _("e-Invoice generation failed"),
        docname=docname,
        doctype=doctype,
    )
    frappe.msgprint(_("e-Invoice generation will complete in the background shortly."), alert=True)


def _generate_e_invoice_in_background(docname: str, doctype: str = "Sales Invoice"):
    """Generate an e-Invoice in a job, continuing duplicate-IRN handling (#4845).

    generate_e_invoice returns a 2283 continuation payload (instead of raising)
    when a duplicate IRN is older than two days and its details can only be
    fetched from the GST Portal. The dialog used to continue that payload via
    taxpayer_api; in a job there is no browser to prompt for OTP, so continue
    server-side and, if the taxpayer session still needs OTP authentication,
    fail loudly (Error Log + alert) instead of silently dropping the IRN.
    """
    # throw=True so validation failures reach run_or_report_failure's Error Log
    # instead of the auto-generation "generate manually" path
    result = generate_e_invoice(docname=docname, throw=True, doctype=doctype)

    if not (isinstance(result, dict) and result.get("error_code") == "2283"):
        return result

    def fail_with_alert(message):
        # run_or_report_failure alerts only the generic failure text, so send
        # the actionable guidance to the user ourselves before throwing
        notify_user(message, indicator="red", alert=True)
        frappe.throw(message)

    otp_message = _(
        "An e-Invoice already exists for this document, but its details are older than two days"
        " and can only be fetched from the GST Portal after OTP authentication."
        " Please authenticate the OTP (any taxpayer-portal action prompts for it)"
        " and generate the e-Invoice again."
    )

    try:
        continued = handle_duplicate_irn_error(
            irn_data=result.get("irn_data"),
            current_gstin=result.get("current_gstin"),
            current_invoice_amount=result.get("current_invoice_amount"),
            docname=result.get("docname") or docname,
            taxpayer_api=True,
            doctype=result.get("doctype") or doctype,
        )
    except InvalidAuthTokenError:
        # a worker without a taxpayer auth token cannot be prompted for OTP;
        # surface the same actionable message instead of a generic failure
        fail_with_alert(otp_message)

    if isinstance(continued, dict) and continued.get("error_type") in ("otp_requested", "invalid_otp"):
        fail_with_alert(otp_message)

    if isinstance(continued, dict) and continued.get("error_code") == "2283":
        fail_with_alert(
            _(
                "An e-Invoice already exists for this document, but its details could not be fetched"
                " from the GST Portal. Please try generating the e-Invoice again."
            )
        )

    return continued


@frappe.whitelist()
@otp_handler
def handle_duplicate_irn_error(
    irn_data: str | dict | frappe._dict,
    current_gstin: str,
    current_invoice_amount: float,
    doc: str | dict | Document | None = None,
    docname: str | None = None,
    taxpayer_api: bool = False,
    doctype: str = "Sales Invoice",
):
    """
    Handle Duplicate IRN errors by fetching the IRN details and comparing with the current invoice.

    Steps:
    1. Fetch IRN details using the IRN number using e-Invoice API.
    2. If the IRN details cannot be fetched, fetch the IRN details from the GST Portal.
    3. Compare the buyer GSTIN and invoice amount with the current invoice and throw an error if they don't match.
    """

    if isinstance(irn_data, str):
        irn_data = json.loads(irn_data, object_hook=frappe._dict)
        current_invoice_amount = flt(current_invoice_amount)
    elif isinstance(irn_data, dict):
        irn_data = frappe._dict(irn_data)

    if doc and not isinstance(doc, Document):
        doc = None  # To avoid doc injection

    validate_e_invoice_doctype(doctype)
    doc = doc or load_doc(doctype, docname, "submit")

    if taxpayer_api:
        api = TaxpayerEInvoiceAPI(doc)
        response = api.get_irn_details(irn_data.Irn)
        response = frappe._dict(response.data or response.error)

    else:
        api = EInvoiceAPI.create(doc)
        response = api.get_e_invoice_by_irn(irn_data.Irn)

    # Handle error 2283:
    # IRN details cannot be provided as it is generated more than 2 days ago
    if response.error_code == "2283" and api.settings.fetch_e_invoice_details_from_gst_portal:
        response.update(
            {
                "irn_data": irn_data,
                "current_gstin": current_gstin,
                "current_invoice_amount": current_invoice_amount,
                "docname": doc.name,
                "doctype": doc.doctype,
                "taxpayer_api": True,
            }
        )

        return response

    if signed_data := response.SignedInvoice:
        verify_e_invoice_details(current_gstin, current_invoice_amount, signed_data, doc.doctype)

    if response.error_code:
        response = irn_data

    if not response.Irn:
        frappe.throw(_("e-Invoice generation failed"))

    return log_and_process_e_invoice_generation(doc, response, api.sandbox_mode)


def verify_e_invoice_details(current_gstin, current_invoice_amount, signed_data, doctype):
    invoice_data = json.loads(jwt.decode(signed_data, options={"verify_signature": False})["data"])

    previous_gstin = invoice_data.get("BuyerDtls").get("Gstin")
    previous_invoice_amount = invoice_data.get("ValDtls").get("TotInvVal")

    error_message = ""
    if previous_gstin != current_gstin:
        # the buyer is the bill-to party; name the GSTIN field the user sees on this doctype
        buyer_gstin_field = ADDRESS_GSTIN_FIELD_MAP[ADDRESS_FIELDS[doctype]["bill_to"]]
        error_message += _("<li>{0} (Previous: {1}).</li>").format(
            _(frappe.get_meta(doctype).get_label(buyer_gstin_field)), frappe.bold(previous_gstin)
        )

    if previous_invoice_amount != current_invoice_amount:
        previous_invoice_amount_formatted = frappe.format_value(
            previous_invoice_amount, currency=frappe.db.get_default("currency")
        )

        error_message += _("<li>Invoice amount (Previous: {0}).</li>").format(
            frappe.bold(previous_invoice_amount_formatted)
        )

    if error_message:
        frappe.throw(
            _(
                "An e-Invoice already exists for Invoice No {0}, but with different details compared to the current Invoice:<br>{1}"
                "Hence, the IRN number is not updated against current Invoice."
                "<br><br>Corrective Steps:<br><br>"
                "<li>Generate a new Invoice for the same transaction.</li>"
                "<li>Try cancelling e-Invoice from e-Invoice portal if possible. Alternatively, clear/update e-Invoice as posted automatically in GSTR-1.</li>"
            ).format(
                frappe.bold(invoice_data.get("DocDtls").get("No")),
                error_message,
            ),
        )


def log_and_process_e_invoice_generation(doc, result, sandbox_mode=False, message=None):
    """
    Load and process the e-Invoice generation result.
    """

    doc.db_set(
        {
            "irn": result.Irn,
            "einvoice_status": result.get("einvoice_status") or "Generated",
        }
    )
    doc.save_version()

    invoice_data = None
    if result.SignedInvoice:
        decoded_invoice = json.loads(
            jwt.decode(result.SignedInvoice, options={"verify_signature": False})["data"]
        )
        invoice_data = frappe.as_json(decoded_invoice, indent=4)

    log_e_invoice(
        doc,
        {
            "irn": doc.irn,
            "reference_doctype": doc.doctype,
            "reference_name": doc.name,
            "acknowledgement_number": result.AckNo,
            "acknowledged_on": parse_datetime(result.AckDt),
            "signed_invoice": result.SignedInvoice,
            "signed_qr_code": result.SignedQRCode,
            "invoice_data": invoice_data,
            "is_generated_in_sandbox_mode": sandbox_mode,
        },
    )

    if result.EwbNo:
        doc.load_doc_before_save()
        log_and_process_e_waybill_generation(doc, result, with_irn=True)

    return notify_user(
        message or _("e-Invoice generated successfully"), indicator="green", alert=True, doc=doc
    )


@frappe.whitelist()
def cancel_e_invoice(docname: str, values: str | dict | frappe._dict, doctype: str = "Sales Invoice"):
    validate_e_invoice_doctype(doctype)
    doc = load_doc(doctype, docname, "cancel")
    values = frappe.parse_json(values)

    _cancel_e_invoice(doc, values)


@frappe.whitelist()
def enqueue_cancel_e_invoice(docname: str, values: str | dict | frappe._dict, doctype: str = "Sales Invoice"):
    """Queue manual e-Invoice cancellation in the background (#4845).

    Permission check not required as load_doc checks permissions.
    The before-document-cancellation flow keeps using synchronous cancel_e_invoice.
    """
    validate_e_invoice_doctype(doctype)
    doc = load_doc(doctype, docname, "cancel")
    run_after_response_or_enqueue(
        cancel_e_invoice,
        doc,
        _("e-Invoice cancellation failed"),
        docname=docname,
        values=frappe.as_json(frappe.parse_json(values)),
        doctype=doctype,
    )
    frappe.msgprint(_("e-Invoice cancellation will complete in the background shortly."), alert=True)


def _cancel_e_invoice(doc, values):
    validate_if_e_invoice_can_be_cancelled(doc)

    if doc.get("ewaybill"):
        _cancel_e_waybill(doc, values)

        commit()  # e-Waybill gone from portal for good: a later IRN failure can't undo it
        doc.load_doc_before_save()

    data = {
        "Irn": doc.irn,
        "Cnlrsn": CANCEL_REASON_CODES[values.reason],
        "Cnlrem": values.remark if values.remark else values.reason,
    }

    result = EInvoiceAPI.create(doc).cancel_irn(data)

    log_and_process_e_invoice_cancellation(doc, values, result, _("e-Invoice cancelled successfully"))


def log_and_process_e_invoice_cancellation(doc, values, result, message):
    log_e_invoice(
        doc,
        {
            "name": doc.irn,
            "is_cancelled": 1,
            "cancel_reason_code": values.reason,
            "cancel_remark": values.remark or values.reason,
            "cancelled_on": (
                get_datetime()  # Fallback to handle already cancelled IRN
                if result.error_code == "9999"
                else parse_datetime(result.CancelDate)
            ),
        },
    )

    doc.db_set(
        {
            "einvoice_status": result.get("einvoice_status") or "Cancelled",
            "irn": "",
        }
    )
    doc.save_version()

    return notify_user(message, indicator="green", alert=True, doc=doc)


@frappe.whitelist()
def mark_e_invoice_as_generated(doctype: str, docname: str, values: str | dict | frappe._dict):
    validate_e_invoice_doctype(doctype)
    doc = load_doc(doctype, docname, "submit")

    values = frappe.parse_json(values)
    result = frappe._dict(
        {
            "Irn": values.irn,
            "AckDt": values.ack_dt,
            "AckNo": values.ack_no,
            "einvoice_status": "Manually Generated",
        }
    )

    return log_and_process_e_invoice_generation(doc, result, message=_("e-Invoice updated successfully"))


@frappe.whitelist()
def mark_e_invoice_as_cancelled(doctype: str, docname: str, values: str | dict | frappe._dict):
    validate_e_invoice_doctype(doctype)
    doc = load_doc(doctype, docname, "cancel")

    if doc.docstatus != 2:
        return

    values = frappe.parse_json(values)
    result = frappe._dict(
        {
            "CancelDate": values.cancelled_on,
            "einvoice_status": "Manually Cancelled",
        }
    )

    log_and_process_e_invoice_cancellation(
        doc, values, result, _("e-Invoice marked as cancelled successfully")
    )


def log_e_invoice(doc, log_data):
    #  fallback to IRN to avoid duplicate entry error
    log_name = log_data.pop("name", log_data.get("irn"))
    try:
        log = frappe.get_doc("e-Invoice Log", log_name)
    except frappe.DoesNotExistError:
        log = frappe.new_doc("e-Invoice Log")
        frappe.clear_last_message()

    log.update(log_data)
    log.save(ignore_permissions=True)

    update_onload(doc, "e_invoice_info", log_data)


def validate_e_invoice_doctype(doctype):
    # before load_doc: other doctypes have no irn field to read
    if doctype not in E_INVOICE_DOCTYPES:
        frappe.throw(
            _("{0} is not supported for e-Invoice actions").format(doctype),
            title=_("Unsupported DocType"),
            exc=NotApplicableError,
        )


# Law: Rule 48(4) CGST Rules; Notfn 04/2026-CT dt 26.10.2026, w.e.f. 01.01.2027
def is_rcm_self_invoice(doc):
    return bool(
        doc.doctype == "Purchase Invoice"
        and doc.is_reverse_charge
        and not doc.supplier_gstin
        and doc.is_opening != "Yes"
    )


def get_party_address_field(doc):
    # customer address on a Sales Invoice; the supplier (the seller) on a self-invoice.
    # The company address needs no e-Invoice check: every GST invoice already requires it.
    return ADDRESS_FIELDS[doc.doctype]["bill_from" if is_rcm_self_invoice(doc) else "bill_to"]


def validate_e_invoice_applicability(doc, gst_settings=None, throw=True):
    def _throw(error, exc=NotApplicableError):
        if throw:
            frappe.throw(error, exc=exc)

    if doc.irn:
        return _throw(
            _("e-Invoice has already been generated for {0} {1}").format(
                _(doc.doctype), frappe.bold(doc.name)
            ),
            exc=AlreadyGeneratedError,
        )

    if not gst_settings:
        gst_settings = frappe.get_cached_doc("GST Settings")

    if doc.doctype == "Purchase Invoice":
        if not is_rcm_self_invoice(doc):
            return _throw(
                _(
                    "e-Invoice is applicable only for reverse charge Purchase Invoices"
                    " from unregistered suppliers or for import of services"
                )
            )

    elif doc.company_gstin == doc.billing_address_gstin:
        return _throw(_("e-Invoice is not applicable for invoices with same company and billing GSTIN"))

    elif not (doc.place_of_supply == "96-Other Countries" or doc.billing_address_gstin):
        return _throw(_("e-Invoice is not applicable for B2C invoices"))

    if not gst_settings.enable_e_invoice:
        return _throw(_("e-Invoice is not enabled in GST Settings"))

    if gst_settings.nil_exempt_e_invoice_treatment == "Do Not Generate" and not any(
        item.gst_treatment in TAXABLE_GST_TREATMENTS for item in doc.items
    ):
        return _throw(
            _(
                "GST Settings for e-Invoice for non-taxable items set as `Do Not Generate`. "
                "Hence e-Invoice is not applicable for this invoice as all items are non-taxable."
            ),
            exc=NotApplicableError,
        )

    applicability_date = get_e_invoice_applicability_date(doc.company, gst_settings, throw, doc.doctype)

    if not applicability_date:
        return _throw(_("e-Invoice is not applicable for company {0}").format(doc.company))

    # NIC sandbox gives a self-invoice an IRN for any date
    if gst_settings.sandbox_mode and doc.doctype == "Purchase Invoice":
        return True

    if getdate(applicability_date) > getdate(doc.posting_date):
        return _throw(
            _("e-Invoice is not applicable for invoices before {0} as per your GST Settings").format(
                frappe.bold(format_date(applicability_date))
            )
        )

    return True


def validate_fields_and_set_status_for_e_invoice(doc, gst_settings=None):
    if doc.docstatus == 2:
        if doc.irn:
            doc.einvoice_status = "Pending Cancellation"

        return

    if not gst_settings:
        gst_settings = frappe.get_cached_doc("GST Settings")

    if not gst_settings.enable_e_invoice or not validate_e_invoice_applicability(
        doc, gst_settings=gst_settings, throw=False
    ):
        doc.einvoice_status = "Not Applicable"
        return

    is_self_invoice = is_rcm_self_invoice(doc)
    party_address_field = get_party_address_field(doc)

    if is_self_invoice and not validate_invoice_number(doc, throw=False):
        frappe.throw(
            _(
                "Transaction Name must be 16 characters or fewer, start with a letter or digit and"
                " contain only letters, digits, dash (-) and slash (/) to generate an e-Invoice"
            ),
            title=_("Invalid GST Transaction Name"),
        )

    validate_mandatory_fields(
        doc,
        party_address_field,
        _("{0} is a mandatory field for generating e-Invoices"),
    )

    # Mandatory for e-Invoice before save
    _validate_hsn_codes(
        doc,
        valid_hsn_length=VALID_HSN_LENGTHS,
        message=_("Since HSN/SAC Code is mandatory for generating e-Invoices.<br>"),
    )

    # RCMIMP sends the supplier's country on every item
    if is_foreign_doc(doc) or (is_self_invoice and doc.gst_category == "Overseas"):
        country = frappe.db.get_value("Address", doc.get(party_address_field), "country")
        get_validated_country_code(country)

    if doc.docstatus == 1 and not doc.irn:
        doc.einvoice_status = "Pending"


def set_e_invoice_status_after_submit(doc, method=None):
    # the party address can change after submit: decide the status again, as a save does
    if ignore_gst_validations(doc) or doc.irn:
        return

    # a cancelled IRN stays on record
    if doc.einvoice_status in ("Cancelled", "Manually Cancelled"):
        return

    if not (get_changed_fields(doc, ADDRESS_DEPENDENT_FIELDS) or has_changed(doc, "place_of_supply")):
        return

    previous_status = doc.einvoice_status
    validate_fields_and_set_status_for_e_invoice(doc)

    # Failed and Auto-Retry stay while the invoice still needs an e-Invoice
    if doc.einvoice_status == "Pending" and previous_status in ("Failed", "Auto-Retry"):
        doc.einvoice_status = previous_status

    doc.db_set("einvoice_status", doc.einvoice_status)


def before_invoice_cancel(doc):
    run_onload(doc)  # Load e-Waybill and e-Invoice info
    validate_cancellation_based_on_e_invoice(doc)
    cancel_e_waybill_e_invoice(doc)

    if not ignore_gst_validations(doc):
        validate_fields_and_set_status_for_e_invoice(doc)


def validate_cancellation_based_on_e_invoice(doc):
    if not doc.irn:
        return

    cannot_be_cancelled = validate_if_e_invoice_can_be_cancelled(doc, throw=False) is False
    restrict_cancel = frappe.db.get_single_value("GST Settings", "restrict_cancel_if_e_invoice_final")

    if cannot_be_cancelled and restrict_cancel:
        frappe.throw(
            _(
                "This document cannot be cancelled because the associated e-Invoice is not cancellable. <br><br>Please create a return against it instead."
            )
        )


def auto_generate_e_invoice(doc, gst_settings):
    """Queue the IRN on submit when the settings ask for it; True when queued."""
    # applicability is settled in validate: the status says what is still pending
    if not (gst_settings.auto_generate_e_invoice and doc.einvoice_status == "Pending"):
        return False

    run_after_response_or_enqueue(
        generate_e_invoice,
        doc,
        _("e-Invoice generation failed"),
        doctype=doc.doctype,
        docname=doc.name,
        throw=False,
    )
    return True


def cancel_e_waybill_e_invoice(doc, method=None):
    """portal cancel can't be undone -> only once the invoice cancel is saved."""
    gst_settings = frappe.get_cached_doc("GST Settings")
    if not is_api_enabled(gst_settings):
        return

    if can_auto_cancel_e_invoice(doc, gst_settings) or can_auto_cancel_e_waybill(doc, gst_settings):
        run_after_response_or_enqueue(
            auto_cancel_e_invoice_e_waybill,
            doc,
            _("e-Invoice / e-Waybill cancellation failed"),
            docname=doc.name,
            doctype=doc.doctype,
        )


def validate_if_e_invoice_can_be_cancelled(doc, throw=True):
    if not doc.irn:
        frappe.throw(_("IRN not found"), title=_("Error Cancelling e-Invoice"))

    # this works because we do run_onload in load_doc above
    acknowledged_on = doc.get_onload().get("e_invoice_info", {}).get("acknowledged_on")

    if (
        not acknowledged_on
        or add_to_date(get_datetime(acknowledged_on), days=1, as_datetime=True) < get_datetime()
    ):
        if not throw:
            return False

        frappe.throw(_("e-Invoice can only be cancelled upto 24 hours after it is generated"))


def retry_e_invoice_e_waybill_generation():
    settings = frappe.get_cached_doc("GST Settings")

    if settings.sandbox_mode and not frappe.flags.in_test:
        return

    if not (settings.enable_retry_einv_ewb_generation and settings.is_retry_einv_ewb_generation_pending):
        return

    settings.db_set("is_retry_einv_ewb_generation_pending", 0, update_modified=False)

    # this run is the probe, let requests through
    clear_server_down("e-Invoice", "e-Waybill")

    generate_pending_e_invoices()

    generate_pending_e_waybills()


def generate_pending_e_invoices():
    for doctype in E_INVOICE_DOCTYPES:
        queued_invoices = frappe.db.get_all(
            doctype,
            filters={"einvoice_status": "Auto-Retry", "docstatus": 1},
            pluck="name",
        )

        if queued_invoices:
            generate_e_invoices(queued_invoices, doctype)


def get_e_invoice_info(doc):
    return frappe.db.get_value(
        "e-Invoice Log",
        doc.irn,
        ("is_generated_in_sandbox_mode", "acknowledged_on"),
        as_dict=True,
    )


class EInvoiceData(GSTTransactionData):
    def __init__(self, doc):
        super().__init__(doc)
        validate_e_invoice_doctype(doc.doctype)
        self.is_self_invoice = is_rcm_self_invoice(doc)

    def get_data(self):
        self.validate_transaction()
        self.set_transaction_details()
        self.set_item_list()
        self.set_transporter_details()
        self.set_party_address_details()
        return self.sanitize_data(self.get_invoice_data())

    def validate_transaction(self):
        super().validate_transaction()
        validate_e_invoice_applicability(self.doc, self.settings)

        validate_mandatory_fields(
            self.doc,
            get_party_address_field(self.doc),
            _("{0} is a mandatory field for generating e-Invoices"),
        )

        if len(self.doc.items) > ITEM_LIMIT:
            frappe.throw(
                _("e-Invoice can only be generated for upto {0} items").format(ITEM_LIMIT),
                title=_("Item Limit Exceeded"),
            )

    def update_item_details(self, item_details, item):
        if self.generate_nil_exempt_as_taxable():
            item_details.taxable_amount += item_details.non_taxable_amount
            item_details.non_taxable_amount = 0

        item_details.update(
            {
                "discount_amount": 0,
                "serial_no": "",
                "is_service_item": ("Y" if item.gst_hsn_code.startswith(SERVICE_HSN_PREFIX) else "N"),
                "unit_rate": (
                    abs(self.rounded(item_details.taxable_amount / item.qty, 3))
                    if item.qty
                    else abs(self.rounded(item_details.taxable_amount, 3))
                ),
                "barcode": self.sanitize_value(item.get("barcode"), max_length=30, truncate=False),
            }
        )

        if batch_no := self.sanitize_value(item.batch_no, max_length=20, truncate=False):
            batch_expiry_date = frappe.db.get_value("Batch", item.batch_no, "expiry_date")
            item_details.update(
                {
                    "batch_no": batch_no,
                    "batch_expiry_date": format_date(batch_expiry_date, self.DATE_FORMAT),
                }
            )

        if self.doc.is_reverse_charge:
            item_details["total_value"] = abs(self.rounded(item.taxable_value, 2))

    def update_transaction_details(self):
        invoice_type = "INV"

        if self.doc.get("is_debit_note"):
            invoice_type = "DBN"

        elif self.doc.is_return:
            invoice_type = "CRN"

            if return_against := self.doc.return_against:
                self.transaction_details.update(
                    {
                        "original_name": return_against,
                        "original_date": format_date(
                            frappe.db.get_value(self.doc.doctype, return_against, "posting_date"),
                            self.DATE_FORMAT,
                        ),
                    }
                )

        if self.generate_nil_exempt_as_taxable():
            self.transaction_details.total_taxable_value = self.rounded(
                self.transaction_details.total_taxable_value
                + self.transaction_details.total_non_taxable_value
            )
            self.transaction_details.total_non_taxable_value = 0

        self.transaction_details.update(
            {
                "tax_scheme": "GST",
                "supply_type": self.get_supply_type(),
                "reverse_charge": ("Y" if getattr(self.doc, "is_reverse_charge", 0) else "N"),
                "invoice_type": invoice_type,
                "ecommerce_gstin": self.doc.get("ecommerce_gstin"),
            }
        )

        self.update_payment_details()

    def update_payment_details(self):
        # PAYMENT DETAILS
        # cover cases where advance payment is made
        credit_days = 0
        paid_amount = 0

        if self.doc.due_date and getdate(self.doc.due_date) > getdate(self.doc.posting_date):
            credit_days = (getdate(self.doc.due_date) - getdate(self.doc.posting_date)).days

        if (
            self.doc.get("is_pos") or self.doc.get("is_paid") or self.doc.advances
        ) and self.doc.base_paid_amount:
            paid_amount = abs(self.rounded(self.doc.base_paid_amount))

        # the seller is paid: the supplier on a self-invoice
        payee_name = self.transaction_details.party_name if self.is_self_invoice else self.doc.company

        self.transaction_details.update(
            {
                "payee_name": (self.sanitize_value(payee_name) if paid_amount else ""),
                "mode_of_payment": self.get_mode_of_payment(),
                "paid_amount": paid_amount,
                "credit_days": credit_days,
                "outstanding_amount": abs(self.rounded(self.doc.outstanding_amount)),
                "payment_terms": self.sanitize_value(self.doc.payment_terms_template),
            }
        )

    def get_mode_of_payment(self):
        modes_of_payment = set()
        for payment in self.doc.get("payments") or ():
            modes_of_payment.add(payment.mode_of_payment)

        if self.doc.get("is_paid") and self.doc.mode_of_payment:
            modes_of_payment.add(self.doc.mode_of_payment)

        if not modes_of_payment:
            return

        return self.sanitize_value(", ".join(modes_of_payment), max_length=18)

    def get_supply_type(self):
        if self.is_self_invoice:
            return RCM_SUPPLY_TYPES[self.doc.gst_category]

        supply_type = GST_CATEGORIES[self.doc.gst_category]
        if is_overseas_doc(self.doc):
            supply_type = f"{supply_type}{EXPORT_TYPES[self.doc.is_export_with_gst]}"

        return supply_type

    def set_transporter_details(self):
        threshold = _get_e_waybill_threshold(self.doc, self.settings)

        if (
            # a self-invoice IRN carries no ship-to / dispatch-from details:
            # its e-Waybill goes by the plain API, which reads the Purchase Invoice's addresses
            self.is_self_invoice
            # e-waybill is not applicable for intrastate
            or threshold is None
            # e-waybill threshold is not met
            or self.transaction_details.grand_total < threshold
            # e-waybill auto-generation is disabled by user
            or not self.settings.generate_e_waybill_with_e_invoice
            # e-waybill is already generated
            or self.doc.ewaybill
        ):
            return

        return super().set_transporter_details()

    def set_party_address_details(self):
        self.set_address_gstin_map()
        address_map = get_address_map(self.doc)

        company = frappe._dict(legal_name=self.transaction_details.company_name, validate_gstin=True)
        party = frappe._dict(
            legal_name=self.transaction_details.party_name,
            # no GSTIN to check: an export customer, or the supplier on a self-invoice (URP)
            validate_gstin=not self.is_self_invoice and self.doc.gst_category != "Overseas",
        )
        # bill from is the seller: the company on a Sales Invoice, the supplier on a self-invoice
        seller, buyer = (party, company) if self.is_self_invoice else (company, party)

        self.buyer_address = self.get_address_details(
            address_map.bill_to, validate_gstin=buyer.validate_gstin
        )
        self.buyer_address.legal_name = buyer.legal_name
        self.seller_address = self.get_address_details(
            address_map.bill_from, validate_gstin=seller.validate_gstin
        )
        self.seller_address.legal_name = seller.legal_name

        # Defaults
        self.shipping_address = None
        self.dispatch_address = None

        if self.is_self_invoice:
            return

        ship_to_address = (
            self.doc.port_address
            if (is_foreign_doc(self.doc) and self.doc.port_address)
            else self.doc.shipping_address_name
        )

        if ship_to_address and self.doc.customer_address != ship_to_address:
            self.shipping_address = self.get_address_details(ship_to_address)

            # Ship To GSTIN can't be the same as Buyer GSTIN, once it's mandatory.
            if (
                is_ship_to_gstin_applicable(self.settings)
                and self.shipping_address.gstin != "URP"
                and self.shipping_address.gstin == self.buyer_address.gstin
            ):
                self.shipping_address = None

        if self.doc.dispatch_address_name and self.doc.company_address != self.doc.dispatch_address_name:
            self.dispatch_address = self.get_address_details(self.doc.dispatch_address_name)

    def get_invoice_data(self):
        if self.sandbox_mode:
            self.transaction_details.name = (
                random_string(6).lstrip("0") if not frappe.flags.in_test else "test_invoice_no"
            )

            if self.is_self_invoice:
                self.set_sandbox_self_invoice_details()
            else:
                self.set_sandbox_details()

        invoice_data = {
            "Version": "1.1",
            "TranDtls": {
                "TaxSch": self.transaction_details.tax_scheme,
                "SupTyp": self.transaction_details.supply_type,
                "RegRev": self.transaction_details.reverse_charge,
                "EcmGstin": self.transaction_details.ecommerce_gstin,
            },
            "DocDtls": {
                "Typ": self.transaction_details.invoice_type,
                "No": self.transaction_details.name,
                "Dt": self.transaction_details.date,
            },
            "SellerDtls": {
                "Gstin": self.seller_address.gstin,
                "LglNm": self.seller_address.legal_name,
                "TrdNm": self.seller_address.legal_name,
                "Loc": self.seller_address.city,
                "Pin": self.seller_address.pincode,
                "Stcd": self.seller_address.state_number,
                "Addr1": self.seller_address.address_line1,
                "Addr2": self.seller_address.address_line2,
            },
            "BuyerDtls": {
                "Gstin": self.buyer_address.gstin,
                "LglNm": self.buyer_address.legal_name,
                "TrdNm": self.buyer_address.legal_name,
                "Addr1": self.buyer_address.address_line1,
                "Addr2": self.buyer_address.address_line2,
                "Loc": self.buyer_address.city,
                "Pin": self.buyer_address.pincode,
                "Stcd": self.buyer_address.state_number,
                "Pos": self.transaction_details.pos_state_code,
            },
            "ItemList": self.item_list,
            "ValDtls": {
                "AssVal": self.transaction_details.total_taxable_value,
                "CgstVal": self.transaction_details.total_cgst_amount,
                "SgstVal": self.transaction_details.total_sgst_amount,
                "IgstVal": self.transaction_details.total_igst_amount,
                "CesVal": self.rounded(
                    self.transaction_details.total_cess_amount
                    + self.transaction_details.total_cess_non_advol_amount
                ),
                "Discount": self.transaction_details.discount_amount,
                "RndOffAmt": self.transaction_details.rounding_adjustment,
                "OthChrg": self.transaction_details.other_charges,
                "TotInvVal": self.transaction_details.grand_total,
                "TotInvValFc": self.transaction_details.grand_total_in_foreign_currency,
            },
            "PayDtls": {
                "Nm": self.transaction_details.payee_name,
                "Mode": self.transaction_details.mode_of_payment,
                "PayTerm": self.transaction_details.payment_terms,
                "PaidAmt": self.transaction_details.paid_amount,
                "PaymtDue": self.transaction_details.outstanding_amount,
                "CrDay": self.transaction_details.credit_days,
            },
            "RefDtls": {
                "PrecDocDtls": [
                    {
                        "InvNo": self.transaction_details.original_name,
                        "InvDt": self.transaction_details.original_date,
                    }
                ]
            },
            "EwbDtls": {
                "TransId": self.transaction_details.gst_transporter_id,
                "TransName": self.transaction_details.transporter_name,
                "TransMode": cstr(self.transaction_details.mode_of_transport),
                "Distance": self.transaction_details.distance,
                "TransDocNo": self.transaction_details.lr_no,
                "TransDocDt": self.transaction_details.lr_date,
                "VehNo": self.transaction_details.vehicle_no,
                "VehType": self.transaction_details.vehicle_type,
            },
        }

        if self.dispatch_address:
            invoice_data["DispDtls"] = {
                "Nm": self.dispatch_address.address_title,
                "Addr1": self.dispatch_address.address_line1,
                "Addr2": self.dispatch_address.address_line2,
                "Loc": self.dispatch_address.city,
                "Pin": self.dispatch_address.pincode,
                "Stcd": self.dispatch_address.state_number,
            }

        if self.shipping_address:
            invoice_data["ShipDtls"] = {
                "Gstin": self.shipping_address.gstin,
                "LglNm": self.shipping_address.address_title,
                "TrdNm": self.shipping_address.address_title,
                "Addr1": self.shipping_address.address_line1,
                "Addr2": self.shipping_address.address_line2,
                "Loc": self.shipping_address.city,
                "Pin": self.shipping_address.pincode,
                "Stcd": self.shipping_address.state_number,
            }

        if is_foreign_doc(self.doc) and not self.is_self_invoice:
            invoice_data["ExpDtls"] = self.get_export_details()

        if self.transaction_details.supply_type == RCM_SUPPLY_TYPES["Overseas"]:
            for item in invoice_data["ItemList"]:
                item["OrgCntry"] = self.seller_address.country_code

        return invoice_data

    def set_sandbox_details(self):
        self.seller_address.update(SANDBOX_USER)
        if self.dispatch_address:
            self.dispatch_address.update(SANDBOX_USER)

        # For overseas transactions, dummy GSTIN is not needed
        if is_foreign_doc(self.doc):
            return

        self.buyer_address.update(SANDBOX_OTHER_PARTY)

        # consignee is a different party here, so it needs a GSTIN of its own
        if self.shipping_address and self.shipping_address.gstin != "URP":
            self.shipping_address.update(SANDBOX_SHIP_TO)

        pos_party = SANDBOX_OTHER_PARTY if self.transaction_details.total_igst_amount > 0 else SANDBOX_USER
        self.transaction_details.pos_state_code = pos_party["state_number"]

    def set_sandbox_self_invoice_details(self):
        # buyer must be the sandbox user (NIC 2337); the URP supplier keeps its GSTIN
        self.buyer_address.update(SANDBOX_USER)
        self.transaction_details.pos_state_code = SANDBOX_USER["state_number"]

        if self.transaction_details.supply_type != RCM_SUPPLY_TYPES["Unregistered"]:
            return

        seller_party = SANDBOX_OTHER_PARTY if self.transaction_details.total_igst_amount > 0 else SANDBOX_USER
        self.seller_address.update(
            {"state_number": seller_party["state_number"], "pincode": seller_party["pincode"]}
        )

    def get_item_data(self, item_details):
        return {
            "SlNo": cstr(item_details.item_no),
            "PrdDesc": item_details.item_name,
            "IsServc": item_details.is_service_item,
            "HsnCd": item_details.hsn_code,
            "Barcde": item_details.barcode,
            "Unit": item_details.uom,
            "Qty": item_details.qty,
            "UnitPrice": item_details.unit_rate,
            "TotAmt": item_details.taxable_amount,
            "Discount": item_details.discount_amount,
            "AssAmt": item_details.taxable_amount,
            "PrdSlNo": item_details.serial_no,
            "GstRt": item_details.tax_rate,
            "IgstAmt": item_details.igst_amount,
            "CgstAmt": item_details.cgst_amount,
            "SgstAmt": item_details.sgst_amount,
            "CesRt": item_details.cess_rate,
            "CesAmt": item_details.cess_amount,
            "CesNonAdvlAmt": item_details.cess_non_advol_amount,
            "OthChrg": item_details.non_taxable_amount,
            "TotItemVal": item_details.total_value,
            "BchDtls": {
                "Nm": item_details.batch_no,
                "ExpDt": item_details.batch_expiry_date,
            },
        }

    def get_export_details(self):
        export_details = {"CntCode": self.buyer_address.country_code}

        currency = self.doc.currency and self.doc.currency.upper()
        if currency != "INR" and currency in CURRENCY_CODES:
            export_details["ForCur"] = currency

        if not are_goods_supplied(self.doc):
            return export_details

        export_details["ShipBNo"] = self.doc.shipping_bill_number
        export_details["ShipBDt"] = format_date(self.doc.shipping_bill_date, self.DATE_FORMAT)

        if self.doc.port_code in PORT_CODES:
            export_details["Port"] = self.doc.port_code

        return export_details

    def generate_nil_exempt_as_taxable(self):
        return self.settings.nil_exempt_e_invoice_treatment == "Generate with Taxable Values"


#######################################################################################
### Auto Cancel e-Invoice Functions ###################################################
#######################################################################################


def auto_cancel_e_invoice_e_waybill(docname: str, doctype: str = "Sales Invoice"):
    doc = load_doc(doctype, docname, "cancel")

    if not (doc.irn or doc.ewaybill):
        return

    gst_settings = frappe.get_cached_doc("GST Settings")

    if not is_api_enabled(gst_settings):
        return

    # IRN cancel takes its e-Waybill with it
    if not auto_cancel_e_invoice(doc, gst_settings=gst_settings):
        auto_cancel_e_waybill(doc, gst_settings=gst_settings)


def can_auto_cancel_e_invoice(doc, gst_settings=None):
    """auto-cancel setting on + IRN still within the 24h cancel window?"""
    gst_settings = gst_settings or frappe.get_cached_doc("GST Settings")

    if not (doc.irn and gst_settings.enable_e_invoice and gst_settings.auto_cancel_e_invoice):
        return False

    generated_on = doc.get_onload().get("e_invoice_info", {}).get("acknowledged_on")
    return bool(generated_on) and add_days(generated_on, 1) >= get_datetime()


def auto_cancel_e_invoice(doc, gst_settings=None):
    gst_settings = gst_settings or frappe.get_cached_doc("GST Settings")

    if not can_auto_cancel_e_invoice(doc, gst_settings):
        return

    values = frappe._dict(
        {
            "reason": gst_settings.reason_for_e_invoice_cancellation,
            "remark": "",
        }
    )

    _cancel_e_invoice(doc, values)

    return True
