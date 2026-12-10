import json
import os
from datetime import datetime

import frappe
from frappe import _
from frappe.desk.form.load import get_docinfo, run_onload
from frappe.utils import (
    add_days,
    add_to_date,
    cint,
    escape_html,
    flt,
    format_date,
    get_datetime,
    get_datetime_str,
    get_fullname,
    get_link_to_form,
    getdate,
    random_string,
)
from frappe.utils.file_manager import save_file

from india_compliance.exceptions import (
    AlreadyGeneratedError,
    GSPServerError,
    NotApplicableError,
)
from india_compliance.gst_india.api_classes.nic.e_invoice import EInvoiceAPI
from india_compliance.gst_india.api_classes.nic.e_waybill import EWaybillAPI
from india_compliance.gst_india.constants import (
    GST_REFUND_TAX_TYPES,
    GST_TAX_TYPES,
    GSTIN_FORMAT,
    SALES_DOCTYPES,
    SERVICE_HSN_PREFIX,
    STATE_NUMBERS,
    TAXABLE_GST_TREATMENTS,
)
from india_compliance.gst_india.constants.e_waybill import (
    ADDRESS_FIELDS,
    ADDRESS_GSTIN_FIELD_MAP,
    BUYING_DOCTYPES,
    CANCEL_REASON_CODES,
    CONSIGNMENT_STATUS,
    EXTEND_VALIDITY_REASON_CODES,
    ITEM_LIMIT,
    PERMITTED_DOCTYPES,
    SANDBOX_SHIP_TO,
    SHIP_TO_TRANSACTION_TYPES,
    SUB_SUPPLY_TYPES,
    TRANSIT_TYPES,
    UPDATE_VEHICLE_REASON_CODES,
)
from india_compliance.gst_india.overrides.transaction import (
    get_source_state_code,
    is_inter_state_supply,
)
from india_compliance.gst_india.utils import (
    commit,
    enqueue_portal_action,
    get_items,
    handle_server_errors,
    is_api_enabled,
    is_foreign_doc,
    is_inward_transaction,
    is_response_pending,
    is_same_gstin_allowed,
    is_server_down,
    is_ship_to_gstin_applicable,
    load_doc,
    notify_user,
    parse_datetime,
    portal_is_busy,
    rollback_and_set_ewaybill_status,
    run_after_response_or_enqueue,
    run_or_report_failure,
    send_updated_doc,
    throw_server_down,
    update_onload,
)
from india_compliance.gst_india.utils.transaction_data import GSTTransactionData
from india_compliance.utils.change_log_utils import create_change_log_comment

#######################################################################################
### Manual JSON Generation for e-Waybill ##############################################
#######################################################################################


@frappe.whitelist()
def generate_e_waybill_json(doctype: str, docnames: str, values: str | dict | None = None):
    """Permission check not required as load_doc checks permissions."""
    docnames = frappe.parse_json(docnames) if docnames.startswith("[") else [docnames]
    ewb_data = {
        "version": "1.0.0621",
        "billLists": [],
    }

    for docname in docnames:
        doc = load_doc(doctype, docname, "submit")

        if values:
            update_transaction(doc, frappe.parse_json(values))
            send_updated_doc(doc)

        ewb_data["billLists"].append(EWaybillData(doc, for_json=True).get_data())

    return frappe.as_json(ewb_data, indent=4)


#######################################################################################
### e-Waybill Generation and Modification using APIs ##################################
#######################################################################################


@frappe.whitelist()
def bulk_update_transporter_in_docs(doctype: str, docnames: str, values: str | dict | frappe._dict):
    frappe.has_permission(doctype, "submit", throw=True)

    docnames = frappe.parse_json(docnames) if docnames.startswith("[") else [docnames]
    values = frappe.parse_json(values)

    _bulk_update_transporter_in_docs(doctype, docnames, values)


@frappe.whitelist()
def enqueue_bulk_e_waybill_generation(doctype: str, docnames: str):
    """
    Enqueue bulk generation of e-Waybill for the given documents.
    """
    frappe.has_permission(doctype, "submit", throw=True)

    gst_settings = frappe.get_cached_doc("GST Settings")
    if not is_api_enabled(gst_settings) or not gst_settings.enable_e_waybill:
        frappe.throw(_("Please enable e-Waybill in GST Settings first."))

    docnames = frappe.parse_json(docnames) if docnames.startswith("[") else [docnames]
    rq_job = frappe.enqueue(
        "india_compliance.gst_india.utils.e_waybill.generate_e_waybills",
        queue="long",
        timeout=len(docnames) * 240,  # 4 mins per e-Waybill
        doctype=doctype,
        docnames=docnames,
    )

    return rq_job.id


def generate_e_waybills(doctype, docnames):
    """
    Bulk generate e-Waybill for the given documents.
    """
    frappe.flags.in_bulk_generation = True

    for docname in docnames:
        run_or_report_failure(
            lambda: _generate_e_waybill(load_doc(doctype, docname, "submit")),
            doctype,
            docname,
            _("e-Waybill generation failed"),
        )


# nosemgrep: frappe-semgrep-rules.rules.security.missing-argument-type-hint
@frappe.whitelist()
def generate_e_waybill(*, doctype: str, docname: str, values: str | dict | None = None):
    """Permission check not required as load_doc checks permissions."""
    doc = load_doc(doctype, docname, "submit")
    if values:
        update_transaction(doc, frappe.parse_json(values))
        commit()  # save details even if generation fails
        doc.load_doc_before_save()

    _generate_e_waybill(doc, throw=True if values else False)


def _generate_e_waybill(doc, throw=True):
    settings = frappe.get_cached_doc("GST Settings")

    try:
        if doc.ewaybill:
            frappe.throw(
                _("e-Waybill has already been generated for {0} {1}").format(
                    _(doc.doctype), frappe.bold(doc.name)
                ),
                exc=AlreadyGeneratedError,
            )

        # Via e-Invoice API if not Return or Debit Note
        # Via e-Waybill API if has Non-Taxable items
        # Handles following error when generating e-Waybill using IRN:
        # 4010: E-way Bill cannot generated for Debit Note, Credit Note and Services

        # a self-invoice IRN carries no ship-to / dispatch-from details:
        # the plain API reads the Purchase Invoice's addresses
        with_irn = (
            doc.doctype == "Sales Invoice"
            and doc.get("irn")
            and all(item.gst_treatment in TAXABLE_GST_TREATMENTS for item in get_items(doc))
            and not (doc.is_return or doc.get("is_debit_note") or is_foreign_doc(doc))
        )

        api = EWaybillAPI if not with_irn else EInvoiceAPI
        data = EWaybillData(doc).get_data(with_irn=with_irn)

        if is_server_down(api.API_NAME):
            throw_server_down()

        if portal_is_busy():
            return enqueue_portal_action(
                generate_e_waybill,
                doc,
                _("e-Waybill generation failed"),
                doctype=doc.doctype,
                docname=doc.name,
            )

        api = api.create(doc)

        result = api.generate_e_waybill(data)

        if result.error_code in ("3028", "3029"):
            # if the code reaches here, than api will always be EInvoiceAPI instance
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
                frappe.throw(result.error_message, title=_("Error Generating e-Waybill"))

            result = api.generate_e_waybill(data)

        if result.error_code == "4002":
            result = api.get_e_waybill_by_irn(doc.get("irn"))

        if result.error_code == "2148":
            with_irn = False
            data = EWaybillData(doc).get_data(with_irn=with_irn)
            result = EWaybillAPI.create(doc).generate_e_waybill(data)

        # 604: already on the portal, most likely an attempt that timed out after generating.
        # doc date first, then today, a retry may run a day later.
        if result.error_code == "604":
            dates = dict.fromkeys(
                getdate(date)
                for date in (doc.get("posting_date"), doc.get("transaction_date"), getdate())
                if date
            )

            if not any(link_matching_e_waybill(doc, date) for date in dates):
                # deferred, so it survives the rollback below and can be reconciled
                frappe.log_error(
                    title=_("e-Waybill 604 auto-recovery failed"),
                    message=f"{doc.doctype} {doc.name}: {result.error_message or '604'}",
                    reference_doctype=doc.doctype,
                    reference_name=doc.name,
                    defer_insert=True,
                )
                frappe.throw(
                    _("{0}<br><br>Try fetching active e-Waybills by date if already generated.").format(
                        result.error_message or ""
                    ),
                    title=_("e-Waybill Already Generated"),
                )

            return notify_user(
                _("e-Waybill was already generated on the portal, linked the existing one."),
                indicator="green",
                alert=True,
                doc=doc,
            )

        if not result.get("ewayBillNo" if not with_irn else "EwbNo"):
            frappe.throw(_("e-Waybill generation failed"))

    except GSPServerError as e:
        handle_server_errors(settings, doc, "e-Waybill", e)
        return

    except AlreadyGeneratedError as e:
        if throw:
            raise

        frappe.clear_last_message()
        notify_user(str(e), _("Warning"), indicator="yellow", alert=True)
        return

    except NotApplicableError as e:
        rollback_and_set_ewaybill_status(doc, "Not Applicable")

        if throw:
            raise

        frappe.clear_last_message()
        notify_user(str(e), _("e-Waybill Not Applicable"), doc=doc)
        return

    except (frappe.ValidationError, frappe.MandatoryError) as e:
        rollback_and_set_ewaybill_status(doc, "Failed")

        if throw:
            raise

        frappe.clear_last_message()
        notify_user(
            _(
                "e-Waybill auto-generation failed with error:<br>{0}<br><br>"
                "Please rectify this issue and generate e-Waybill manually."
            ).format(str(e)),
            _("Warning"),
            indicator="yellow",
            doc=doc,
        )
        return

    except Exception:
        rollback_and_set_ewaybill_status(doc, "Failed")
        raise

    log_and_process_e_waybill_generation(doc, result, with_irn=with_irn)

    message = (
        _("e-Waybill generated successfully")
        if result.validUpto or result.EwbValidTill
        else _("e-Waybill (Part A) generated successfully")
    )

    return notify_user(message, indicator="green", alert=True, doc=doc)


