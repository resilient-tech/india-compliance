import copy
import datetime
import functools
import inspect
import io
import tarfile
import time
from collections.abc import Callable
from contextlib import contextmanager, suppress
from typing import Literal

import frappe
import redis
from dateutil import parser
from erpnext import require_party_permission, require_permission
from erpnext.accounts.party import get_default_contact, is_company_address
from erpnext.accounts.utils import get_fiscal_year
from erpnext.stock.get_item_details import purchase_doctypes
from frappe import _
from frappe.contacts.doctype.contact.contact import get_contact_details
from frappe.database.utils import commit_after_response
from frappe.desk.form.load import get_docinfo, run_onload
from frappe.query_builder.functions import Length
from frappe.utils import (
    add_to_date,
    cint,
    cstr,
    get_datetime,
    get_first_day,
    get_last_day,
    get_link_to_form,
    get_quarter_start,
    get_system_timezone,
    getdate,
    month_diff,
)
from frappe.utils.background_jobs import get_queues_timeout
from frappe.utils.data import get_timespan_date_range as _get_timespan_date_range
from frappe.utils.file_manager import get_file_path
from pytz import timezone
from titlecase import titlecase as _titlecase

from india_compliance.exceptions import GatewayTimeoutError, GSPServerError
from india_compliance.gst_india.constants import (
    ABBREVIATIONS,
    CUSTOM_ADDRESS_FIELDS_DOCTYPES,
    E_INVOICE_MASTER_CODES_URL,
    GST_ACCOUNT_FIELDS,
    GST_INVOICE_NUMBER_FORMAT,
    GST_PARTY_TYPES,
    GSTIN_FORMATS,
    IMPORT_GST_CATEGORIES,
    ISD_GST_CATEGORY,
    OIDAR,
    PAN_NUMBER,
    PINCODE_FORMAT,
    SALES_DOCTYPES,
    SERVICE_HSN_PREFIX,
    SHIP_TO_GSTIN_APPLICABLE_DATE,
    STATE_NUMBERS,
    STATE_PINCODE_MAPPING,
    TAX_TYPES,
    TCS,
    TIMEZONE,
    UOM_MAP,
    VALID_HSN_LENGTHS,
)


def get_state(state_number):
    """Get state from State Number"""

    state_number = str(state_number).zfill(2)

    for state, code in STATE_NUMBERS.items():
        if code == state_number:
            return state


def load_doc(doctype, name, perm="read"):
    """Get doc, check perms and run onload method"""
    doc = frappe.get_doc(doctype, name)
    doc.check_permission(perm)
    run_onload(doc)

    return doc


def has_changed(doc, fieldname):
    if not doc.meta.has_field(fieldname) or not doc.has_value_changed(fieldname):
        return False

    previous_doc = doc.get_doc_before_save()
    if not previous_doc:
        return True

    # TODO: temporary, until frappe's has_value_changed treats NULL and "" as the same blank
    return any(value not in (None, "") for value in (previous_doc.get(fieldname), doc.get(fieldname)))


def get_changed_fields(doc, fieldnames):
    return [fieldname for fieldname in fieldnames if has_changed(doc, fieldname)]


def update_onload(doc, key, value):
    """Set or update onload key in doc"""

    if not (onload := doc.get("__onload")):
        onload = frappe._dict()
        doc.set("__onload", onload)

    if not onload.get(key):
        onload[key] = value
    else:
        onload[key].update(value)


def is_response_pending():
    """can we still reply to the user? no once the response is out."""
    return bool(frappe.request) and not frappe.flags.in_after_response


def portal_is_busy():
    """Someone is waiting and the portal can't answer fast: better queued than holding a worker.

    False once the response is out or in a worker, so a queued action never queues itself again.
    """
    return is_response_pending() and (is_portal_slow() or has_slow_inflight_call())


def enqueue_portal_action(action: Callable, reference_doc, failure_message: str, **kwargs):
    """Hand a portal action to a worker. A failure is logged against the doc and reported."""
    if getattr(frappe.local, "is_ajax", False):
        # say so, or the user thinks it failed and hits Generate again
        frappe.msgprint(
            _("Government services are busy. This will be completed in the background shortly."),
            alert=True,
        )

    frappe.enqueue(
        run_or_report_failure,
        enqueue_after_commit=True,
        queue=gst_queue(),
        action=action,
        reference_doctype=reference_doc.doctype,
        reference_name=reference_doc.name,
        failure_message=failure_message,
        **kwargs,
    )


def run_after_response_or_enqueue(action: Callable, reference_doc, failure_message: str, **kwargs):
    """Run a portal action once the doc is saved, without making the user wait.

    Desk and portal healthy: right after the response. Otherwise: the queue.
    Always after commit, so a rolled back submit never reaches the portal.
    """
    if not getattr(frappe.local, "is_ajax", False) or portal_is_busy():
        enqueue_portal_action(action, reference_doc, failure_message, **kwargs)
        return

    def run():
        frappe.flags.in_after_response = True

        try:
            run_or_report_failure(
                action, reference_doc.doctype, reference_doc.name, failure_message, **kwargs
            )
        finally:
            frappe.flags.in_after_response = False

    frappe.db.after_commit.add(lambda: commit_after_response(run))


def run_or_report_failure(action: Callable, reference_doctype, reference_name, failure_message, **kwargs):
    """Run a portal action; a failure is logged against the doc and reported to the user."""
    try:
        action(**kwargs)

    except Exception:
        frappe.log_error(
            title=failure_message,
            message=frappe.get_traceback(),
            reference_doctype=reference_doctype,
            reference_name=reference_name,
        )
        notify_user(
            failure_message,
            indicator="red",
            alert=True,
            doc=frappe.get_doc(reference_doctype, reference_name),
        )

    finally:
        commit()  # realtime updates go out on commit; so do actions queued meanwhile


def commit():
    """the test runner owns the transaction"""
    if not frappe.flags.in_test:
        frappe.db.commit()  # nosemgrep


def send_updated_doc(doc):
    """Apply fieldlevel perms and send doc if called while handling a request"""

    if not is_response_pending() or doc in frappe.response.docs:
        return

    doc.apply_fieldlevel_read_permissions()
    frappe.response.docs.append(doc)
    get_docinfo(doc)


def publish_doc_update(doc):
    """Send the updated doc to the user's open form."""
    if not frappe.flags.in_bulk_generation:
        if not doc.get("__onload"):
            run_onload(doc)  # the form needs onload info too

        doc.apply_fieldlevel_read_permissions()
        get_docinfo(doc)
        frappe.publish_realtime(
            "ic_doc_sync",
            {"docs": doc.as_dict(), "docinfo": frappe.response["docinfo"]},
            user=frappe.session.user,
            after_commit=True,
        )

    doc.notify_update()


