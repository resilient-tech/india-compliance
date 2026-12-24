import frappe
from frappe import _
from frappe.query_builder.terms import Criterion
from frappe.utils import cint

from india_compliance.gst_india.api_classes.taxpayer_base import otp_handler
from india_compliance.gst_india.api_classes.taxpayer_returns import (
    IMSAPI,
    GSTR2aAPI,
    GSTR2bAPI,
)
from india_compliance.gst_india.doctype.gst_return_log.gst_return_log import (
    create_ims_return_log,
    store_raw_return_data,
)
from india_compliance.gst_india.doctype.gstr_import_log.gstr_import_log import (
    create_import_log,
)
from india_compliance.gst_india.utils import (
    get_party_for_gstin,
    merge_dicts,
    validate_gstin_permission,
)
from india_compliance.gst_india.utils.gstin_info import get_fy, update_gstr_returns_info
from india_compliance.gst_india.utils.gstr_2 import gstr_2a, gstr_2b, ims
from india_compliance.gst_india.utils.gstr_utils import ReturnType
from india_compliance.gst_returns.fields.gstr1 import JsonKey
from india_compliance.gst_returns.fields.gstr2 import Category as GSTRCategory
from india_compliance.gst_returns.fields.gstr2 import RawField2a
from india_compliance.setup_wizard import can_fetch_gstin_info

GSTR_2A_ACTIONS = {
    "B2B": GSTRCategory.B2B,
    "B2BA": GSTRCategory.B2BA,
    "CDN": GSTRCategory.CDNR,
    "CDNA": GSTRCategory.CDNRA,
    "ISD": GSTRCategory.ISD,
    "IMPG": GSTRCategory.IMPG,
    "IMPGSEZ": GSTRCategory.IMPGSEZ,
    "ECOM": GSTRCategory.ECOM,
    "ECOMA": GSTRCategory.ECOMA,
    "TDS": GSTRCategory.TDS,
    "TCS": GSTRCategory.TCS,
}

# the last four are return details the portal adds to a GSTR-1 file
GSTR_1_ONLY_KEYS = {key.value for key in JsonKey if key != JsonKey.B2B} | {
    "fil_dt",
    "filing_typ",
    "gt",
    "cur_gt",
}

IMS_ACTIONS = {
    "B2B": GSTRCategory.B2B,
    "B2BA": GSTRCategory.B2BA,
    "CN": GSTRCategory.B2BCN,
    "CNA": GSTRCategory.B2BCNA,
    "DN": GSTRCategory.B2BDN,
    "DNA": GSTRCategory.B2BDNA,
}


GSTR_MODULES = {
    ReturnType.GSTR2A.value: gstr_2a,
    ReturnType.GSTR2B.value: gstr_2b,
    ReturnType.IMS.value: ims,
}

IMPORT_CATEGORY = ("IMPG", "IMPGSEZ")

ISD_CATEGORY = ("ISD", "ISDA")

NON_RECONCILE_CATEGORY = ("TDS", "TCS")


def get_gstin_name(gstin_record):
    """Legal name first, as the portal's 2A shows it, else the trade name its 2B shows."""
    return gstin_record.get("legal_name") or gstin_record.get("trade_name")


def download_gstr_2a(gstin, return_periods):
    total_expected_requests = len(return_periods) * len(GSTR_2A_ACTIONS)
    requests_made = 0
    queued_message = False

    return_type = ReturnType.GSTR2A
    api = GSTR2aAPI(gstin)
    for return_period in return_periods:
        is_last_period = return_periods[-1] == return_period

        json_data = frappe._dict({"gstin": gstin, "fp": return_period})
        has_data = False
        logs = []
        queued = []
        for action, category in GSTR_2A_ACTIONS.items():
            requests_made += 1

            frappe.publish_realtime(
                "update_2a_2b_api_progress",
                {
                    "current_progress": requests_made * 100 / total_expected_requests,
                    "return_period": return_period,
                    "is_last_period": is_last_period,
                },
                user=frappe.session.user,
            )

            response = api.get_data(action, return_period)

            if response.error_type == "no_docs_found":
                logs.append({"classification": category.value, "data_not_found": True})
                continue

            # Queued
            if response.token:
                logs.append(
                    {
                        "classification": category.value,
                        "request_id": response.token,
                        "retry_after_mins": cint(response.est),
                    }
                )
                queued_message = True
                queued.append(category)
                continue

            if response.error_type == "not_applicable":
                continue

            if response.error_type:
                frappe.throw(
                    _(
                        "Could not download GSTR-2A {0} data for GSTIN {1} and return period {2}"
                        " from the GST Portal. Please try again."
                    ).format(category.value, gstin, return_period)
                )

            if not (data := response.get(action.lower())):
                frappe.throw(
                    _(
                        "Data received seems to be invalid from the GST Portal. Please try"
                        " again or raise support ticket."
                    ),
                    title=_("Invalid Response Received."),
                )

            # making consistent with GSTR2a upload
            json_data[action.lower()] = data
            has_data = True

        for log in logs:
            create_import_log(gstin, return_type.value, return_period, **log)

        save_gstr_2a(gstin, return_period, json_data, skip=queued)

    if queued_message:
        publish_2a_2b_queued_message()

    if not has_data:
        end_transaction_progress(return_period)