def log_and_process_e_waybill_generation(doc, result, *, with_irn=False):
    """Separate function, since called in backend from e-invoice utils"""
    e_waybill_number = str(result["ewayBillNo" if not with_irn else "EwbNo"])

    data = {"ewaybill": e_waybill_number}
    status = result.get("e_waybill_status") or "Generated"

    if doc.doctype == "Sales Invoice":
        data["e_waybill_status"] = status

    if distance := result.get("distance"):
        data["distance"] = distance

    doc.db_set(data)
    doc.save_version()

    # dates are entered by the user in ISO format for manual generation
    day_first = not with_irn and status != "Manually Generated"

    sandbox_mode, fetch = frappe.get_cached_value(
        "GST Settings", "GST Settings", ["sandbox_mode", "fetch_e_waybill_data"]
    )
    log_and_process_e_waybill(
        doc,
        {
            "e_waybill_number": e_waybill_number,
            "created_on": parse_datetime(
                result.get("ewayBillDate" if not with_irn else "EwbDt"),
                day_first=day_first,
            ),
            "valid_upto": parse_datetime(
                result.get("validUpto" if not with_irn else "EwbValidTill"),
                day_first=day_first,
            ),
            "reference_doctype": doc.doctype,
            "reference_name": doc.name,
            "is_generated_in_sandbox_mode": sandbox_mode,
            "is_cancelled": 0,
        },
        fetch=fetch and status != "Manually Generated",
    )


# nosemgrep: frappe-semgrep-rules.rules.security.missing-argument-type-hint
@frappe.whitelist()
def cancel_e_waybill(*, doctype: str, docname: str, values: str | dict | frappe._dict):
    """Permission check not required as load_doc checks permissions."""
    doc = load_doc(doctype, docname, "cancel")
    values = frappe.parse_json(values)
    _cancel_e_waybill(doc, values)


def _cancel_e_waybill(doc, values):
    """Separate function, since called in backend from e-invoice utils"""

    e_waybill_data = EWaybillData(doc)
    api = (
        EInvoiceAPI
        # Use EInvoiceAPI only for sandbox environment
        # if e-Waybill has been created using IRN
        if (
            e_waybill_data.sandbox_mode
            and doc.doctype == "Sales Invoice"
            and doc.get("irn")
            and not (doc.is_return or doc.get("is_debit_note"))
        )
        else EWaybillAPI
    )

    cancellation_data = e_waybill_data.get_data_for_cancellation(values)
    result = api.create(doc).cancel_e_waybill(cancellation_data)

    log_and_process_e_waybill_cancellation(doc, values, result)

    return notify_user(_("e-Waybill cancelled successfully"), indicator="green", alert=True, doc=doc)


def log_and_process_e_waybill_cancellation(doc, values, result):
    log_and_process_e_waybill(
        doc,
        {
            "name": doc.ewaybill,
            "is_cancelled": 1,
            "cancel_reason_code": CANCEL_REASON_CODES[values.reason],
            "cancel_remark": values.remark if values.remark else values.reason,
            "cancelled_on": (
                get_datetime()  # Fallback to handle already cancelled e-Waybill
                if result.error_code == "312"
                else parse_datetime(
                    result.cancelDate,
                    day_first=result.get("e_waybill_status") != "Manually Cancelled",
                )
            ),
        },
    )

    data = {"ewaybill": ""}

    if doc.doctype == "Sales Invoice":
        data["e_waybill_status"] = result.get("e_waybill_status") or "Cancelled"

    doc.db_set(data)
    doc.save_version()


# nosemgrep: frappe-semgrep-rules.rules.security.missing-argument-type-hint
@frappe.whitelist()
def update_vehicle_info(*, doctype: str, docname: str, values: str | dict | frappe._dict):
    """Permission check not required as load_doc checks permissions."""
    doc = load_doc(doctype, docname, "submit")

    old_values = {
        "vehicle_no": doc.vehicle_no,
        "lr_no": doc.lr_no,
        "lr_date": doc.lr_date,
        "mode_of_transport": doc.mode_of_transport,
        "gst_vehicle_type": doc.gst_vehicle_type,
        "place_of_change": "-",
        "state": "-",
    }

    values = frappe.parse_json(values)

    doc.db_set(
        {
            "vehicle_no": values.get("vehicle_no", "").replace(" ", ""),
            "lr_no": values.lr_no,
            "lr_date": values.lr_date,
            "mode_of_transport": values.mode_of_transport,
            "gst_vehicle_type": values.gst_vehicle_type,
        }
    )
    doc.save_version()

    data = EWaybillData(doc).get_update_vehicle_data(values)
    result = EWaybillAPI.create(doc).update_vehicle_info(data)

    # Vehicle Info update labels and date fields for change log
    VEHICLE_INFO_LABEL_MAP = {
        "vehicle_no": "Vehicle No",
        "lr_no": "LR No",
        "lr_date": "LR Date",
        "mode_of_transport": "Mode of Transport",
        "gst_vehicle_type": "GST Vehicle Type",
        "place_of_change": "Place of Change",
        "state": "State",
    }

    VEHICLE_INFO_DATE_FIELDS = ("lr_date",)

    comment = create_change_log_comment(
        old_values,
        values,
        field_labels=VEHICLE_INFO_LABEL_MAP,
        date_fields=VEHICLE_INFO_DATE_FIELDS,
        comment_prefix=_("Vehicle Info has been updated by {user}"),
    )

    log_and_process_e_waybill(
        doc,
        {
            "name": doc.ewaybill,
            "is_latest_data": 0,
            "valid_upto": parse_datetime(result.validUpto, day_first=True),
        },
        fetch=values.update_e_waybill_data,
        comment=comment,
    )

    return notify_user(_("Vehicle Info updated successfully"), indicator="green", alert=True, doc=doc)


def _bulk_update_transporter_in_docs(doctype, docnames, values):
    """
    Bulk update transporter details in the given documents.
    """

    docs_to_update = frappe.get_all(
        doctype,
        filters={
            "name": ("in", docnames),
            "docstatus": ("!=", 2),
            "ewaybill": ("is", "not set"),
        },
        pluck="name",
    )

    if not docs_to_update:
        docs_to_update = []

    # Transporter Name can be different from Transporter
    transporter_name = (
        frappe.db.get_value("Supplier", values.transporter, "supplier_name") if values.transporter else None
    )

    data = {
        "transporter": values.transporter,
        "transporter_name": transporter_name,
        "gst_transporter_id": values.gst_transporter_id,
        "vehicle_no": values.vehicle_no,
        "lr_no": values.lr_no,
        "lr_date": values.lr_date,
        "mode_of_transport": values.mode_of_transport,
        "gst_vehicle_type": values.gst_vehicle_type,
        "distance": values.distance,
    }

    for docname in docs_to_update:
        doc = frappe.get_doc(doctype, docname)
        doc.db_set(data)
        doc.save_version()

    if docs_with_ewaybill := set(docnames).difference(set(docs_to_update)):
        doc_links = [get_link_to_form(doctype, doc) for doc in docs_with_ewaybill]
        frappe.msgprint(
            _(
                "Transporter details cannot be updated where e-Waybill is already generated:<br><br> {0}"
            ).format("<br>".join(doc_links)),
            title=_("Cannot Update"),
            indicator="orange",
        )

    if docs_to_update:
        frappe.msgprint(
            _("Transporter details updated successfully"),
            indicator="green",
            alert=True,
        )