def notify_user(message, title=None, indicator=None, alert=False, doc=None):
    pending = is_response_pending()

    if not frappe.flags.in_bulk_generation:  # no alert per doc in bulk
        frappe.msgprint(message, title=title, indicator=indicator, alert=alert, realtime=not pending)

    if not doc:
        return

    return send_updated_doc(doc) if pending else publish_doc_update(doc)


@frappe.whitelist()
def get_gstin_list(party: str, party_type: str = "Company", exclude_isd: bool = False):
    """
    Returns a list the party's GSTINs.
    """
    frappe.has_permission(party_type, doc=party, throw=True)

    filters = {
        "link_doctype": party_type,
        "link_name": party,
        "gstin": ("is", "set"),
    }

    if exclude_isd:
        filters.update({"gst_category": ["!=", ISD_GST_CATEGORY]})

    gstin_list = frappe.get_all(
        "Address",
        filters=filters,
        pluck="gstin",
        distinct=True,
    )

    default_gstin, default_gst_category = frappe.db.get_value(party_type, party, ("gstin", "gst_category"))
    if not default_gstin or default_gstin in gstin_list:
        return gstin_list

    # don't add default gstin to the list if it is ISD and exclude_isd is True
    if exclude_isd and default_gst_category == ISD_GST_CATEGORY:
        return gstin_list

    gstin_list.insert(0, default_gstin)

    return gstin_list


@frappe.whitelist()
@frappe.request_cache
def get_party_for_gstin(gstin: str, party_type: str = "Supplier"):
    frappe.has_permission(party_type, "read", throw=True)

    return _get_party_for_gstin(gstin, party_type)


def _get_party_for_gstin(gstin, party_type="Supplier"):
    """For server code, where the caller checks permissions"""
    if not gstin:
        return

    if party := frappe.db.get_value(party_type, filters={"gstin": gstin}, fieldname="name"):
        return party

    address = frappe.qb.DocType("Address")
    links = frappe.qb.DocType("Dynamic Link")
    party = (
        frappe.qb.from_(address)
        .join(links)
        .on(links.parent == address.name)
        .select(links.link_name)
        .where(links.link_doctype == party_type)
        .where(address.gstin == gstin)
        .limit(1)
        .run()
    )
    if party:
        return party[0][0]


def validate_company_access(company, doctype="GST Inward Supply", perm="read", throw=True):
    """Throw (or return False with throw=False) unless the user has perm on doctype data for company."""
    if not company:
        return True

    reference = frappe.get_doc({"doctype": doctype, "__islocal": 1, "company": company})
    has_access = frappe.has_permission(doctype, perm, doc=reference)
    if not has_access and throw:
        frappe.throw(
            _("You are not permitted to access data for Company {0}.").format(company),
            frappe.PermissionError,
        )

    return has_access


def validate_party_permission(party_details, company):
    """Throw unless the user may use the party and its addresses, as in ERPNext's get_party_details."""
    for party_type in ("Customer", "Supplier"):
        require_party_permission(party_type, party_details.get(party_type.lower()))

    for fieldname in (
        "customer_address",
        "shipping_address_name",
        "supplier_address",
        "bill_from_address",
        "bill_to_address",
    ):
        # cstr: a filter sent in place of a name must not match any record
        address = cstr(party_details.get(fieldname))
        if address and not is_company_address(address, cstr(company)):
            require_permission("Address", address)


def validate_company_gstin_access(company_gstin, doctype="GST Inward Supply"):
    """Throw unless the user may read doctype data for company_gstin's Company."""
    if not company_gstin or company_gstin == "All":
        return

    # before the lookup, which tells whether the GSTIN exists
    frappe.has_permission(doctype, throw=True)

    # only finds the Company, access to its data is checked below
    company = _get_party_for_gstin(company_gstin, "Company")
    if not company:
        frappe.throw(
            _("GSTIN {0} is not linked to any Company.").format(company_gstin),
            frappe.ValidationError,
        )

    validate_company_access(company, doctype)


def validate_tool_access(doctype, tool, perm="write", *, reference_doctype="GST Inward Supply"):
    """Throw unless the user may use the tool, and read reference_doctype for its Company and GSTIN."""
    frappe.has_permission(doctype, perm, throw=True)

    # blank Company with "All" GSTINs covers every Company
    if not tool.company and (
        not tool.company_gstin
        or (
            tool.company_gstin == "All"
            and not all(
                validate_company_access(company, reference_doctype, throw=False)
                for company in frappe.get_all("Company", pluck="name")
            )
        )
    ):
        frappe.throw(_("Please select a Company, or one Company GSTIN"))

    validate_company_access(tool.company, reference_doctype)
    validate_company_gstin_access(tool.company_gstin, reference_doctype)

    # documents named in the request are found by Company, not by GSTIN
    if not tool.company:
        tool.company = _get_party_for_gstin(tool.company_gstin, "Company")


def validate_gstin_permission(fn=None, *, doctype=None):
    """Whitelist decorator gating a method on its company_gstin / gstin argument.
    Place below @frappe.whitelist() and above @otp_handler.
    """
    if fn is None:
        return functools.partial(validate_gstin_permission, doctype=doctype)

    signature = inspect.signature(fn)
    if "company_gstin" in signature.parameters:
        field = "company_gstin"
    elif "gstin" in signature.parameters:
        field = "gstin"
    else:
        raise ValueError(
            f"validate_gstin_permission requires '{fn.__name__}' to declare a "
            "'company_gstin' or 'gstin' parameter."
        )

    resolved_doctype = doctype or "GST Inward Supply"

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        bound = signature.bind_partial(*args, **kwargs)
        company_gstin = bound.arguments.get(field)

        if company_gstin == "All":
            company = bound.arguments.get("company") or getattr(bound.arguments.get("self"), "company", None)
            if not company:
                frappe.throw(
                    _("Company is required to validate access for all GSTINs."),
                    frappe.PermissionError,
                )
            validate_company_access(company, resolved_doctype)
        else:
            validate_company_gstin_access(company_gstin, resolved_doctype)

        return fn(*args, **kwargs)

    return wrapper


@frappe.whitelist()
def get_party_contact_details(party: str, party_type: str = "Supplier"):
    frappe.has_permission(party_type, "read", doc=party, throw=True)

    if party and (contact := get_default_contact(party_type, party)):
        return get_contact_details(contact)


def validate_gstin(
    gstin,
    label="GSTIN",
    *,
    is_tcs_gstin=False,
    is_transporter_id=False,
):
    """
    Validate GSTIN with following checks:
    - Length should be 15
    - Validate GSTIN Check Digit (except for Unique Common Enrolment Number for Transporters)
    - Validate GSTIN of e-Commerce Operator (TCS) (Based on is_tcs_gstin)
    """

    if not gstin:
        return

    gstin = gstin.upper().strip()

    if len(gstin) != 15:
        frappe.throw(
            _("{0} {1} must have 15 characters").format(label, frappe.bold(gstin)),
            title=_("Invalid {0}").format(label),
        )

    # eg: 29AAFCA7488L1Z0 invalid check digit for valid transporter id
    if not is_transporter_id:
        validate_gstin_check_digit(gstin, label)

    if is_tcs_gstin and not TCS.match(gstin):
        frappe.throw(
            _("Invalid format for e-Commerce Operator (TCS) GSTIN"),
            title=_("Invalid GSTIN"),
        )

    return gstin