def download_gstr_2b(gstin, return_periods):
    total_expected_requests = len(return_periods)
    requests_made = 0
    queued_message = False
    regeneration_period = None

    api = GSTR2bAPI(gstin)
    for return_period in return_periods:
        has_data = False
        is_last_period = return_periods[-1] == return_period
        requests_made += 1
        frappe.publish_realtime(
            "update_2a_2b_api_progress",
            {
                "current_progress": requests_made * 100 / total_expected_requests,
                "return_period": return_period,
                "is_last_period": is_last_period,
            },
            user=frappe.session.user,
        )

        response = api.get_data(return_period)

        if response.error_type == "not_generated":
            # GSTN cannot generate 2B once 3B for the period is filed
            if is_gstr_3b_filed_on_portal(gstin, return_period):
                create_import_log(
                    gstin,
                    ReturnType.GSTR2B.value,
                    return_period,
                    data_not_found=True,
                    dont_redownload=True,
                )
            elif not regeneration_period:
                regeneration_period = return_period

            continue

        if response.error_type == "no_docs_found":
            create_import_log(gstin, ReturnType.GSTR2B.value, return_period, data_not_found=True)
            continue

        if response.error_type == "not_applicable":
            # eg: M1 & M2 for Quarterly filers
            create_import_log(
                gstin,
                ReturnType.GSTR2B.value,
                return_period,
                data_not_found=True,
                dont_redownload=True,
            )
            continue

        if response.error_type == "queued":
            create_import_log(
                gstin,
                ReturnType.GSTR2B.value,
                return_period,
                request_id=response.requestid,
                retry_after_mins=response.retryTimeInMinutes,
            )
            queued_message = True
            continue

        # sent now, so the form sees it before a later month reaches 100%
        if response.error_type == "requested_before_cutoff_date":
            frappe.publish_realtime(
                "gstr_2a_2b_download_message",
                {
                    "title": _("GSTR-2B Not Available Yet"),
                    "message": _(
                        "GSTR-2B for return period {0} is not available on the GST Portal yet."
                        " Please download it again later."
                    ).format(return_period),
                    "indicator": "orange",
                },
                user=frappe.session.user,
            )
            continue

        if response.error_type:
            frappe.publish_realtime(
                "gstr_2a_2b_download_message",
                {
                    "title": _("GSTR-2B Download Failed"),
                    "message": _(
                        "Could not download GSTR-2B for GSTIN {0} and return period {1} from the GST Portal: {2}"
                    ).format(gstin, return_period, response.error.message),
                    "indicator": "red",
                },
                user=frappe.session.user,
            )
            continue

        has_data = True

        # Handle multiple files for GSTR2B
        if response.data and (file_count := response.data.get("fc")):
            combined = {}
            for file_num in range(1, file_count + 1):
                r = api.get_data(return_period, file_num=file_num)
                if not r.data:
                    frappe.throw(
                        _(
                            "Could not download GSTR-2B file {0} of {1} for GSTIN {2} and return period {3}"
                            " from the GST Portal. Please try again."
                        ).format(file_num, file_count, gstin, return_period)
                    )
                merge_dicts(combined, r.data)

            response = frappe._dict(data=frappe._dict(combined))

        save_gstr_2b(gstin, return_period, response)

    if queued_message:
        publish_2a_2b_queued_message()

    if not has_data:
        end_transaction_progress(return_period)

    if regeneration_period:
        frappe.publish_realtime(
            "regenerate_gstr_2b",
            {
                "gstin": gstin,
                "return_period": regeneration_period,
            },
            user=frappe.session.user,
        )