# nosemgrep: frappe-semgrep-rules.rules.security.missing-argument-type-hint
@frappe.whitelist()
def update_transporter(*, doctype: str, docname: str, values: str | dict | frappe._dict):
    """Permission check not required as load_doc checks permissions."""
    doc = load_doc(doctype, docname, "submit")
    old_transporter_id = doc.gst_transporter_id

    values = frappe.parse_json(values)
    data = EWaybillData(doc).get_update_transporter_data(values)
    EWaybillAPI.create(doc).update_transporter(data)

    # Transporter Name can be different from Transporter
    transporter_name = (
        frappe.db.get_value("Supplier", values.transporter, "supplier_name") if values.transporter else None
    )

    doc.db_set(
        {
            "transporter": values.transporter,
            "transporter_name": transporter_name,
            "gst_transporter_id": values.gst_transporter_id,
        }
    )
    doc.save_version()

    comment = (
        "Transporter Info has been updated by {user}. Transporter ID changed from"
        " {old_transporter_id} to {new_transporter_id}."
    ).format(
        user=frappe.bold(get_fullname()),
        old_transporter_id=frappe.bold(escape_html(old_transporter_id or "<empty>")),
        new_transporter_id=frappe.bold(escape_html(values.gst_transporter_id or "<empty>")),
    )

    log_and_process_e_waybill(
        doc,
        {
            "name": doc.ewaybill,
            "is_latest_data": 0,
        },
        fetch=values.update_e_waybill_data,
        comment=comment,
    )

    return notify_user(_("Transporter Info updated successfully"), indicator="green", alert=True, doc=doc)


# nosemgrep: frappe-semgrep-rules.rules.security.missing-argument-type-hint
@frappe.whitelist()
def extend_validity(
    *,
    doctype: str,
    docname: str,
    values: str | dict | frappe._dict,
    scheduled: bool = False,
):
    """Permission check not required as load_doc checks permissions."""
    doc = load_doc(doctype, docname, "submit")
    values = frappe.parse_json(values)

    if not scheduled:
        # already setting data while scheduling
        doc.db_set(
            {
                "vehicle_no": values.get("vehicle_no", "").replace(" ", ""),
                "lr_no": values.lr_no,
                "mode_of_transport": values.mode_of_transport,
                "lr_date": values.lr_date,
            }
        )

    data = EWaybillData(doc).get_extend_validity_data(values)
    result = EWaybillAPI.create(doc).extend_validity(data)

    doc.db_set("distance", cint(values.remaining_distance))
    doc.save_version()

    update_e_waybill_log_for_extention(
        values=values,
        fetch=scheduled or values.update_e_waybill_data,
        doc=doc,
        result=result,
    )

    return send_updated_doc(doc)


def get_e_waybills_to_extend():
    e_waybill = frappe.qb.DocType("e-Waybill Log")

    return (
        frappe.qb.from_(e_waybill)
        .where(
            e_waybill.is_cancelled.eq(0)
            & e_waybill.extension_scheduled.eq(1)
            & e_waybill.valid_upto.between(
                get_datetime_str(add_days(get_datetime(), -1)),
                get_datetime_str(get_datetime()),
            )
        )
        .select(
            e_waybill.reference_name,
            e_waybill.reference_doctype,
            e_waybill.e_waybill_number,
            e_waybill.extension_data,
            e_waybill.name,
        )
        .run(as_dict=True)
    )


def extend_scheduled_e_waybills():
    e_waybills_to_extend = get_e_waybills_to_extend()

    if not e_waybills_to_extend:
        return

    for e_waybill_data in e_waybills_to_extend:
        frappe.db.set_value("e-Waybill Log", e_waybill_data.name, "extension_scheduled", 0)

        try:
            extension_data = json.loads(e_waybill_data.extension_data)

            extend_validity(
                doctype=e_waybill_data.reference_doctype,
                docname=e_waybill_data.reference_name,
                values=extension_data,
                scheduled=True,
            )

        except Exception:
            frappe.log_error(
                title=_("Failed to Extend Validity of Scheduled e-Waybill #{ewb_no}").format(
                    ewb_no=e_waybill_data.e_waybill_number
                ),
                message=frappe.get_traceback(),
            )


def validate_data_before_schedule(doc, values):
    e_waybill_data = EWaybillData(doc)

    e_waybill_data.validate_if_e_waybill_is_set()
    e_waybill_data.validate_mode_of_transport()
    e_waybill_data.validate_transit_type(values)
    e_waybill_data.validate_remaining_distance(values)


@frappe.whitelist()
def schedule_ewaybill_for_extension(
    doctype: str,
    docname: str,
    values: str | dict | frappe._dict,
    scheduled_time: str | datetime,
):
    """Permission check not required as load_doc checks permissions."""
    values = frappe.parse_json(values)
    if not values:
        return

    doc = load_doc(doctype, docname, "submit")
    doc.db_set(
        {
            "vehicle_no": values.vehicle_no.replace(" ", ""),
            "lr_no": values.lr_no,
            "mode_of_transport": values.mode_of_transport,
            "lr_date": values.lr_date,
        }
    )
    doc.save_version()

    validate_data_before_schedule(doc, values)

    update_e_waybill_log_for_extention(
        values=values,
        fetch=False,
        doc=doc,
        scheduled=True,
        scheduled_time=scheduled_time,
    )

    return notify_user(
        _("e-Waybill successfully scheduled for extension at {scheduled_time}").format(
            scheduled_time=scheduled_time
        ),
        indicator="green",
        alert=True,
        doc=doc,
    )


def generate_pending_e_waybills():
    doctypes = ["Sales Invoice"]

    for doctype in doctypes:
        queued_docs = frappe.get_all(
            doctype,
            filters={"e_waybill_status": "Auto-Retry", "docstatus": 1},
            pluck="name",
        )

        if not queued_docs:
            continue

        generate_e_waybills(doctype, queued_docs)


#######################################################################################
### e-Waybill Fetch, Print and Attach Functions ##############################################
#######################################################################################


# nosemgrep: frappe-semgrep-rules.rules.security.missing-argument-type-hint
@frappe.whitelist()
def fetch_e_waybill_data(*, doctype: str, docname: str, attach: bool = False, force: bool = False):
    """Permission check not required as load_doc checks permissions."""
    doc = load_doc(doctype, docname, "write" if attach else "print")
    if not doc.ewaybill:
        frappe.throw(
            _("{0} {1} has no e-Waybill.").format(_(doctype), frappe.bold(docname)),
            title=_("e-Waybill Not Found"),
        )

    if not frappe.db.exists("e-Waybill Log", doc.ewaybill):
        frappe.throw(
            _("{0} {1} not found").format(_("e-Waybill Log"), doc.ewaybill),
            title=_("e-Waybill Log Not Found"),
        )

    log = frappe.get_doc("e-Waybill Log", doc.ewaybill)
    if not log.is_latest_data or force:
        _fetch_e_waybill_data(doc, log)

    if not attach:
        return

    attach_e_waybill_pdf(doc, log)

    frappe.msgprint(
        _("e-Waybill PDF attached successfully"),
        indicator="green",
        alert=True,
    )


def _fetch_e_waybill_data(doc, log):
    result = EWaybillAPI.create(doc).get_e_waybill(log.e_waybill_number)
    log.db_set(
        {
            "data": frappe.as_json(result, indent=4),
            "is_latest_data": 1,
            "valid_upto": parse_datetime(result.get("validUpto"), day_first=True),
        }
    )


# nosemgrep: frappe-semgrep-rules.rules.security.missing-argument-type-hint
@frappe.whitelist()
def find_matching_e_waybill(*, doctype: str, docname: str, e_waybill_date: str):
    """Permission check not required as load_doc checks permissions."""
    doc = load_doc(doctype, docname, "submit")

    matches = _get_matching_e_waybill_rows(doc, e_waybill_date)

    if len(matches) == 1:
        _link_e_waybill(doc, matches[0])
        return send_updated_doc(doc)

    if len(matches) > 1:
        frappe.msgprint(
            _("Multiple e-Waybills match this document: {0}. Please link the correct one manually.").format(
                ", ".join(str(row.get("ewbNo")) for row in matches)
            ),
            _("Warning"),
            indicator="yellow",
        )
        return

    frappe.msgprint(
        _(
            "We couldn't find a matching e-Waybill for the date {0}. Please verify the date and try again."
        ).format(frappe.bold(format_date(e_waybill_date))),
        _("Warning"),
        indicator="yellow",
    )


def get_e_waybill_doc_no(doc):
    """doc number sent to the portal: supplier's bill no for a purchase"""
    if doc.doctype == "Purchase Invoice" and not doc.get("is_return"):
        return doc.get("bill_no") or doc.name

    return doc.name


def link_matching_e_waybill(doc, e_waybill_date):
    """Link this doc's active e-Waybill for the date, if exactly one fully matches. True when linked."""
    matches = _get_matching_e_waybill_rows(doc, e_waybill_date)

    if len(matches) != 1:
        return False

    _link_e_waybill(doc, matches[0])
    return True


def _link_e_waybill(doc, row):
    result = frappe._dict(row)

    # to the shape log_and_process expects for generation without IRN
    result["ewayBillNo"] = result["ewbNo"]
    result["ewayBillDate"] = result["ewbDate"]

    log_and_process_e_waybill_generation(doc, result)