def validate_gst_category(gst_category, gstin):
    """
    Validate GST Category with following checks:
    - GST Category for parties without GSTIN should be Unregistered or Overseas.
    - GSTIN should match with the regex pattern as per GST Category of the party.
    """

    if not gstin:
        if gst_category not in (categories_without_gstin := {"Unregistered", "Overseas"}):
            frappe.throw(
                _("GST Category should be one of {0}").format(
                    " or ".join(frappe.bold(category) for category in categories_without_gstin)
                ),
                title=_("Invalid GST Category"),
            )

        return

    if gst_category == "Unregistered":
        frappe.throw(
            _(
                "GST Category cannot be Unregistered for party with GSTIN",
            )
        )

    valid_gstin_format = GSTIN_FORMATS.get(gst_category)
    if not valid_gstin_format.match(gstin):
        frappe.throw(
            _(
                "The GSTIN you've entered doesn't match the format for GST Category"
                " {0}. Please ensure you've entered the correct GSTIN and GST Category."
            ).format(frappe.bold(gst_category)),
            title=_("Invalid GSTIN or GST Category"),
        )


def is_valid_pan(pan):
    return PAN_NUMBER.match(pan)


def is_oidar_gstin(gstin):
    return OIDAR.match(gstin)


def get_pan_from_gstin(gstin):
    return pan if is_valid_pan(pan := gstin[2:12]) else ""


def validate_pincode(address):
    """
    Validate Pincode with following checks:
    - Pincode should be a 6-digit number and cannot start with 0.
    - First 3 digits of Pincode should match with State Mapping as per e-Invoice Master Codes.

    @param address: Address document to validate
    """
    if address.country != "India" or not address.pincode:
        return

    if not PINCODE_FORMAT.match(address.pincode):
        frappe.throw(
            _("Postal Code for Address {0} must be a 6-digit number and cannot start with 0").format(
                get_link_to_form("Address", address.name)
            ),
            title=_("Invalid Postal Code"),
        )

    if address.state not in STATE_PINCODE_MAPPING:
        return

    first_three_digits = cint(address.pincode[:3])
    pincode_range = STATE_PINCODE_MAPPING[address.state]

    if isinstance(pincode_range[0], int):
        pincode_range = (pincode_range,)

    for lower_limit, upper_limit in pincode_range:
        if lower_limit <= int(first_three_digits) <= upper_limit:
            return

    frappe.throw(
        _(
            "Postal Code {postal_code} for address {name} is not associated with"
            " {state}. Ensure the initial three digits of your postal code align"
            " correctly with the state as per the <a href='{url}'>e-Invoice Master"
            " Codes</a>."
        ).format(
            postal_code=frappe.bold(address.pincode),
            name=(get_link_to_form("Address", address.name) if not address.get("__unsaved") else ""),
            state=frappe.bold(address.state),
            url=E_INVOICE_MASTER_CODES_URL,
        ),
        title=_("Invalid Postal Code"),
    )


def guess_gst_category(gstin: str | None, country: str | None, gst_category: str | None = None) -> str:
    if not gstin:
        if country and country != "India":
            return "Overseas"

        if not country and gst_category == "Overseas":
            return "Overseas"

        return "Unregistered"

    if GSTIN_FORMATS["Tax Deductor"].match(gstin):
        return "Tax Deductor"

    if GSTIN_FORMATS["Tax Collector"].match(gstin):
        return "Tax Collector"

    if GSTIN_FORMATS["Registered Regular"].match(gstin):
        if gst_category in (
            "Registered Regular",
            "Registered Composition",
            "SEZ",
            "Deemed Export",
            "Input Service Distributor",
        ):
            return gst_category

        return "Registered Regular"

    if GSTIN_FORMATS["UIN Holders"].match(gstin):
        return "UIN Holders"

    if is_oidar_gstin(gstin):
        return "Overseas"

    if GSTIN_FORMATS["Overseas"].match(gstin):
        return "Overseas"

    # eg: e-Commerce Operator (TCS)
    return "Registered Regular"


def get_data_file_path(file_name):
    return frappe.get_app_path("india_compliance", "gst_india", "data", file_name)