def is_gstr_3b_filed_on_portal(gstin, return_period):
    # only the portal sync stores an ARN
    if frappe.db.get_value(
        "GST Return Log",
        {"name": f"GSTR3B-{return_period}-{gstin}", "filing_status": "Filed"},
        "acknowledgement_number",
    ):
        return True

    if not can_fetch_gstin_info():
        return False

    # unknown status counts as unfiled: GEN2B then answers for the portal
    company = get_party_for_gstin(gstin, "Company")
    e_filed_list = update_gstr_returns_info(company, gstin, get_fy(return_period), throw=False) or []

    return any(
        info["return_type"] == "GSTR3B"
        and info["return_period"] == return_period
        and info["status"] == "Filed"
        for info in e_filed_list
    )


def download_ims_invoices(gstin, for_upload=False):
    api = IMSAPI(gstin)
    has_queued_invoices = False
    has_non_queued_invoices = False
    json_data = {}

    for action, category in IMS_ACTIONS.items():
        response = api.get_data(action)
        category = category.value

        if response.error_type == "no_docs_found":
            continue

        # Queued
        if response.token:
            create_import_log(
                gstin,
                "IMS",
                "ALL",
                classification=category,
                request_id=response.token,
                retry_after_mins=cint(response.est),
            )
            has_queued_invoices = True
            continue

        json_data[category.lower()] = response.get(category.lower())
        has_non_queued_invoices = True

    save_ims_invoices(gstin, None, json_data)

    create_ims_return_log(gstin)

    if has_queued_invoices:
        publish_ims_queued_message(for_upload)

    if has_non_queued_invoices:
        frappe.publish_realtime(
            "ims_download_completed",
            message={"message": _("Downloaded Invoices successfully")},
            user=frappe.session.user,
        )

    return has_queued_invoices


def is_gstr_1_file(json_data):
    if GSTR_1_ONLY_KEYS.intersection(json_data):
        return True

    # GSTR-1 shares b2b and b2ba with 2A, but only 2A rows have the supplier's filing status
    return any(
        RawField2a.GSTR_1_FILING_STATUS not in supplier
        for section in ("b2b", "b2ba")
        for supplier in json_data.get(section) or []
    )


def save_gstr_2a(gstin, return_period, json_data, skip=()):
    return_type = ReturnType.GSTR2A
    if not json_data or json_data.get("gstin") != gstin or json_data.get("fp") != return_period:
        frappe.throw(
            _(
                "Data received seems to be invalid from the GST Portal. Please try"
                " again or raise support ticket."
            ),
            title=_("Invalid Response Received."),
        )

    raw_data = dict(json_data)
    raw_keys = {category: action.lower() for action, category in GSTR_2A_ACTIONS.items()}
    keep = [raw_keys.get(category, category.value.lower()) for category in skip]

    for action, category in GSTR_2A_ACTIONS.items():
        if action.lower() not in json_data:
            continue

        create_import_log(gstin, return_type.value, return_period, classification=category.value)

        # making consistent with GSTR2b
        json_data[category.value.lower()] = json_data.pop(action.lower())

    store_raw_return_data(gstin, return_type.value, return_period, raw_data, keep=keep)
    save_gstr(gstin, return_type, return_period, json_data, skip=skip)


def save_gstr_2b(gstin, return_period, json_data):
    json_data = json_data.data
    return_type = ReturnType.GSTR2B
    if not json_data or json_data.get("gstin") != gstin:
        frappe.throw(
            _(
                "Data received seems to be invalid from the GST Portal. Please try"
                " again or raise support ticket."
            ),
            title=_("Invalid Response Received."),
        )

    store_raw_return_data(gstin, return_type.value, return_period, dict(json_data))

    create_import_log(gstin, return_type.value, return_period)
    save_gstr(
        gstin,
        return_type,
        return_period,
        json_data.get("docdata"),
        json_data.get("docRejdata"),
        json_data.get("gendt"),
    )
    update_import_history(gstin, return_period)


def save_ims_invoices(gstin, return_period, json_data):
    save_gstr(gstin, ReturnType.IMS, return_period, json_data)