def _get_matching_e_waybill_rows(doc, e_waybill_date):
    """Active e-Waybills for the date that fully match doc.

    Rows from GetEwayBillsByDate carry only docNo/docDate, which another supplier can
    share, so each candidate is verified with GetEwayBill against the document's
    from/to GSTINs, docType and total invoice value.
    """
    api = EWaybillAPI.create(doc)
    response = api.get_e_waybills_by_date(format_date(e_waybill_date, "dd/mm/yyyy"))

    doc_no = get_e_waybill_doc_no(doc)
    doc_dates = _get_ewaybill_lookup_doc_dates(doc)

    matches = []
    for row in response or []:
        if row.get("docNo") != doc_no or row.get("status") != "ACT":
            continue

        row_date = _parse_ewaybill_date(row.get("docDate"))
        if doc_dates and row_date and row_date not in doc_dates:
            continue

        details = api.get_e_waybill(row.get("ewbNo"))
        if _is_matching_e_waybill_details(doc, details):
            matches.append(row)

    return matches


def _is_matching_e_waybill_details(doc, details):
    if not details:
        return False

    from_gstin, to_gstin = _get_expected_ewaybill_gstins(doc)
    if from_gstin and details.get("fromGstin") != from_gstin:
        return False

    if to_gstin and details.get("toGstin") != to_gstin:
        return False

    expected_doc_type = _get_expected_ewaybill_doc_type(doc)
    if expected_doc_type and details.get("docType") != expected_doc_type:
        return False

    expected_total = _get_expected_ewaybill_total(doc)
    if expected_total is not None and flt(details.get("totInvValue"), 2) != flt(expected_total, 2):
        return False

    return True


def _get_ewaybill_lookup_doc_dates(doc):
    """Dates the portal can record as docDate for this doc.

    E-Waybills generated by this app carry posting/transaction date
    (GSTTransactionData._document_date, used in 604 recovery), while a supplier-generated
    purchase e-Waybill carries the supplier bill date. Accept either.
    """
    dates = {doc.get("posting_date"), doc.get("transaction_date")}
    if doc.doctype == "Purchase Invoice":
        dates.add(doc.get("bill_date"))

    return {getdate(date) for date in dates if date}


def _parse_ewaybill_date(value):
    if not value:
        return None

    try:
        return datetime.strptime(str(value), "%d/%m/%Y").date()
    except ValueError:
        return None


def _get_expected_ewaybill_gstins(doc):
    address_fields = ADDRESS_FIELDS.get(doc.doctype) or {}

    def gstin_for(address_field):
        gstin_fieldname = ADDRESS_GSTIN_FIELD_MAP.get(address_field)
        gstin = doc.get(gstin_fieldname) if gstin_fieldname else None
        # Only compare determinable GSTINs; URP/SEZ/overseas registrations differ on the portal
        return gstin if gstin and len(str(gstin)) == 15 else None

    return gstin_for(address_fields.get("bill_from")), gstin_for(address_fields.get("bill_to"))


def _get_expected_ewaybill_doc_type(doc):
    # Same defaults as EWaybillData.update_transaction_details, plus its BIL exceptions
    if doc.get("gst_category") and is_foreign_doc(doc) and not doc.get("is_export_with_gst"):
        return "BIL"

    items = doc.get("items") or []
    if (
        doc.doctype in ("Sales Invoice", "Purchase Invoice")
        and not doc.get("is_return")
        and items
        and all(getattr(item, "gst_treatment", None) not in TAXABLE_GST_TREATMENTS for item in items)
    ):
        return "BIL"

    doc_types = {
        ("Sales Invoice", 0): "INV",
        ("Sales Invoice", 1): "CHL",
        ("Delivery Note", 0): "CHL",
        ("Delivery Note", 1): "CHL",
        ("Purchase Invoice", 0): "INV",
        ("Purchase Invoice", 1): "OTH",
        ("Purchase Receipt", 0): "INV",
        ("Purchase Receipt", 1): "CHL",
        ("Stock Entry", 0): "CHL",
        ("Stock Entry", 1): "CHL",
        ("Subcontracting Receipt", 0): "CHL",
        ("Subcontracting Receipt", 1): "CHL",
        ("Asset Movement", 0): "CHL",
        ("Asset Movement", 1): "CHL",
    }

    return doc_types.get((doc.doctype, int(is_inward_transaction(doc))))


def _get_expected_ewaybill_total(doc):
    grand_total_fieldname = (
        "base_grand_total" if doc.get("disable_rounded_total", 1) else "base_rounded_total"
    )
    total = doc.get(grand_total_fieldname)
    if total is None:
        total = doc.get("grand_total")

    if total is None:
        return None

    total = abs(flt(total))

    # Mirror generation (GSTTransactionData.update_totals_for_refund): Output Refund
    # tax rows are subtracted from the amount sent as totInvValue
    for row in doc.get("taxes") or []:
        if getattr(row, "gst_tax_type", None) in GST_REFUND_TAX_TYPES:
            total -= flt(getattr(row, "base_tax_amount_after_discount_amount", 0))

    return flt(total, 2)


@frappe.whitelist()
def mark_e_waybill_as_generated(doctype: str, docname: str, values: str | dict | frappe._dict):
    """Permission check not required as load_doc checks permissions."""
    doc = load_doc(doctype, docname, "submit")
    values = frappe.parse_json(values)
    result = {
        "ewayBillNo": get_validated_e_waybill_number(values.ewaybill),
        "ewayBillDate": values.e_waybill_date,
        "validUpto": values.valid_upto,
        "e_waybill_status": "Manually Generated",
    }

    log_and_process_e_waybill_generation(doc, result)

    return send_updated_doc(doc)


@frappe.whitelist()
def mark_e_waybill_as_cancelled(doctype: str, docname: str, values: str | dict | frappe._dict):
    """Permission check not required as load_doc checks permissions."""
    doc = load_doc(doctype, docname, "cancel")
    values = frappe.parse_json(values)
    result = frappe._dict(
        {
            "cancelDate": values.cancelled_on,
            "e_waybill_status": "Manually Cancelled",
        }
    )
    log_and_process_e_waybill_cancellation(doc, values, result)

    return send_updated_doc(doc)


def attach_e_waybill_pdf(doc, log=None):
    pdf_content = frappe.get_print(
        "e-Waybill Log",
        doc.ewaybill,
        doc=log,
        no_letterhead=True,
        as_pdf=True,
    )

    pdf_filename = get_pdf_filename(doc.ewaybill)
    delete_file(doc, pdf_filename)
    save_file(pdf_filename, pdf_content, doc.doctype, doc.name, is_private=1)
    publish_pdf_update(doc)


def delete_file(doc, filename):
    filename, extn = os.path.splitext(filename)

    for file in frappe.get_all(
        "File",
        filters=[
            ["attached_to_doctype", "=", doc.doctype],
            ["attached_to_name", "=", doc.name],
            ["file_name", "like", f"{filename}%"],
            ["file_name", "like", f"%{extn}"],
        ],
        pluck="name",
    ):
        frappe.delete_doc("File", file, force=True, ignore_permissions=True)


def publish_pdf_update(doc, pdf_deleted=False):
    get_docinfo(doc)

    # if it's a request, frappe.response["docinfo"] will get synced automatically
    if is_response_pending():
        return

    frappe.publish_realtime(
        "e_waybill_pdf_update",
        {
            "docinfo": frappe.response["docinfo"],
            "pdf_deleted": pdf_deleted,
        },
        doctype=doc.doctype,
        docname=doc.name,
    )


def get_pdf_filename(e_waybill_number):
    return f"e-Waybill_{e_waybill_number}.pdf"


@frappe.whitelist()
def get_valid_and_invalid_e_waybill_log(
    doctype: str,
    docs: str | list,
):
    """
    - Validate e-Waybill Log
    - If not latest update
    - Return Valid e-waybill no and invalid documents
    """
    frappe.has_permission("e-Waybill Log", "print", throw=True)

    docs = json.loads(docs) if isinstance(docs, str) else docs

    valid_log, invalid_log = [], []

    e_waybill_map = {
        doc.name: doc.ewaybill
        for doc in frappe.get_all(doctype, filters={"name": ["in", docs]}, fields=["name", "ewaybill"])
    }

    e_waybill_log = {
        log.name: log
        for log in frappe.get_all(
            "e-Waybill Log",
            filters={"name": ["in", e_waybill_map.values()]},
            fields=["name", "is_latest_data"],
        )
    }

    for docname in docs:
        form_link = f"""<strong>{get_link_to_form(doctype, docname)}</strong>"""
        e_waybill_no = e_waybill_map.get(docname)

        if not e_waybill_no:
            invalid_log.append({"link": form_link, "reason": "Has no e-Waybill No."})
            continue

        log = e_waybill_log.get(e_waybill_no)

        if not log:
            invalid_log.append({"link": form_link, "reason": "Has no e-Waybill Log"})
            continue

        if log.is_latest_data:
            valid_log.append(e_waybill_no)
            continue

        try:
            fetch_e_waybill_data(doctype=doctype, docname=docname, attach=False)
            valid_log.append(e_waybill_no)
        except Exception:
            invalid_log.append({"link": form_link, "reason": "Cannot fetch latest data"})

    if not valid_log:
        frappe.throw(_("No Valid e-Waybill log found."))

    return {"valid_log": valid_log, "invalid_log": invalid_log}