def validate_gstin_check_digit(gstin, label="GSTIN"):
    """
    Function to validate the check digit of the GSTIN.
    """
    factor = 1
    total = 0
    code_point_chars = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    mod = len(code_point_chars)
    input_chars = gstin[:-1]
    for char in input_chars:
        digit = factor * code_point_chars.find(char)
        digit = (digit // mod) + (digit % mod)
        total += digit
        factor = 2 if factor == 1 else 1
    if gstin[-1] != code_point_chars[((mod - (total % mod)) % mod)]:
        frappe.throw(
            _(
                """Invalid {0}! The check digit validation has failed. Please ensure you've typed the {0} correctly."""
            ).format(label)
        )


def is_overseas_doc(doc):
    return is_overseas_transaction(doc.doctype, doc.gst_category, doc.place_of_supply)


def is_overseas_transaction(doctype, gst_category, place_of_supply):
    if gst_category == "SEZ":
        return True

    if doctype in SALES_DOCTYPES or doctype == "Payment Entry":
        return is_foreign_transaction(gst_category, place_of_supply)

    return gst_category == "Overseas"


def is_ship_to_gstin_applicable(settings=None):
    """Ship To GSTIN is mandatory, and must differ from Bill To GSTIN, in both the
    e-Invoice and e-Waybill APIs. Live in sandbox, and in production from the rollout date.
    """
    if not settings:
        settings = frappe.get_cached_doc("GST Settings")

    return settings.sandbox_mode or getdate(as_ist()) >= SHIP_TO_GSTIN_APPLICABLE_DATE


def is_foreign_doc(doc):
    return is_foreign_transaction(doc.gst_category, doc.place_of_supply)


def is_foreign_transaction(gst_category, place_of_supply):
    return gst_category == "Overseas" and place_of_supply == "96-Other Countries"


def is_import_of_goods(doc):
    return doc.get("gst_category") in IMPORT_GST_CATEGORIES and are_goods_supplied(doc)


def is_import_of_services(doc):
    """
    Note: https://hnallp.com/assets/articles/6c0b7-gst-applicability-on-sez-transactions_final.pdf
    Only services with GST Category as Overseas are considered as import of services.
    Section 7(5) of IGST supply of goods or service to or by SEZ will be considered as inter-
    State supply.Therefore, the sez service purchase transaction shall be treated as a domestic supply of services and GST
    would be collected and discharged by the SEZ Unit / SEZ Developer i.e., under Forward
    Charge Mechanism.
    """
    return doc.get("gst_category") == "Overseas" and not are_goods_supplied(doc)


def is_import_transaction(doc):
    return doc.doctype in purchase_doctypes and (is_import_of_goods(doc) or is_import_of_services(doc))


def get_hsn_settings():
    validate_hsn_code, min_hsn_digits = frappe.get_cached_value(
        "GST Settings",
        "GST Settings",
        ("validate_hsn_code", "min_hsn_digits"),
    )

    min_hsn_digits = cint(min_hsn_digits)

    valid_hsn_length = tuple(length for length in VALID_HSN_LENGTHS if length >= min_hsn_digits)

    return validate_hsn_code, valid_hsn_length


@frappe.whitelist()
def get_hsn_code_list(txt: str | None = None, limit: int = 20):
    # GST HSN Code is public data, hence no permission check.

    hsn_code = frappe.qb.DocType("GST HSN Code")
    query = (
        frappe.qb.from_(hsn_code)
        .select(hsn_code.name.as_("value"), hsn_code.name.as_("label"), hsn_code.description)
        .orderby(hsn_code.name)
        .limit(cint(limit))
    )

    validate_hsn_code, valid_hsn_length = get_hsn_settings()
    if validate_hsn_code and valid_hsn_length:
        query = query.where(Length(hsn_code.name).isin(valid_hsn_length))

    if txt:
        query = query.where(hsn_code.name.like(f"{txt}%") | hsn_code.description.like(f"%{txt}%"))

    return query.run(as_dict=True)


def get_place_of_supply(party_details, doctype):
    """
    :param party_details: A frappe._dict or document containing fields related to party
    """

    # fallback to company GSTIN for sales or supplier GSTIN for purchases
    # (in retail scenarios, customer / company GSTIN may not be set)
    if doctype in SALES_DOCTYPES or doctype == "Payment Entry":
        # for exports, Place of Supply is set using GST category in absence of GSTIN
        if party_details.gst_category == "Overseas":
            return get_overseas_place_of_supply(party_details)

        # customer address based on POS Basis
        customer_address = party_details.customer_address
        pos_basis = frappe.get_cached_value(
            "Accounts Settings",
            "Accounts Settings",
            "determine_address_tax_category_from",
        )

        shipping_gstin = None
        if (
            doctype != "Payment Entry"
            and pos_basis == "Shipping Address"
            and party_details.shipping_address_name
        ):
            customer_address = party_details.shipping_address_name
            shipping_gstin = frappe.db.get_value("Address", customer_address, "gstin")

        customer_gstin = shipping_gstin or party_details.billing_address_gstin
        # for unregistered
        if not customer_gstin and customer_address:
            gst_state_number, gst_state = frappe.db.get_value(
                "Address",
                customer_address,
                ("gst_state_number", "gst_state"),
            )
            if gst_state_number and gst_state:
                return f"{gst_state_number}-{gst_state}"

        # for registered
        pos_gstin = customer_gstin or party_details.company_gstin

    elif doctype in CUSTOM_ADDRESS_FIELDS_DOCTYPES:
        # Place of supply for goods is where the movement terminates (s.10(1)(a)), so
        # read it off the Bill To address whenever that party has no GSTIN to derive it
        # from - an unregistered consignee, or one billed as URP.
        if not party_details.bill_to_gstin and (bill_to_address := party_details.get("bill_to_address")):
            gst_state_number, gst_state = frappe.db.get_value(
                "Address",
                bill_to_address,
                ("gst_state_number", "gst_state"),
            )
            if gst_state_number and gst_state:
                return f"{gst_state_number}-{gst_state}"

        pos_gstin = party_details.bill_to_gstin or party_details.bill_from_gstin
    else:
        # for purchase, subcontracting order and receipt
        pos_gstin = party_details.company_gstin or party_details.supplier_gstin

    if not pos_gstin:
        return

    state_code = pos_gstin[:2]

    if state := get_state(state_code):
        return f"{state_code}-{state}"


def get_overseas_place_of_supply(party_details):
    """
    As per definition the of Export, material should be shipped to a place outside India.
    Where the material is shipped in India, Place of Supply should be the location where
    the material is shipped to.
    """
    place_of_supply = "96-Other Countries"

    # Payment Entry has no shipping address field
    if not party_details.get("shipping_address_name"):
        return place_of_supply

    shipping_address_details = frappe.get_value(
        "Address",
        party_details.shipping_address_name,
        ("country", "gst_state_number", "gst_state"),
        as_dict=True,
    )

    if shipping_address_details.country == "India" and shipping_address_details.gst_state_number:
        place_of_supply = f"{shipping_address_details.gst_state_number}-{shipping_address_details.gst_state}"

    return place_of_supply


def get_escaped_gst_accounts(company, account_type, throw=True):
    gst_accounts = get_gst_accounts_by_type(company, account_type, throw=throw)

    for tax_type in gst_accounts:
        gst_accounts[tax_type] = get_escaped_name(gst_accounts[tax_type])

    return gst_accounts


def get_escaped_name(name):
    """
    This function will replace % in account name with %% to escape it for PyPika
    """
    if not name:
        return

    if "%" not in name:
        return name

    return name.replace("%", "%%")


def get_gst_accounts_by_type(company, account_type, throw=True):
    """
    :param company: Company to get GST Accounts for
    :param account_type: Account Type to get GST Accounts for

    Returns a dict of accounts:
    {
        "cgst_account": "ABC",
        ...
    }
    """
    if not company:
        frappe.throw(_("Please set Company first"))

    settings = frappe.get_cached_doc("GST Settings", "GST Settings")
    for row in settings.gst_accounts:
        if row.account_type == account_type and row.company == company:
            return frappe._dict((key, row.get(key)) for key in GST_ACCOUNT_FIELDS)

    if account_type == "Sales Reverse Charge" and not settings.enable_reverse_charge_in_sales:
        return frappe._dict()

    if not throw:
        return frappe._dict()

    frappe.throw(
        _("Could not retrieve GST Accounts of type {0} from GST Settings for Company {1}").format(
            frappe.bold(account_type), frappe.bold(company)
        ),
    )


def get_gst_accounts_by_tax_type(company, tax_type, throw=True):
    """
    :param company: Company to get GST Accounts for
    :param tax_type: Tax Type to get GST Accounts for eg: "cgst"

    Returns a list of accounts:
    """
    if not company:
        frappe.throw(_("Please set Company first"))

    tax_type = tax_type.lower()
    field = f"{tax_type}_account"

    if field not in GST_ACCOUNT_FIELDS:
        frappe.throw(_("Invalid Tax Type"))

    settings = frappe.get_cached_doc("GST Settings", "GST Settings")
    accounts_list = []

    has_account_settings = False
    for row in settings.gst_accounts:
        if row.company != company:
            continue

        has_account_settings = True
        if gst_account := row.get(field):
            accounts_list.append(gst_account)

    if accounts_list:
        return accounts_list

    if has_account_settings or not throw:
        return accounts_list

    frappe.throw(
        _("Could not retrieve GST Accounts of type {0} from GST Settings for Company {1}").format(
            frappe.bold(tax_type), frappe.bold(company)
        ),
    )


@frappe.request_cache
def get_gst_account_by_item_tax_template(item_tax_template):
    return frappe.get_all(
        "Item Tax Template Detail",
        filters={"parent": item_tax_template},
        pluck="tax_type",
    )


def get_gst_account_gst_tax_type_map():
    """
    - Returns gst_account by tax_type for all the companies
    - Eg.:  {"Input Tax SGST - _TIRC": "sgst", "Input Tax CGST - _TIRC": "cgst"}

    """

    gst_account_map = frappe._dict()
    settings = frappe.get_cached_doc("GST Settings", "GST Settings")

    for row in settings.gst_accounts:
        for account in GST_ACCOUNT_FIELDS:
            account_value = row.get(account)

            if not account_value:
                continue

            account_key = account[:-8]
            if row.account_type and row.account_type.endswith("Reverse Charge"):
                account_key = account_key + "_rcm"

            if row.account_type and row.account_type.endswith("Refund"):
                account_key = account_key + "_refund"

            gst_account_map[account_value] = account_key

    return gst_account_map


@frappe.whitelist()
def get_all_gst_accounts(company: str):
    """
    Permission not checked here:
    List of GST account names isn't considered sensitive data
    """
    if not company:
        frappe.throw(_("Please set Company first"))

    settings = frappe.get_cached_doc("GST Settings")

    accounts_list = []
    for row in settings.gst_accounts:
        if row.company != company:
            continue

        for account in GST_ACCOUNT_FIELDS:
            if gst_account := row.get(account):
                accounts_list.append(gst_account)

    return accounts_list


def parse_datetime(value, day_first=False, throw=True):
    """Convert IST string to offset-naive system time"""

    if not value:
        return

    try:
        parsed = parser.parse(value, dayfirst=day_first)
    except Exception as e:
        if not throw:
            return

        raise e

    system_tz = get_system_timezone()

    if system_tz == TIMEZONE:
        return parsed.replace(tzinfo=None)

    # localize to india, convert to system, remove tzinfo
    return timezone(TIMEZONE).localize(parsed).astimezone(timezone(system_tz)).replace(tzinfo=None)


def as_ist(value=None):
    """Convert system time to offset-naive IST time"""

    parsed = get_datetime(value)
    system_tz = get_system_timezone()

    if system_tz == TIMEZONE:
        return parsed

    # localize to system, convert to IST, remove tzinfo
    return timezone(system_tz).localize(parsed).astimezone(timezone(TIMEZONE)).replace(tzinfo=None)


def get_json_from_file(path):
    return frappe._dict(frappe.get_file_json(get_file_path(path)))


def join_list_with_custom_separators(input, separator=", ", last_separator=" or "):
    if not isinstance(input, (list, tuple)):
        return

    if not input:
        return

    if len(input) == 1:
        return cstr(input[0])

    return separator.join(cstr(item) for item in input[:-1]) + last_separator + cstr(input[-1])


def titlecase(value):
    return _titlecase(value, callback=get_titlecase_version)


def get_titlecase_version(word, all_caps=False, **kwargs):
    """Returns abbreviation if found, else None"""

    if not all_caps:
        word = word.upper()

    elif word.endswith("IDC"):
        # GIDC, MIDC, etc.
        # case maintained if word is already in all caps
        return word

    if word in ABBREVIATIONS:
        return word


def is_production_api_enabled(settings=None):
    if not settings:
        settings = frappe.get_cached_doc("GST Settings")

    return is_api_enabled(settings) and not settings.sandbox_mode


def is_api_enabled(settings=None):
    if not settings:
        settings = frappe.get_cached_value(
            "GST Settings",
            "GST Settings",
            ("enable_api", "api_secret"),
            as_dict=True,
        )

    return settings.enable_api and can_enable_api(settings)


def is_autofill_party_info_enabled():
    settings = frappe.get_cached_doc("GST Settings")
    return is_production_api_enabled(settings) and settings.autofill_party_info


def can_enable_api(settings):
    return settings.api_secret or frappe.conf.ic_api_secret


def get_full_gst_uom(uom, settings=None):
    uom = get_gst_uom(uom, settings=settings)
    return f"{uom}-{UOM_MAP.get(uom)}"


def get_gst_uom(uom, settings=None):
    """Returns the GST UOM from ERPNext UOM"""
    settings = settings or frappe.get_cached_doc("GST Settings")

    for row in settings.get("gst_uom_map"):
        if row.uom == uom:
            return row.gst_uom.split("(")[0].strip()

    uom = uom.upper()
    if uom in UOM_MAP:
        return uom

    return next((k for k, v in UOM_MAP.items() if v == uom), "OTH")


def uom_from_gov(uom):
    """ "BOX" -> "BOX-BOX". Unknown units report as other."""
    return _uom(uom)


def uom_to_gov(uom, hsn_code=None):
    """ "BOX-BOX" -> "BOX". Services have no unit."""
    if "-" in uom.upper() and hsn_code and hsn_code.startswith(SERVICE_HSN_PREFIX):
        return "NA"

    return _uom(uom)


def _uom(uom):
    uom = uom.upper()

    if "-" in uom:
        return uom.split("-")[0]

    if uom in UOM_MAP:
        return f"{uom}-{UOM_MAP[uom]}"

    return f"OTH-{UOM_MAP.get('OTH')}"


def get_place_of_supply_options(*, as_list=False):
    options = []

    for state_name, state_number in STATE_NUMBERS.items():
        options.append(f"{state_number}-{state_name}")

    if as_list:
        return options

    return "\n".join(sorted(options))


def are_goods_supplied(doc):
    return any(
        item
        for item in doc.items
        if item.gst_hsn_code and not item.gst_hsn_code.startswith(SERVICE_HSN_PREFIX) and item.qty != 0
    )


def get_validated_country_code(country):
    if country == "India":
        return

    code = frappe.db.get_value("Country", country, "code")

    if not code:
        frappe.throw(
            _(
                "Country Code not found for {0}. Please set it as per the <a"
                " href='{1}'>e-Invoice Master Codes</a>"
            ).format(
                frappe.bold(get_link_to_form("Country", country)),
                E_INVOICE_MASTER_CODES_URL,
            )
        )

    code = code.upper()

    if len(code) != 2:
        frappe.throw(
            _(
                "Country Code for {0} ({1}) must be a 2-letter code. Please set it as per"
                " the <a href='{2}'>e-Invoice Master Codes</a>"
            ).format(
                frappe.bold(get_link_to_form("Country", country, country)),
                frappe.bold(code),
                E_INVOICE_MASTER_CODES_URL,
            )
        )

    return code


def get_timespan_date_range(timespan: str, company: str | None = None) -> tuple | None:
    date_range = _get_timespan_date_range(timespan)

    if date_range:
        return date_range

    company = company or frappe.defaults.get_user_default("Company")

    if timespan == "this fiscal year":
        date = getdate()
        fiscal_year = get_fiscal_year(date, company=company)
        return (fiscal_year[1], fiscal_year[2])

    if timespan == "last fiscal year":
        date = add_to_date(getdate(), years=-1)
        fiscal_year = get_fiscal_year(date, company=company)
        return (fiscal_year[1], fiscal_year[2])

    if timespan == "this fiscal year to last month":
        date = getdate()
        fiscal_year = get_fiscal_year(date, company=company)
        last_month = add_to_date(date, months=-1)

        if fiscal_year[1] > last_month:
            return (fiscal_year[1], fiscal_year[1])

        return (fiscal_year[1], get_last_day(last_month))

    if timespan == "this quarter to last month":
        date = getdate()
        quarter_start = get_quarter_start(date)
        last_month = get_last_day(add_to_date(date, months=-1))

        if quarter_start > last_month:
            return (quarter_start, quarter_start)

        return (quarter_start, get_last_day(last_month))

    return


def merge_dicts(d1: dict, d2: dict) -> dict:
    """
    Fold d2 into d1: dicts recurse, lists join, numbers add, a null never erases, anything else d2 wins.

    Sample Input:
    -------------
    d1 = {
        'key1': 'value1',
        'key2': {'nested': 'value'},
        'key3': ['value1'],
        'key4': 'value4',
        'igst': 5
    }
    d2 = {
        'key1': 'value2',
        'key2': {'key': 'value3'},
        'key3': ['value2'],
        'key5': 'value5',
        'igst': 3
    }

    Sample Output:
    --------------
    {
        'key1': 'value2',
        'key2': {'nested': 'value', 'key': 'value3'},
        'key3': ['value1', 'value2'],
        'key4': 'value4',
        'key5': 'value5',
        'igst': 8
    }
    """
    for key in set(d1.keys()) | set(d2.keys()):
        if key in d2 and key in d1:
            if isinstance(d1[key], dict) and isinstance(d2[key], dict):
                merge_dicts(d1[key], d2[key])

            elif isinstance(d1[key], list) and isinstance(d2[key], list):
                d1[key] = d1[key] + d2[key]

            elif isinstance(d1[key], int | float) and isinstance(d2[key], int | float):
                d1[key] = d1[key] + d2[key]

            elif d2[key] is None:
                continue

            else:
                d1[key] = copy.deepcopy(d2[key])

        elif key in d2:
            d1[key] = copy.deepcopy(d2[key])

    return d1


def tar_gz_bytes_to_data(tar_gz_bytes: bytes) -> str | None:
    """
    Return first file in tar.gz ending with .json
    """
    with tarfile.open(fileobj=io.BytesIO(tar_gz_bytes), mode="r:gz") as tar_gz_file:
        for filename in tar_gz_file.getnames():
            if not filename.endswith(".json"):
                continue

            file_in_tar = tar_gz_file.extractfile(filename)

            if not file_in_tar:
                continue

            data = file_in_tar.read().decode("utf-8")
            break

    return data


@frappe.whitelist(methods=["POST"])
def disable_item_tax_template_notification():
    frappe.defaults.clear_user_default("needs_item_tax_template_notification")


@frappe.whitelist(methods=["POST"])
def disable_new_gst_category_notification():
    frappe.defaults.clear_user_default("needs_new_gst_category_notification")


def is_valid_invoice_number(doc, fieldname="name"):
    invoice_number = doc.get(fieldname) or ""
    return len(invoice_number) <= 16 and bool(GST_INVOICE_NUMBER_FORMAT.match(invoice_number))


def validate_invoice_number(doc, throw=True, fieldname="name"):
    """Validate GST invoice number requirements: stop with throw, else only warn."""

    if is_valid_invoice_number(doc, fieldname):
        return

    title = _("Invalid GST Transaction Name")
    label = _("Transaction Name") if fieldname == "name" else _(doc.meta.get_label(fieldname))
    invoice_number = doc.get(fieldname) or ""
    messages = []

    if len(invoice_number) > 16:
        messages.append(_("{0} must be 16 characters or fewer to meet GST requirements").format(label))

    if not GST_INVOICE_NUMBER_FORMAT.match(invoice_number):
        messages.append(
            _(
                "{0} should start with an alphanumeric character and can"
                " only contain alphanumeric characters, dash (-) and slash (/) to meet GST requirements"
            ).format(label)
        )

    message = "<br>".join(messages)

    if throw:
        frappe.throw(message, title=title)

    frappe.msgprint(message, title=title)


# portal health, shared by every worker
#   down     -> refuse requests, auto-retry picks the doc up
#   slow     -> desk submits go to the queue
#   inflight -> web workers in a call now; one past SLOW_RESPONSE_SECONDS, submits go to the queue
# down is per portal because it refuses work; slow only reroutes, so one flag covers all.
# down and slow are bench-wide (same portal for every site), inflight is per site.
SERVER_DOWN_CACHE_KEY = "gst_server_down"
SERVER_DOWN_CACHE_TIMEOUT = 60
PORTAL_SLOW_CACHE_KEY = "gst_portal_slow"

# long, because rerouting costs the user nothing but a short wait, and a short
# window would let a fresh burst through every time it lapsed
PORTAL_SLOW_CACHE_TIMEOUT = 600
INFLIGHT_CACHE_KEY = "gst_inflight"

# past this a reply is not instant anyway, so stop paying a web worker for it
SLOW_RESPONSE_SECONDS = 5

# past this, an entry is a dead worker, not a live call
INFLIGHT_STALE_SECONDS = 60


def server_down_message():
    return _("Government services are currently slow/down. We apologize for the inconvenience caused.")


def throw_server_down():
    frappe.throw(
        msg=server_down_message() + " " + _("Please try again after some time."),
        exc=GSPServerError,
        title=_("GSP/GST Server Down"),
    )


def get_server_down_key(api_name):
    # per portal, e-Invoice can be up while e-Waybill is down
    return f"{SERVER_DOWN_CACHE_KEY}:{api_name}"


def is_server_down(api_name):
    if frappe.get_cached_value("GST Settings", "GST Settings", "sandbox_mode") and not frappe.flags.in_test:
        return False

    # always read redis, a bulk job must see it change
    return bool(
        frappe.cache.get_value(
            get_server_down_key(api_name), expires=True, shared=True, use_local_cache=False
        )
    )


def mark_server_down(api_name):
    frappe.cache.set_value(
        get_server_down_key(api_name), True, expires_in_sec=SERVER_DOWN_CACHE_TIMEOUT, shared=True
    )


def clear_server_down(*api_names):
    frappe.cache.delete_value([get_server_down_key(api_name) for api_name in api_names], shared=True)


def is_portal_slow():
    return bool(
        frappe.cache.get_value(PORTAL_SLOW_CACHE_KEY, expires=True, shared=True, use_local_cache=False)
    )


def mark_portal_slow():
    frappe.cache.set_value(PORTAL_SLOW_CACHE_KEY, True, expires_in_sec=PORTAL_SLOW_CACHE_TIMEOUT, shared=True)


def clear_portal_slow():
    frappe.cache.delete_value(PORTAL_SLOW_CACHE_KEY, shared=True)


def get_inflight_key():
    # raw redis below, so add the site prefix here
    return frappe.cache.make_key(INFLIGHT_CACHE_KEY)


@contextmanager
def track_inflight(enabled=True):
    """Count portal calls holding a web worker, so the next submit can go to the queue instead."""
    if not (enabled and frappe.request):
        yield
        return

    member = frappe.generate_hash(length=10)

    with suppress(redis.exceptions.RedisError):
        frappe.cache.zadd(get_inflight_key(), {member: time.time()})

    try:
        yield
    finally:
        with suppress(redis.exceptions.RedisError):
            frappe.cache.zrem(get_inflight_key(), member)


def has_slow_inflight_call():
    """A web call still waiting past SLOW_RESPONSE_SECONDS. False if redis is down, so the fast path survives."""
    key = get_inflight_key()
    now = time.time()

    with suppress(redis.exceptions.RedisError):
        # a killed worker leaves its entry behind
        frappe.cache.zremrangebyscore(key, 0, now - INFLIGHT_STALE_SECONDS)
        return bool(frappe.cache.zcount(key, 0, now - SLOW_RESPONSE_SECONDS))

    return False


def gst_queue():
    """Dedicated pool if the bench set one up, so portal work can't starve other queues."""
    return "gst" if "gst" in get_queues_timeout() else "short"


def handle_server_errors(settings, doc, document_type, error):
    if frappe.message_log and frappe.message_log[-1].get("raise_exception"):
        frappe.clear_last_message()

    # the retry job scans e-Invoices of every doctype, e-Waybills of Sales Invoice only
    can_retry = (
        (document_type == "e-Invoice" or doc.doctype == "Sales Invoice")
        and settings.enable_retry_einv_ewb_generation
        and (not settings.sandbox_mode or frappe.flags.in_test)
    )

    error_message = server_down_message() + " "

    if can_retry:
        settings.db_set("is_retry_einv_ewb_generation_pending", 1, update_modified=False)
        error_message += _("Your {0} generation will be automatically retried every 5 minutes.").format(
            document_type
        )
    else:
        error_message += _("Please try again after some time.")

    status_field = "einvoice_status" if document_type == "e-Invoice" else "e_waybill_status"
    if doc.meta.has_field(status_field):
        doc.db_set({status_field: "Auto-Retry" if can_retry else "Failed"})
        doc.save_version()

    error_message_title = {
        GatewayTimeoutError: _("Gateway Timeout Error"),
        GSPServerError: _("GSP/GST Server Down"),
    }

    notify_user(error_message, title=error_message_title.get(type(error)), indicator="yellow", doc=doc)


def get_month_or_quarter_dict():
    return {
        "Jan - Mar": (1, 3),
        "Apr - Jun": (4, 6),
        "Jul - Sep": (7, 9),
        "Oct - Dec": (10, 12),
        "January": 1,
        "February": 2,
        "March": 3,
        "April": 4,
        "May": 5,
        "June": 6,
        "July": 7,
        "August": 8,
        "September": 9,
        "October": 10,
        "November": 11,
        "December": 12,
    }


MONTHS = list(get_month_or_quarter_dict().keys())[4:]


def get_period(month_or_quarter, year=None):
    month_or_quarter_no = get_month_or_quarter_dict().get(month_or_quarter)

    if isinstance(month_or_quarter_no, int):
        month_or_quarter_no = (month_or_quarter_no, month_or_quarter_no)

    if year:
        return str(month_or_quarter_no[1]).zfill(2) + str(year)

    return month_or_quarter_no


def get_periods_between_dates(
    from_date: str | datetime.date | datetime.datetime,
    to_date: str | datetime.date | datetime.datetime,
) -> list[str]:
    """Return inclusive month periods (MMYYYY) between two dates."""
    from_date = getdate(from_date)
    to_date = getdate(to_date)

    if from_date > to_date:
        from_date, to_date = to_date, from_date

    month_count = month_diff(to_date, from_date)
    return [get_first_day(from_date, d_months=offset).strftime("%m%Y") for offset in range(month_count)]


def period_to_date(period: str, day: Literal["first", "last"] = "first") -> datetime.date:
    if not period or len(period) != 6:
        frappe.throw(_("Invalid period format: {0}. Expected MMYYYY.").format(period))

    month, year = int(period[:2]), int(period[2:])
    date = getdate(f"{year}-{month:02d}-01")
    return get_last_day(date) if day == "last" else date


def period_sort_key(period: str) -> str:
    """Convert MMYYYY → YYYYMM for natural string comparison."""
    return period[2:] + period[:2]


def update_dashboard_with_gst_logs(doctype, data, *log_doctypes):
    """Add a GST Logs section to a doctype's dashboard.

    Shared by every doctype that can carry an e-Waybill / e-Invoice.
    """
    # a form cached while the API was on still asks for these counts
    data.setdefault("non_standard_fieldnames", {}).update(
        {
            "e-Waybill Log": "reference_name",
            "Integration Request": "reference_docname",
            "GST Inward Supply": "link_name",
            "e-Invoice Log": "reference_name",
        }
    )

    data.setdefault("dynamic_links", {}).update(
        reference_docname=[doctype, "reference_doctype"],
        reference_name=[doctype, "reference_doctype"],
    )

    if not is_api_enabled():
        return data

    transactions = data.setdefault("transactions", [])

    # GST Logs section looks best at the 3rd position
    # If there are less than 2 transactions, insert will be equivalent to append
    transactions.insert(2, {"label": _("GST Logs"), "items": log_doctypes})

    return data


def get_items_fieldname(doctype):
    return "assets" if doctype == "Asset Movement" else "items"


def get_items(doc):
    """Rows of the doctype's item table, which isn't always called `items`."""
    return doc.get(get_items_fieldname(doc.doctype)) or []


def is_outward_stock_entry(doc):
    if (
        doc.doctype == "Stock Entry"
        and doc.purpose in ["Material Transfer", "Material Issue"]
        and not doc.is_return
    ):
        return True


def is_inward_transaction(doc):
    """True when the goods flow towards the company, ie Bill To is the company's side.

    Everywhere else this is `is_return`; Asset Movement has no such field and states the
    direction through `purpose` instead.
    """
    if doc.get("doctype") == "Asset Movement":
        return doc.get("purpose") == "Receipt"

    return bool(doc.get("is_return"))


def is_same_gstin_allowed(doc):
    """Whether both sides of the transaction may carry the same GSTIN.

    The company is moving its own goods, so no supply takes place between distinct
    persons and NIC accepts the e-Waybill as Self -> Self ("For Own Use" and friends).
    """
    return bool(is_outward_stock_entry(doc)) or doc.get("doctype") == "Asset Movement"


def create_notification(message_content, document_type, document_name=None, request_id=None, link=None):
    # request_id shows failure response
    if request_id and (doc_name := frappe.db.get_value("Integration Request", {"request_id": request_id})):
        document_type = "Integration Request"
        document_name = doc_name

    notification = frappe.get_doc(
        {
            "doctype": "Notification Log",
            "for_user": frappe.session.user,
            "type": "Alert",
            "document_type": document_type,
            "document_name": document_name or document_type,
            "subject": message_content.get("subject"),
            "email_content": message_content.get("body"),
            "link": link,
        }
    )
    notification.insert(ignore_permissions=True)


def enable_autocommit(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        db = frappe.local.db
        autocommit = db.auto_commit_on_many_writes
        db.auto_commit_on_many_writes = 1

        try:
            return fn(*args, **kwargs)
        finally:
            db.auto_commit_on_many_writes = autocommit

    return wrapper


def get_company_gstin_number(company, address=None, gstin=None):
    """Resolve the GSTIN a report is filed for. Never picks one on the user's behalf."""
    if address:
        # an address determines the GSTIN, so resolve it through the company it is linked to
        linked_address = frappe.get_all(
            "Address",
            filters={"name": address, "link_doctype": "Company", "link_name": company},
            pluck="gstin",
        )

        if not linked_address:
            frappe.throw(
                _("Address {0} is not linked to {1}").format(frappe.bold(address), frappe.bold(company))
            )

        if not linked_address[0]:
            frappe.throw(_("Please set GSTIN in Address {0}").format(frappe.bold(address)))

        return linked_address[0]

    if gstin:
        if gstin not in get_gstin_list(company):
            frappe.throw(
                _("GSTIN {0} does not belong to {1}").format(frappe.bold(gstin), frappe.bold(company))
            )

        return gstin

    frappe.throw(_("Please select Company GSTIN"), title=_("Missing Filter"))


def has_permission_of_page(page_name, throw=False):
    """
    Check if the user has permission to access the page.
    """
    page = frappe.get_doc("Page", page_name)
    if not page.is_permitted():
        if not throw:
            return False

        raise frappe.PermissionError(_("You do not have permission to access page: {0}").format(page_name))

    return True


@frappe.whitelist()
def check_duplicate_party(field: str, value: str, party_type: str, party: str | None = None):
    """
    Check duplicates based on PAN/GSTIN for the given party type.
    """
    if not value:
        return

    if party_type not in GST_PARTY_TYPES:
        return

    frappe.has_permission(party_type, throw=True)

    value = value.upper().strip()

    # Check for duplicates
    if field == "pan":
        existing_parties = _get_duplicate_pan_party(value, party_type, party)
    elif field == "gstin":
        existing_parties = _get_duplicate_gstin_party(value, party_type, party)
    else:
        return

    if not existing_parties:
        return

    # Show message
    duplicate_links = []
    for row in existing_parties:
        party_link = get_link_to_form(party_type, row.name)
        if row.via_address:
            address_link = get_link_to_form("Address", row.address)
            link_msg = _("{0} (via Address {1})").format(party_link, address_link)

        else:
            link_msg = party_link

        duplicate_links.append(f"<li>{link_msg}</li>")

    msg = _("{0} {1} is already registered with the following {2}(s):").format(
        field.capitalize(), frappe.bold(value), party_type
    )
    msg += f"<br><br><ul>{''.join(duplicate_links)}</ul>"

    frappe.msgprint(msg=msg, indicator="orange")


def _get_duplicate_pan_party(pan, party_type, party=None):
    filters = {"pan": ("=", pan)}
    if party:
        filters["name"] = ("!=", party)

    return frappe.get_all(party_type, filters=filters)


def _get_duplicate_gstin_party(gstin, party_type, party=None):
    party_table = frappe.qb.DocType(party_type)
    address = frappe.qb.DocType("Address")
    dynamic_link = frappe.qb.DocType("Dynamic Link")

    party_query = (
        frappe.qb.from_(party_table)
        .select(
            party_table.name,
            frappe.qb.terms.ValueWrapper(None).as_("address_name"),
            frappe.qb.terms.ValueWrapper(0).as_("via_address"),
        )
        .where(party_table.gstin == gstin)
    )

    if party:
        party_query = party_query.where(party_table.name != party)

    address_query = (
        frappe.qb.from_(address)
        .join(dynamic_link)
        .on(dynamic_link.parent == address.name)
        .select(
            dynamic_link.link_name.as_("name"),
            address.name.as_("address_name"),
            frappe.qb.terms.ValueWrapper(1).as_("via_address"),
        )
        .where(dynamic_link.link_doctype == party_type)
        .where(address.gstin == gstin)
    )

    if party:
        address_query = address_query.where(dynamic_link.link_name != party)

    results = (party_query + address_query).orderby("via_address").run(as_dict=True)

    duplicates_dict = {}
    for row in results:
        if row.name in duplicates_dict:
            continue

        duplicates_dict[row.name] = frappe._dict(
            {
                "name": row.name,
                "via_address": bool(row.via_address),
                "address": row.address_name,
            }
        )

    return list(duplicates_dict.values())


def rollback_and_set_einvoice_status(doc, status):
    _rollback_and_set_status(doc, "einvoice_status", status)


def rollback_and_set_ewaybill_status(doc, status):
    _rollback_and_set_status(doc, "e_waybill_status", status)


def _rollback_and_set_status(doc, fieldname, status):
    """drop the failed attempt's writes, persist only the status"""
    if not frappe.flags.in_test:
        frappe.db.rollback()

    if not doc.meta.has_field(fieldname):
        return

    # writing the same status still bumps `modified`, which blocks saving a form opened before
    if doc.get(fieldname) == status:
        return

    # if response is pending, other viewers refetch on doc_update;
    # else the pushed doc (publish_doc_update) notifies them
    doc.db_set(fieldname, status, notify=is_response_pending())
    doc.save_version()
    commit()


def has_gst_taxes(doc):
    return any(row.gst_tax_type in TAX_TYPES for row in doc.taxes)