def save_gstr(
    gstin,
    return_type: ReturnType,
    return_period,
    json_data,
    rejected_data=None,
    gen_date_2b=None,
    skip=(),
):
    """Save GSTR data to Inward Supply

    :param return_period: str
    :param json_data: dict of list (GSTR category: suppliers)
    :param gen_date_2b: str (Date when GSTR 2B was generated)
    """
    if not rejected_data:
        rejected_data = {}

    company = get_party_for_gstin(gstin, "Company")
    created = 0
    for category in GSTRCategory:
        gstr = get_data_handler(return_type.value, category.value)
        if not gstr or category in skip:
            continue

        created += (
            gstr(company, gstin, return_period, category.value, gen_date_2b).create_transactions(
                json_data.get(category.value.lower()),
                rejected_data.get(category.value.lower()),
            )
            or 0
        )

    if return_period and not created:
        frappe.publish_realtime(
            "update_2a_2b_transactions_progress",
            {"current_progress": 100, "return_period": return_period},
            user=frappe.session.user,
        )


def get_data_handler(return_type, category):
    return GSTR_MODULES[return_type].get_data_handler(category)


def update_import_history(gstin, return_periods):
    """Updates 2A data availability from 2B Import"""

    if not (
        inward_supplies := frappe.get_all(
            "GST Inward Supply",
            filters={"company_gstin": gstin, "return_period_2b": ("in", return_periods)},
            fields=("sup_return_period as return_period", "classification"),
            distinct=True,
        )
    ):
        return

    log = frappe.qb.DocType("GSTR Import Log")
    logs = (
        frappe.qb.from_(log)
        .select(log.name)
        .where(log.gstin == gstin)
        .where(log.return_type == ReturnType.GSTR2A.value)
        .where(log.data_not_found == 1)
        .where(
            Criterion.any(
                (log.return_period == doc.return_period) & (log.classification == doc.classification)
                for doc in inward_supplies
            )
        )
        .run(pluck=True)
    )

    if not logs:
        return

    frappe.db.set_value("GSTR Import Log", {"name": ("in", logs)}, "data_not_found", 0)


def _download_gstr_2a(gstin, return_period, json_data):
    json_data.gstin = gstin
    json_data.fp = return_period
    received = [category for action, category in GSTR_2A_ACTIONS.items() if action.lower() in json_data]
    skip = [category for category in GSTRCategory if category not in received]
    save_gstr_2a(gstin, return_period, json_data, skip)


def clear_gstr_2a_category(gstin, return_period, classification):
    skip = [category for category in GSTRCategory if category.value != classification]
    save_gstr_2a(gstin, return_period, frappe._dict(gstin=gstin, fp=return_period), skip)


def publish_2a_2b_queued_message():
    frappe.publish_realtime(
        "gstr_2a_2b_download_message",
        {
            "title": _("2A/2B Download Queued"),
            "message": _(
                "Some returns are queued for download at GSTN as there may be large data."
                " We will retry download every few minutes until it succeeds.<br><br>"
                "You can track download status from download dialog."
            ),
        },
        user=frappe.session.user,
    )


def publish_ims_queued_message(for_upload):
    message = _(
        "Some categories are queued for download at GSTN as there may be large data."
        " We will retry downloading every few minutes until it succeeds."
    )
    if for_upload:
        message = _(
            "Some categories are queued for download at GSTN as there may be large data."
            " We will retry downloading every few minutes until it succeeds.<br><br>"
            " Please try uploading the data again after a few minutes."
        )

    frappe.publish_realtime(
        "ims_download_queued",
        message={"message": message},
        user=frappe.session.user,
    )


def end_transaction_progress(return_period):
    """
    For last period, set progress to 100% if no data is found
    This will update the progress bar to 100% in the frontend
    """

    frappe.publish_realtime(
        "update_2a_2b_transactions_progress",
        {
            "current_progress": 100,
            "return_period": return_period,
            "is_last_period": True,
        },
        user=frappe.session.user,
    )


@frappe.whitelist()
@validate_gstin_permission(doctype="GST Inward Supply")
@otp_handler
def regenerate_gstr_2b(gstin: str, return_period: str, doctype: str):
    frappe.has_permission(doctype, throw=True)

    try:
        api = GSTR2bAPI(gstin)
        return api.regenerate(return_period)

    except frappe.ValidationError as e:
        frappe.clear_last_message()
        frappe.throw(str(e), title=_("GSTR 2B Regeneration Failed for {0}").format(return_period))


@frappe.whitelist()
@validate_gstin_permission(doctype="GST Inward Supply")
def check_regenerate_status(gstin: str, reference_id: str, doctype: str):
    frappe.has_permission(doctype, throw=True)

    if not reference_id:
        return

    try:
        api = GSTR2bAPI(gstin)
        return api.generation_status(reference_id)

    except frappe.ValidationError as e:
        frappe.clear_last_message()
        frappe.throw(str(e), title=_("GSTR 2B Regeneration Failed"))