#######################################################################################
### Other Utility Functions ###########################################################
#######################################################################################


def log_and_process_e_waybill(doc, log_data, fetch=False, comment=None):
    log = log_e_waybill(log_data, comment)
    update_onload(doc, "e_waybill_info", log_data)

    if log.is_cancelled or fetch:
        # the slow bits: after the response
        run_after_response_or_enqueue(
            _process_e_waybill, doc, _("e-Waybill fetch / attach failed"), doc=doc, log=log, fetch=fetch
        )


def log_e_waybill(log_data, comment=None):
    #  fallback to e-Waybill number to avoid duplicate entry error
    log_name = log_data.pop("name", log_data.get("e_waybill_number"))
    try:
        log = frappe.get_doc("e-Waybill Log", log_name)
    except frappe.DoesNotExistError:
        log = frappe.new_doc("e-Waybill Log")
        frappe.clear_last_message()

    log.update(log_data)
    log.save(ignore_permissions=True)

    if comment:
        log.add_comment(text=comment)

    return log


def _process_e_waybill(doc, log, fetch=False):
    if log.is_cancelled:
        delete_file(doc, get_pdf_filename(log.name))
        publish_pdf_update(doc, pdf_deleted=True)

    ### Fetch Data

    if not fetch:
        return

    _fetch_e_waybill_data(doc, log)
    commit()  # after fetch

    ### Attach PDF

    if not frappe.get_cached_value("GST Settings", "GST Settings", "attach_e_waybill_print"):
        return

    attach_e_waybill_pdf(doc, log)


def update_e_waybill_log_for_extention(
    values, doc, result=None, scheduled=False, scheduled_time=None, fetch=False
):
    if not doc or not values:
        return

    if not scheduled and not result:
        return

    values_in_comment = {
        "Transit Type": values.transit_type,
        "Vehicle No": values.vehicle_no,
        "LR No": values.lr_no,
        "LR Date": values.lr_date,
        "Mode of Transport": values.mode_of_transport,
        "Remaining Distance": values.remaining_distance,
        "Current Place": values.current_place,
        "Current Pincode": values.current_pincode,
        "Consignment Status": values.consignment_status,
        "Reason": values.reason,
        "Remark": values.remark,
    }

    if scheduled:
        comment_prefix = f"e-Waybill extention has been scheduled for {frappe.bold(scheduled_time)}"
        extension_data = json.dumps(values, indent=4)

        log_data = {
            "e_waybill_number": doc.ewaybill,
            "extension_scheduled": 1,
            "extension_data": extension_data,
            "extension_reason_code": values.reason,
            "extension_remark": values.remark,
        }

    else:
        comment_prefix = "e-Waybill has been extended"
        extended_validity_date = parse_datetime(result.validUpto, day_first=True)

        values_in_comment.update(
            {
                "LR No": doc.lr_no,
                "LR Date": doc.lr_date,
                "GST Vehicle Type": values.gst_vehicle_type,
                "Valid Upto": extended_validity_date,
            }
        )

        log_data = {
            "name": doc.ewaybill,
            "updated_on": parse_datetime(result.updatedDate, day_first=True),
            "valid_upto": extended_validity_date,
            "is_latest_data": 0,
            "extension_scheduled": 0,
        }

    comment = _("{prefix} by {user}.<br><br> New Details are: <br>").format(
        prefix=comment_prefix,
        user=frappe.bold(get_fullname()),
    )

    for key, value in values_in_comment.items():
        if value:
            comment += f"{frappe.bold(_(key))}: {value} <br>"

    log_and_process_e_waybill(
        doc,
        log_data,
        fetch=fetch,
        comment=comment,
    )


def update_transaction(doc, values):
    transporter_name = (
        frappe.db.get_value("Supplier", values.transporter, "supplier_name") if values.transporter else None
    )

    data = {
        "transporter": values.transporter,
        "transporter_name": transporter_name,
        "gst_transporter_id": values.gst_transporter_id,
        "vehicle_no": values.vehicle_no,
        "distance": cint(values.distance),
        "lr_no": values.lr_no,
        "lr_date": values.lr_date,
        "mode_of_transport": values.mode_of_transport,
        "gst_vehicle_type": values.gst_vehicle_type,
    }

    if doc.doctype in ["Sales Invoice", "Delivery Note"]:
        data["port_address"] = values.port_address

    doc.db_set(data)
    doc.save_version()

    if doc.doctype in ("Delivery Note", "Stock Entry", "Subcontracting Receipt", "Asset Movement"):
        doc._sub_supply_type = SUB_SUPPLY_TYPES[values.sub_supply_type]
    if doc.doctype in ("Delivery Note", "Stock Entry", "Asset Movement"):
        doc._sub_supply_desc = values.sub_supply_desc


def get_e_waybill_info(doc):
    return frappe.db.get_value(
        "e-Waybill Log",
        doc.ewaybill,
        (
            "created_on",
            "valid_upto",
            "is_generated_in_sandbox_mode",
            "extension_scheduled",
        ),
        as_dict=True,
    )


def get_validated_e_waybill_number(ewaybill: str):
    ewaybill = ewaybill.replace(" ", "")

    if len(ewaybill) not in (12, 14):
        frappe.throw(_("e-Waybill Number should be 12 or 14 digits long"))

    if not ewaybill.isdigit():
        frappe.throw(_("e-Waybill Number should be numeric"))

    return ewaybill


def get_address_map(doc):
    """
    Return address names for bill_to, bill_from, ship_to, ship_from
    """

    address_fields = ADDRESS_FIELDS.get(doc.doctype, {})
    out = frappe._dict()

    for key, field in address_fields.items():
        out[key] = doc.get(field)

    return out


@frappe.whitelist()
def get_source_destination_address(doctype: str, docname: str, address_type: str):
    # using load_doc for onload trigger required for stock entry.
    doc = load_doc(doctype, docname)
    address_map = get_billing_shipping_address_map(doc)

    if address_type == "source_address":
        address_name = address_map.ship_from or address_map.bill_from

    elif address_type == "destination_address":
        address_name = address_map.ship_to or address_map.bill_to

    else:
        frappe.throw(_("Invalid address type"))

    return frappe.get_doc("Address", address_name)


def get_billing_shipping_address_map(doc):
    """
    Set address for bill_to, bill_from, ship_to, ship_from
    """
    address = get_address_map(doc)

    address.ship_to = (
        doc.get("port_address") if (is_foreign_doc(doc) and doc.get("port_address")) else address.ship_to
    )

    if doc.get("is_return"):
        address.bill_from, address.bill_to = address.bill_to, address.bill_from
        address.ship_from, address.ship_to = address.ship_to, address.ship_from

    return address


#######################################################################################
### e-Waybill Data Generation #########################################################
#######################################################################################


class EWaybillData(GSTTransactionData):
    def __init__(self, *args, **kwargs):
        self.for_json = kwargs.pop("for_json", False)
        self.exclude_reverse_charge_tax = True

        super().__init__(*args, **kwargs)

        self.validate_settings()
        self.validate_doctype_for_e_waybill()

    def get_data(self, *, with_irn=False):
        self.validate_transaction()

        if with_irn:
            return self.get_data_with_irn()

        self.set_transaction_details()
        self.set_item_list()
        self.set_transporter_details()
        self.set_party_address_details()
        self.validate_distance_for_same_pincode()

        return self.get_transaction_data()

    def get_data_with_irn(self):
        self.set_transporter_details()
        self.set_party_address_details()
        self.validate_distance_for_same_pincode()

        return self.sanitize_data(
            {
                "Irn": self.doc.irn,
                "Distance": self.transaction_details.distance,
                "TransMode": str(self.transaction_details.mode_of_transport),
                "TransId": self.transaction_details.gst_transporter_id,
                "TransName": self.transaction_details.transporter_name,
                "TransDocDt": self.transaction_details.lr_date,
                "TransDocNo": self.transaction_details.lr_no,
                "VehNo": self.transaction_details.vehicle_no,
                "VehType": self.transaction_details.vehicle_type,
            }
        )

    def get_data_for_cancellation(self, values):
        self.validate_if_e_waybill_is_set()
        self.validate_if_ewaybill_can_be_cancelled()

        return {
            "ewbNo": self.doc.ewaybill,
            "cancelRsnCode": CANCEL_REASON_CODES[values.reason],
            "cancelRmrk": values.remark if values.remark else values.reason,
        }

    def get_update_vehicle_data(self, values):
        self.validate_if_e_waybill_is_set()
        self.check_e_waybill_validity()
        self.validate_mode_of_transport()
        self.set_transporter_details()

        return {
            "ewbNo": self.doc.ewaybill,
            "vehicleNo": self.transaction_details.vehicle_no,
            "fromPlace": self.sanitize_value(values.place_of_change, regex=3, max_length=50),
            "fromState": int(STATE_NUMBERS[values.state]),
            "reasonCode": int(UPDATE_VEHICLE_REASON_CODES[values.reason]),
            "reasonRem": self.sanitize_value(values.remark, regex=3),
            "transDocNo": self.transaction_details.lr_no,
            "transDocDate": self.transaction_details.lr_date,
            "transMode": self.transaction_details.mode_of_transport,
            "vehicleType": self.transaction_details.vehicle_type,
        }

    def get_update_transporter_data(self, values):
        self.validate_if_e_waybill_is_set()
        self.check_e_waybill_validity()

        return {
            "ewbNo": self.doc.ewaybill,
            "transporterId": values.gst_transporter_id,
        }

    def get_extend_validity_data(self, values):
        self.validate_if_e_waybill_is_set()
        self.validate_if_e_waybill_can_be_extend()
        self.validate_mode_of_transport()
        self.validate_transit_type(values)
        self.validate_remaining_distance(values)
        self.set_transporter_details()

        extension_details = {
            "ewbNo": int(self.doc.ewaybill),
            "vehicleNo": self.transaction_details.vehicle_no,
            "fromPlace": self.sanitize_value(values.current_place, regex=3, max_length=50),
            "fromState": STATE_NUMBERS[values.current_state],
            "fromPincode": int(values.current_pincode),
            "remainingDistance": cint(values.remaining_distance),
            "transDocNo": self.transaction_details.lr_no,
            "transDocDate": self.transaction_details.lr_date,
            "transMode": self.transaction_details.mode_of_transport,
            "consignmentStatus": CONSIGNMENT_STATUS[values.consignment_status],
            "transitType": (TRANSIT_TYPES[values.transit_type] if values.transit_type else ""),
            "extnRsnCode": EXTEND_VALIDITY_REASON_CODES[values.reason],
            "extnRemarks": self.sanitize_value(values.remark if values.remark else values.reason, regex=3),
        }

        if values.consignment_status == "In Transit":
            extension_details.update(
                {
                    "addressLine1": self.sanitize_value(values.address_line1, regex=3),
                    "addressLine2": self.sanitize_value(values.address_line2, regex=3),
                    "addressLine3": self.sanitize_value(values.address_line3, regex=3),
                    "transMode": "In Transit",
                }
            )

        return extension_details

    def validate_transaction(self):
        super().validate_transaction()

        if self.doc.ewaybill:
            frappe.throw(
                _("e-Waybill already generated for {0} {1}").format(
                    _(self.doc.doctype), frappe.bold(self.doc.name)
                ),
                exc=AlreadyGeneratedError,
            )

        self.validate_applicability()
        self.validate_bill_no_for_purchase()

    def validate_settings(self):
        if not self.settings.enable_e_waybill:
            frappe.throw(
                _("Please enable e-Waybill in GST Settings"),
                exc=NotApplicableError,
            )

    def validate_applicability(self):
        """
        Validates:
        - Required fields
        - Atleast one item with HSN for goods is required
        - Basic transporter details must be present
        - Sales Invoice with same company and billing gstin
        - Inward Stock Transfer with same company and supplier gstin
        - Outward Material Transfer with different company and supplier gstin
        """

        address = ADDRESS_FIELDS.get(self.doc.doctype)
        for key in ("bill_from", "bill_to"):
            if not self.doc.get(address[key]):
                frappe.throw(
                    _("{0} is required to generate e-Waybill").format(_(address[key])),
                    exc=frappe.MandatoryError,
                )

        # Atleast one item with HSN code of goods is required
        has_atleast_one_goods_item = any(
            not item.gst_hsn_code.startswith(SERVICE_HSN_PREFIX) for item in self._items
        )

        if not has_atleast_one_goods_item:
            frappe.throw(
                _("e-Waybill cannot be generated because all items have service HSN codes"),
                title=_("Invalid Data"),
                exc=NotApplicableError,
            )

        if not self.doc.gst_transporter_id:
            self.validate_mode_of_transport()

        if not is_same_gstin_allowed(self.doc):
            self.validate_same_gstin()

    def validate_same_gstin(self):
        if self.doc.doctype == "Delivery Note":
            return

        party_gstin_fieldname = (
            "billing_address_gstin" if self.doc.doctype in SALES_DOCTYPES else "supplier_gstin"
        )
        if self.doc.company_gstin == self.doc.get(party_gstin_fieldname):
            frappe.throw(
                _("e-Waybill cannot be generated because party GSTIN is same as company GSTIN"),
                title=_("Invalid Data"),
                exc=NotApplicableError,
            )

    def validate_bill_no_for_purchase(self):
        if (
            self.doc.doctype == "Purchase Invoice"
            and not self.doc.is_return
            and not self.doc.bill_no
            and self.doc.gst_category != "Unregistered"
        ):
            frappe.throw(
                _("Bill No is mandatory to generate e-Waybill for Purchase Invoice"),
                title=_("Invalid Data"),
                exc=frappe.MandatoryError,
            )

    def validate_doctype_for_e_waybill(self):
        if self.doc.doctype not in PERMITTED_DOCTYPES:
            frappe.throw(
                _("{0} is not supported for e-Waybill actions").format(self.doc.doctype),
                title=_("Unsupported DocType"),
                exc=NotApplicableError,
            )

    def validate_if_e_waybill_is_set(self):
        if not self.doc.ewaybill:
            frappe.throw(_("No e-Waybill found for this document"))

    def check_e_waybill_validity(self):
        # this works because we do run_onload in load_doc above
        valid_upto = self.doc.get_onload().get("e_waybill_info", {}).get("valid_upto")

        if valid_upto and get_datetime(valid_upto) < get_datetime():
            frappe.throw(_("e-Waybill cannot be modified after its validity is over"))

    def validate_if_e_waybill_can_be_extend(self):
        # this works because we do run_onload in load_doc above
        valid_upto = get_datetime(self.doc.get_onload().get("e_waybill_info", {}).get("valid_upto"))

        now = get_datetime()
        extend_after = add_to_date(valid_upto, hours=-8, as_datetime=True)
        extend_before = add_to_date(valid_upto, hours=8, as_datetime=True)

        if now < extend_after or now > extend_before:
            frappe.throw(
                _(
                    "e-Waybill can be extended between 8 hours before expiry time and 8 hours after expiry time."
                    "<br><br>Instead you can schedule the extension of e-Waybill."
                ),
                title=_("Cannot Extend Now"),
            )

        if self.doc.gst_transporter_id and self.doc.gst_transporter_id != self.doc.company_gstin:
            frappe.throw(
                _(
                    "e-Waybill cannot be extended by you as GST Transporter ID is assigned. Ask the transporter to extend the e-Waybill."
                )
            )

    def validate_remaining_distance(self, values):
        if not values.remaining_distance:
            frappe.throw(_("Distance is mandatory to extend the validity of e-Waybill"))

        if self.doc.distance and values.remaining_distance > self.doc.distance:
            frappe.throw(
                _(
                    "Remaining distance should be less than or equal to actual distance mentioned during the generation of e-Waybill"
                )
            )

    def validate_transit_type(self, values):
        if values.consignment_status == "In Movement":
            values.transit_type = ""

        if values.consignment_status == "In Transit" and not values.transit_type:
            frappe.throw(
                _("Transit Type is should be one of {0}").format(frappe.bold(" ,".join(TRANSIT_TYPES)))
            )

    def validate_if_ewaybill_can_be_cancelled(self):
        cancel_upto = add_to_date(
            # this works because we do run_onload in load_doc above
            get_datetime(self.doc.get_onload().get("e_waybill_info", {}).get("created_on")),
            days=1,
            as_datetime=True,
        )

        if cancel_upto < get_datetime():
            frappe.throw(_("e-Waybill can be cancelled only within 24 Hours of its generation"))

    def get_all_item_details(self):
        if len(self._items) <= ITEM_LIMIT:
            return super().get_all_item_details()

        hsn_wise_items = {}

        for item in super().get_all_item_details():
            hsn_wise_details = hsn_wise_items.setdefault(
                (item.hsn_code, item.uom, item.tax_rate),
                frappe._dict(
                    hsn_code=item.hsn_code,
                    uom=item.uom,
                    item_name="",
                    cgst_rate=item.cgst_rate,
                    sgst_rate=item.sgst_rate,
                    igst_rate=item.igst_rate,
                    cess_rate=item.cess_rate,
                    cess_non_advol_rate=item.cess_non_advol_rate,
                    item_no=item.item_no,
                    qty=0,
                    taxable_amount=0,
                    non_taxable_amount=0,
                ),
            )

            hsn_wise_details.qty += item.qty
            hsn_wise_details.taxable_amount += item.taxable_amount
            hsn_wise_details.non_taxable_amount += item.non_taxable_amount

        if len(hsn_wise_items) > ITEM_LIMIT:
            frappe.throw(
                _("e-Waybill can only be generated for upto {0} HSN/SAC Codes").format(ITEM_LIMIT),
                title=_("HSN/SAC Limit Exceeded"),
            )

        return hsn_wise_items.values()

    def update_item_details(self, item_details, item):
        if not self.doc.get("is_reverse_charge"):
            return

        for tax in GST_TAX_TYPES:
            item_details.update({f"{tax}_amount": 0, f"{tax}_rate": 0})

    def update_transaction_details(self):
        # first HSN Code for goods
        doc = self.doc
        main_hsn_code = next(
            row.gst_hsn_code for row in self._items if not row.gst_hsn_code.startswith(SERVICE_HSN_PREFIX)
        )

        self.transaction_details.update(
            sub_supply_desc="",
            main_hsn_code=main_hsn_code,
        )

        default_supply_types = {
            # Key: (doctype, is_return)
            ("Sales Invoice", 0): {
                "supply_type": "O",
                "sub_supply_type": 1,  # Supply
                "document_type": "INV",
            },
            ("Sales Invoice", 1): {
                "supply_type": "I",
                "sub_supply_type": 7,  # Sales Return
                "document_type": "CHL",
            },
            ("Delivery Note", 0): {
                "supply_type": "O",
                "sub_supply_type": doc.get("_sub_supply_type", ""),
                "sub_supply_desc": doc.get("_sub_supply_desc", ""),
                "document_type": "CHL",
            },
            ("Delivery Note", 1): {
                "supply_type": "I",
                "sub_supply_type": doc.get("_sub_supply_type", ""),
                "sub_supply_desc": doc.get("_sub_supply_desc", ""),
                "document_type": "CHL",
            },
            ("Purchase Invoice", 0): {
                "supply_type": "I",
                "sub_supply_type": 1,  # Supply
                "document_type": "INV",
            },
            ("Purchase Invoice", 1): {
                "supply_type": "O",
                "sub_supply_type": 8,  # Others
                "document_type": "OTH",
                "sub_supply_desc": "Purchase Return",
            },
            ("Purchase Receipt", 0): {
                "supply_type": "I",
                "sub_supply_type": 1,  # Supply
                "document_type": "INV",
            },
            ("Purchase Receipt", 1): {
                "supply_type": "O",
                "sub_supply_type": 8,  # Others
                "document_type": "CHL",
                "sub_supply_desc": "Purchase Return",
            },
            ("Stock Entry", 0): {
                "supply_type": "O",
                "sub_supply_type": doc.get("_sub_supply_type", ""),
                "sub_supply_desc": doc.get("_sub_supply_desc", ""),
                "document_type": "CHL",
            },
            ("Stock Entry", 1): {
                "supply_type": "I",
                "sub_supply_type": doc.get("_sub_supply_type", ""),
                "document_type": "CHL",
            },
            ("Subcontracting Receipt", 0): {
                "supply_type": "I",
                "sub_supply_type": doc.get("_sub_supply_type", ""),
                "document_type": "CHL",
            },
            ("Subcontracting Receipt", 1): {
                "supply_type": "O",
                "sub_supply_type": doc.get("_sub_supply_type", ""),
                "document_type": "CHL",
            },
            ("Asset Movement", 0): {
                "supply_type": "O",
                "sub_supply_type": doc.get("_sub_supply_type", ""),
                "sub_supply_desc": doc.get("_sub_supply_desc", ""),
                "document_type": "CHL",
            },
            # purpose == "Receipt"
            ("Asset Movement", 1): {
                "supply_type": "I",
                "sub_supply_type": doc.get("_sub_supply_type", ""),
                "sub_supply_desc": doc.get("_sub_supply_desc", ""),
                "document_type": "CHL",
            },
        }

        self.transaction_details.update(
            default_supply_types.get((doc.doctype, int(is_inward_transaction(doc))), {})
        )

        if is_foreign_doc(self.doc):
            self.transaction_details.update(sub_supply_type=3)  # Export
            if not doc.is_export_with_gst:
                self.transaction_details.update(document_type="BIL")

        if (
            doc.doctype in ("Sales Invoice", "Purchase Invoice")
            and not doc.is_return
            and all(item.gst_treatment not in TAXABLE_GST_TREATMENTS for item in self._items)
        ):
            self.transaction_details.update(document_type="BIL")

        self.transaction_details.name = get_e_waybill_doc_no(self.doc)

    def set_party_address_details(self):
        self.set_address_gstin_map()

        transaction_type = 1
        address = get_billing_shipping_address_map(self.doc)
        has_different_to_address = address.ship_to and address.ship_to != address.bill_to

        has_different_from_address = address.ship_from and address.ship_from != address.bill_from

        self.bill_to = self.get_address_details(address.bill_to)
        self.bill_from = self.get_address_details(address.bill_from)

        # Defaults
        self.ship_to = self.bill_to.copy()
        self.ship_from = self.bill_from.copy()

        # for SEZ, e-Waybill API expects billing state as 96 - Other Countries
        # only billing state (fromStateCode/toStateCode), not shipping (actFromStateCode/actToStateCode)
        # ERROR CODE: 641, 642
        for side in (self.bill_from, self.bill_to):
            if side.gst_category == "SEZ":
                side.state_number = 96

        if has_different_to_address:
            self.ship_to = self.get_address_details(address.ship_to)

            # if same gstin then regular transaction, once Ship To GSTIN is sent
            if is_ship_to_gstin_applicable(self.settings):
                has_different_to_address = (
                    self.ship_to.gstin != self.bill_to.gstin or self.ship_to.gstin == "URP"
                )

        if has_different_to_address and has_different_from_address:
            transaction_type = 4
            self.ship_from = self.get_address_details(address.ship_from)

        elif has_different_from_address:
            transaction_type = 3
            self.ship_from = self.get_address_details(address.ship_from)

        elif has_different_to_address:
            transaction_type = 2

        self.transaction_details.transaction_type = transaction_type

        to_party = self.transaction_details.party_name
        from_party = self.transaction_details.company_name

        if self.doc.doctype in BUYING_DOCTYPES:
            to_party, from_party = from_party, to_party

        if is_inward_transaction(self.doc):
            to_party, from_party = from_party, to_party

        self.bill_to.legal_name = to_party or self.bill_to.address_title
        self.bill_from.legal_name = from_party or self.bill_from.address_title

        self.ship_to.legal_name = (
            self.bill_to.legal_name
            if self.ship_to.gstin == self.bill_to.gstin
            else self.ship_to.address_title
        )

    def get_address_details(self, *args, **kwargs):
        address_details = super().get_address_details(*args, **kwargs)
        address_details.state_number = int(address_details.state_number)

        return address_details

    def validate_distance_for_same_pincode(self):
        """
        1. For same pincode, distance should be between 1 and 100 km.

        2. e-Waybill portal doesn't return distance where from and to pincode is same.
        Hardcode distance to 1 km to simplify and automate this.
        Accuracy of distance is immaterial and used only for e-Waybill validity determination.
        """

        if self.ship_from.pincode != self.ship_to.pincode:
            return

        if self.transaction_details.distance > 100:
            frappe.throw(
                _(
                    "Distance should be less than 100km when the PIN Code is same"
                    " for Dispatch and Shipping Address"
                )
            )

        if self.transaction_details.distance == 0:
            self.transaction_details.distance = 1

    def get_transaction_data(self):
        if self.sandbox_mode:
            REGISTERED_GSTIN = "05AAACG2115R1ZN"
            OTHER_GSTIN = "05AAACG2140A1ZL"
            SEZ_GSTIN = "27AAJCS5738D1Z6"
            SHIPPING_GSTIN = SANDBOX_SHIP_TO["gstin"]

            self.transaction_details.update(
                {
                    "company_gstin": REGISTERED_GSTIN,
                    "name": (random_string(6).lstrip("0") if not frappe.flags.in_test else "test_invoice_no"),
                }
            )

            # to ensure company_gstin is inline with company address gstin
            sandbox_gstin = {
                # (doctype, is_return): (bill_from, bill_to)
                ("Sales Invoice", 0): (REGISTERED_GSTIN, OTHER_GSTIN),
                ("Sales Invoice", 1): (OTHER_GSTIN, REGISTERED_GSTIN),
                ("Purchase Invoice", 0): (OTHER_GSTIN, REGISTERED_GSTIN),
                ("Purchase Invoice", 1): (REGISTERED_GSTIN, OTHER_GSTIN),
                ("Purchase Receipt", 0): (OTHER_GSTIN, REGISTERED_GSTIN),
                ("Purchase Receipt", 1): (REGISTERED_GSTIN, OTHER_GSTIN),
                ("Delivery Note", 0): (REGISTERED_GSTIN, OTHER_GSTIN),
                ("Delivery Note", 1): (OTHER_GSTIN, REGISTERED_GSTIN),
                ("Stock Entry", 0): (REGISTERED_GSTIN, OTHER_GSTIN),
                ("Stock Entry", 1): (OTHER_GSTIN, REGISTERED_GSTIN),
                ("Subcontracting Receipt", 0): (OTHER_GSTIN, REGISTERED_GSTIN),
                ("Subcontracting Receipt", 1): (REGISTERED_GSTIN, OTHER_GSTIN),
                ("Asset Movement", 0): (REGISTERED_GSTIN, OTHER_GSTIN),
                ("Asset Movement", 1): (OTHER_GSTIN, REGISTERED_GSTIN),
            }

            if self.bill_from.gstin == self.bill_to.gstin:
                sandbox_gstin.update(
                    {
                        ("Delivery Note", 0): (REGISTERED_GSTIN, REGISTERED_GSTIN),
                        ("Delivery Note", 1): (REGISTERED_GSTIN, REGISTERED_GSTIN),
                        ("Stock Entry", 0): (REGISTERED_GSTIN, REGISTERED_GSTIN),
                        ("Asset Movement", 0): (REGISTERED_GSTIN, REGISTERED_GSTIN),
                        ("Asset Movement", 1): (REGISTERED_GSTIN, REGISTERED_GSTIN),
                    }
                )

            def _get_sandbox_gstin(address, key):
                if address.gstin == "URP":
                    return address.gstin

                gstin = sandbox_gstin.get((self.doc.doctype, int(is_inward_transaction(self.doc))))[key]

                # SEZ party (non-company side) needs a different GSTIN
                if address.gst_category == "SEZ" and gstin == OTHER_GSTIN:
                    return SEZ_GSTIN

                return gstin

            self.bill_from.gstin = _get_sandbox_gstin(self.bill_from, 0)
            self.bill_to.gstin = _get_sandbox_gstin(self.bill_to, 1)

            if (
                self.ship_to.gstin != "URP"
                and self.transaction_details.transaction_type in SHIP_TO_TRANSACTION_TYPES
            ):
                self.ship_to.gstin = SHIPPING_GSTIN

        if self.doc.get("is_return") or self.bill_to.gst_category == "SEZ":
            to_state_code = self.bill_to.state_number
        else:
            to_state_code = int(self.transaction_details.pos_state_code)

        data = {
            "userGstin": self.transaction_details.company_gstin,
            "supplyType": self.transaction_details.supply_type,
            "subSupplyType": self.transaction_details.sub_supply_type,
            "subSupplyDesc": self.transaction_details.sub_supply_desc,
            "docType": self.transaction_details.document_type,
            "docNo": self.transaction_details.name,
            "docDate": self.transaction_details.date,
            "transactionType": self.transaction_details.transaction_type,
            "fromTrdName": self.bill_from.legal_name,
            "fromGstin": self.bill_from.gstin,
            "fromAddr1": self.ship_from.address_line1,
            "fromAddr2": self.ship_from.address_line2,
            "fromPlace": self.ship_from.city,
            "fromPincode": self.ship_from.pincode,
            "fromStateCode": self.bill_from.state_number,
            "actFromStateCode": self.ship_from.state_number,
            "toTrdName": self.bill_to.legal_name,
            "toGstin": self.bill_to.gstin,
            "toAddr1": self.ship_to.address_line1,
            "toAddr2": self.ship_to.address_line2,
            "toPlace": self.ship_to.city,
            "toPincode": self.ship_to.pincode,
            "toStateCode": to_state_code,
            "actToStateCode": self.ship_to.state_number,
            "totalValue": self.transaction_details.total,
            "cgstValue": self.transaction_details.total_cgst_amount,
            "sgstValue": self.transaction_details.total_sgst_amount,
            "igstValue": self.transaction_details.total_igst_amount,
            "cessValue": self.transaction_details.total_cess_amount,
            "cessNonAdvolValue": self.transaction_details.total_cess_non_advol_amount,
            "otherValue": (
                self.transaction_details.rounding_adjustment
                + self.transaction_details.other_charges
                - self.transaction_details.discount_amount
            ),
            "totInvValue": self.transaction_details.grand_total,
            "transMode": self.transaction_details.mode_of_transport,
            "transDistance": self.transaction_details.distance,
            "transporterName": self.transaction_details.transporter_name,
            "transporterId": self.transaction_details.gst_transporter_id,
            "transDocNo": self.transaction_details.lr_no,
            "transDocDate": self.transaction_details.lr_date,
            "vehicleNo": self.transaction_details.vehicle_no,
            "vehicleType": self.transaction_details.vehicle_type,
            "itemList": self.item_list,
            "mainHsnCode": self.transaction_details.main_hsn_code,
        }

        if (
            is_ship_to_gstin_applicable(self.settings)
            and self.transaction_details.transaction_type in SHIP_TO_TRANSACTION_TYPES
        ):
            data.update(
                {
                    "shipToGSTIN": self.ship_to.gstin,
                    "shipToTradeName": self.ship_to.legal_name,
                }
            )

        if self.for_json:
            for key, value in (
                # keys that are different in for_json
                {
                    "transactionType": "transType",
                    "actFromStateCode": "actualFromStateCode",
                    "actToStateCode": "actualToStateCode",
                    "otherValue": "OthValue",
                    "cessNonAdvolValue": "TotNonAdvolVal",
                }
            ).items():
                data[value] = data.pop(key)

            return data

        return self.sanitize_data(data)

    def get_item_data(self, item_details):
        return {
            "itemNo": item_details.item_no,
            "productName": "",
            "productDesc": item_details.item_name,
            "hsnCode": item_details.hsn_code,
            "qtyUnit": item_details.uom,
            "quantity": item_details.qty,
            # NIC e-Waybill API has a single line-value slot, so the taxable
            # and non-taxable portions are reported together.
            "taxableAmount": item_details.taxable_amount + item_details.non_taxable_amount,
            "sgstRate": item_details.sgst_rate,
            "cgstRate": item_details.cgst_rate,
            "igstRate": item_details.igst_rate,
            "cessRate": item_details.cess_rate,
            "cessNonAdvol": item_details.cess_non_advol_rate,
        }


#######################################################################################
### Auto Cancel e-Waybill Functions ###################################################
#######################################################################################


def before_cancel(doc, method=None):
    """portal cancel can't be undone -> only once the doc cancel is saved."""
    if not doc.get("ewaybill") or not is_api_enabled():
        return

    run_onload(doc)  # can_auto_cancel_e_waybill reads e_waybill_info

    if not can_auto_cancel_e_waybill(doc):
        return

    run_after_response_or_enqueue(
        auto_cancel_e_waybill_for_doc,
        doc,
        _("e-Waybill cancellation failed"),
        doctype=doc.doctype,
        docname=doc.name,
    )


def auto_cancel_e_waybill_for_doc(doctype: str, docname: str):
    doc = load_doc(doctype, docname, "cancel")

    if not doc.ewaybill:
        return

    auto_cancel_e_waybill(doc)


def can_auto_cancel_e_waybill(doc, gst_settings=None, e_waybill_info=None):
    """auto-cancel setting on + e-Waybill still within the 24h cancel window?"""
    gst_settings = gst_settings or frappe.get_cached_doc("GST Settings")

    if not (doc.ewaybill and gst_settings.enable_e_waybill and gst_settings.auto_cancel_e_waybill):
        return False

    e_waybill_info = e_waybill_info or doc.get_onload().get("e_waybill_info", {})
    generated_on = e_waybill_info.get("created_on")
    return bool(generated_on) and add_days(generated_on, 1) >= get_datetime()


def auto_cancel_e_waybill(doc, gst_settings=None, e_waybill_info=None):
    gst_settings = gst_settings or frappe.get_cached_doc("GST Settings")

    if not can_auto_cancel_e_waybill(doc, gst_settings, e_waybill_info):
        return

    values = frappe._dict(
        {
            "reason": gst_settings.reason_for_e_waybill_cancellation,
            "remark": "",
        }
    )

    _cancel_e_waybill(doc, values)

    return True


#######################################################################################
### e-Waybill Threshold Utils #########################################################
#######################################################################################


@frappe.whitelist()
def get_e_waybill_threshold(doctype: str, docname: str):
    frappe.has_permission(doctype, doc=docname, ptype="read", throw=True)

    doc = frappe.get_doc(doctype, docname)
    return _get_e_waybill_threshold(doc)


def _get_e_waybill_threshold(doc, gst_settings=None):
    if not gst_settings:
        gst_settings = frappe.get_cached_doc("GST Settings")

    if is_inter_state_supply(doc):
        return gst_settings.e_waybill_threshold

    return get_intrastate_threshold(doc, gst_settings)


def get_intrastate_threshold(doc, gst_settings=None):
    if not gst_settings:
        gst_settings = frappe.get_cached_doc("GST Settings")

    state = get_source_state_code(doc)

    state_config = get_state_code_wise_config(gst_settings)

    if state in state_config:
        config = state_config[state]
        if not config.get("intrastate_applicable"):
            return None

        return config.get("intrastate_threshold")

    return gst_settings.e_waybill_threshold


def get_state_code_wise_config(gst_settings=None):
    if not gst_settings:
        gst_settings = frappe.get_cached_doc("GST Settings")

    state_config = {}
    for row in gst_settings.get("e_waybill_threshold_for_intrastate") or []:
        if not (state_code := STATE_NUMBERS.get(row.state)):
            continue

        state_config[state_code] = {
            "intrastate_applicable": row.intrastate_applicable,
            "intrastate_threshold": row.intrastate_threshold,
        }

    return state_config
