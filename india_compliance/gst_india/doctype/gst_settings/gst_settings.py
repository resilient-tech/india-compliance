# Copyright (c) 2017, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.query_builder.functions import IfNull
from frappe.utils import add_to_date, cint, getdate

from india_compliance.gst_india.constants import (
    GST_ACCOUNT_FIELDS,
    GST_PARTY_TYPES,
    TAXABLE_GST_TREATMENTS,
)
from india_compliance.gst_india.constants.custom_fields import (
    E_INVOICE_FIELDS,
    E_WAYBILL_FIELDS,
    SALES_REVERSE_CHARGE_FIELDS,
)
from india_compliance.gst_india.constants.e_invoice import (
    E_INVOICE_DOCTYPES,
    E_INVOICE_FROM_PI_START_DATE,
)
from india_compliance.gst_india.doctype.gst_return_log.gst_return_log import (
    add_comment_to_gst_return_log,
    update_is_not_latest_gstr1_data,
)
from india_compliance.gst_india.doctype.gstin.gstin import get_gstr_1_filed_upto
from india_compliance.gst_india.page.india_compliance_account import (
    _disable_api_promo,
    post_login,
)
from india_compliance.gst_india.utils import (
    can_enable_api,
    is_api_enabled,
    is_production_api_enabled,
)
from india_compliance.gst_india.utils.gstin_info import get_gstin_info
from india_compliance.utils.custom_fields import toggle_custom_fields

E_INVOICE_START_DATE = "2021-01-01"

RETRY_E_INVOICE_E_WAYBILL_JOB = (
    "india_compliance.gst_india.utils.e_invoice.retry_e_invoice_e_waybill_generation"
)


class GSTSettings(Document):
    def onload(self):
        if is_api_enabled(self) and frappe.db.get_global("has_missing_gst_category"):
            self.set_onload("has_missing_gst_category", True)

        if not (can_enable_api(self) or frappe.db.get_global("ic_api_promo_dismissed")):
            self.set_onload("can_show_promo", True)

    def validate(self):
        self.update_dependant_fields()

        if not frappe.flags.in_install:
            self.validate_enable_api()
            self.validate_gst_accounts()
            self.validate_e_invoice_applicability_date()
            self.validate_credentials()
            self.validate_gstin_status_refresh_interval()
            self.warn_for_nil_exempt_e_invoice_treatment()

        self.clear_api_auth_session()
        self.update_retry_e_invoice_e_waybill_scheduled_job()
        self.update_e_invoice_status()
        self.validate_unique_states()

    def warn_for_nil_exempt_e_invoice_treatment(self):
        if not self.enable_e_invoice:
            return

        if self.nil_exempt_e_invoice_treatment != "Generate with Taxable Values":
            return

        if not self.has_value_changed("nil_exempt_e_invoice_treatment"):
            return

        frappe.msgprint(
            _(
                "e-Invoice for Nil / Exempted / Non-GST items will be generated with <b>Taxable Values</b>.<br/><br/>"
                "Not Recommended: Auto populated in GSTR-1 as Zero-Rated, causing inconsistencies. Use only if required."
            ),
            indicator="orange",
        )

    def update_e_invoice_status(self):
        previous_doc = self.get_doc_before_save()

        fields_to_check = (
            "enable_e_invoice",
            "e_invoice_applicable_from",
            "apply_e_invoice_only_for_selected_companies",
            "e_invoice_from_pi_applicable_from",
        )

        changed_fields = {field for field in fields_to_check if previous_doc.get(field) != self.get(field)}
        companies_changed = not self.is_child_table_same("e_invoice_applicable_companies")

        if not (changed_fields or companies_changed):
            return

        # the Purchase Invoice date alone doesn't change any Sales Invoice status
        doctypes = E_INVOICE_DOCTYPES
        if changed_fields == {"e_invoice_from_pi_applicable_from"} and not companies_changed:
            doctypes = ("Purchase Invoice",)

        # the job reads GST Settings, so it must see this save
        frappe.enqueue(
            update_e_invoice_status,
            queue="long",
            timeout=6000,
            enqueue_after_commit=True,
            doctypes=doctypes,
        )

    def validate_unique_states(self):
        seen_states = set()
        for row in self.e_waybill_threshold_for_intrastate:
            state = row.get("state")
            if state in seen_states:
                frappe.throw(
                    _(
                        "Row #{0}: State {1} appears multiple times in E-Waybill Threshold for Intrastate table"
                    ).format(row.idx, frappe.bold(state))
                )

            seen_states.add(state)

    def clear_api_auth_session(self):
        if self.has_value_changed("api_secret") and self.api_secret:
            post_login()

    def update_dependant_fields(self):
        if self.attach_e_waybill_print:
            self.fetch_e_waybill_data = 1

        if self.enable_e_invoice and not self.e_invoice_from_pi_applicable_from:
            self.e_invoice_from_pi_applicable_from = max(
                getdate(E_INVOICE_FROM_PI_START_DATE),
                getdate(self.e_invoice_applicable_from or E_INVOICE_FROM_PI_START_DATE),
            )

    def on_update(self):
        self.update_custom_fields()
        # clear session boot cache
        frappe.cache.delete_keys("bootinfo")

    def update_retry_e_invoice_e_waybill_scheduled_job(self):
        if not self.has_value_changed("enable_retry_einv_ewb_generation"):
            return

        frappe.db.set_value(
            "Scheduled Job Type",
            {"method": RETRY_E_INVOICE_E_WAYBILL_JOB},
            "stopped",
            cint(not self.enable_retry_einv_ewb_generation),
        )

    def update_auto_refresh_authtoken_scheduled_job(self):
        if not self.has_value_changed("enable_auto_reconciliation"):
            return

        frappe.db.set_value(
            "Scheduled Job Type",
            {
                "method": "india_compliance.gst_india.doctype.purchase_reconciliation_tool.purchase_reconciliation_tool.auto_refresh_authtoken"
            },
            "stopped",
            cint(not self.enable_auto_reconciliation),
        )

    def get_gstin_with_credentials(self, service=None):
        if not service:
            return

        if service == "Returns" and not self:
            return

        if service == "e-Waybill" and not self.enable_e_waybill:
            return

        if service == "e-Invoice" and not self.enable_e_invoice:
            return

        if service in ["e-Invoice", "e-Waybill"]:
            service = "e-Waybill / e-Invoice"

        for row in self.credentials:
            if row.service == service:
                return row.gstin

    def validate_gst_accounts(self):
        account_list = []
        company_wise_account_types = {}
        other_company_accounts = []
        invalid_root_type_accounts = []
        account_companies = {
            row.name: row
            for row in frappe.get_all(
                "Account",
                filters={
                    "name": (
                        "in",
                        [
                            row.get(fieldname)
                            for row in self.gst_accounts
                            for fieldname in GST_ACCOUNT_FIELDS
                            if row.get(fieldname)
                        ],
                    )
                },
                fields=["name", "company", "root_type"],
            )
        }

        for row in self.gst_accounts:
            # Validate Duplicate Accounts
            for fieldname in GST_ACCOUNT_FIELDS:
                account = row.get(fieldname)
                if not account:
                    continue

                if account in account_list:
                    frappe.throw(
                        _("Row #{0}: Account {1} appears multiple times").format(
                            row.idx,
                            frappe.bold(account),
                        )
                    )

                account_list.append(account)

                account_row = account_companies.get(account)
                account_company = account_row.company if account_row else None

                if account_company != row.company:
                    other_company_accounts.append(
                        "<li>{}</li>".format(
                            _("Row #{0}: {1} belongs to {2}").format(
                                row.idx,
                                frappe.bold(account),
                                frappe.bold(account_company),
                            )
                        )
                    )

                # Period Closing Voucher closes Income/Expense accounts, so GST accounts
                # (Asset/Liability in nature) must not be configured as either (#4089)
                if account_row and account_row.root_type in ("Income", "Expense"):
                    invalid_root_type_accounts.append(
                        "<li>{}</li>".format(
                            _("Row #{0}: {1} is an {2} account").format(
                                row.idx,
                                frappe.bold(account),
                                frappe.bold(account_row.root_type),
                            )
                        )
                    )

            # Validate Duplicate Account Types for each Company
            account_types = company_wise_account_types.setdefault(row.company, [])
            if row.account_type in account_types:
                frappe.throw(
                    _("Row #{0}: Account Type {1} appears multiple times for {2}").format(
                        row.idx,
                        frappe.bold(row.account_type),
                        frappe.bold(row.company),
                    )
                )

            account_types.append(row.account_type)

        if invalid_root_type_accounts:
            frappe.throw(
                _(
                    "GST accounts cannot be Income or Expense accounts, as they are closed by Period Closing Voucher:"
                )
                + f"<br><ul>{''.join(invalid_root_type_accounts)}</ul>",
                title=_("Invalid GST Accounts"),
            )

        if other_company_accounts:
            frappe.throw(
                _("The following accounts do not belong to the company on their row:")
                + f"<br><ul>{''.join(other_company_accounts)}</ul>",
                title=_("Invalid GST Accounts"),
            )

    def update_custom_fields(self):
        if self.has_value_changed("enable_e_waybill"):
            toggle_custom_fields(E_WAYBILL_FIELDS, self.enable_e_waybill)

        if self.has_value_changed("enable_e_invoice"):
            toggle_custom_fields(E_INVOICE_FIELDS, self.enable_e_invoice)

        if self.has_value_changed("enable_reverse_charge_in_sales"):
            toggle_custom_fields(SALES_REVERSE_CHARGE_FIELDS, self.enable_reverse_charge_in_sales)

        if self.has_value_changed("enable_e_waybill_from_asset_movement") and (
            self.enable_e_waybill_from_asset_movement
        ):
            from india_compliance.gst_india.overrides.asset_movement import set_naming_for_e_waybill

            set_naming_for_e_waybill()

    def validate_e_invoice_applicability_date(self):
        if not self.enable_api or not self.enable_e_invoice:
            return

        if not self.e_invoice_applicable_from and not self.apply_e_invoice_only_for_selected_companies:
            frappe.throw(
                _("{0} is mandatory for enabling e-Invoice").format(
                    frappe.bold(self.meta.get_label("e_invoice_applicable_from"))
                )
            )

        if self.e_invoice_applicable_from and (
            getdate(self.e_invoice_applicable_from) < getdate(E_INVOICE_START_DATE)
        ):
            frappe.throw(
                _("{0} date cannot be before {1}").format(
                    frappe.bold(self.meta.get_label("e_invoice_applicable_from")),
                    E_INVOICE_START_DATE,
                )
            )

        if self.apply_e_invoice_only_for_selected_companies:
            self.validate_e_invoice_applicable_companies()

    def validate_credentials(self):
        # Validate credentials only when API/credential-related fields are updated.
        if not self.should_validate_credentials():
            return

        if not self.enable_api:
            return

        for credential in self.credentials:
            if credential.service == "Returns":
                self.validate_app_key(credential)
                continue

            if credential.password:
                continue

            frappe.throw(
                _("Row #{0}: Password is required when setting a GST Credential for {1}").format(
                    credential.idx, credential.service
                ),
                frappe.MandatoryError,
                _("Missing Required Field"),
            )

        if (
            (self.enable_e_invoice or self.enable_e_waybill)
            and not self.sandbox_mode
            and not frappe.flags.in_setup_wizard
            and all(credential.service != "e-Waybill / e-Invoice" for credential in self.credentials)
        ):
            frappe.msgprint(
                _(
                    "Please set credentials for e-Waybill / e-Invoice to use API"
                    " features.<br>"
                    "For more information, refer to the following documentation: {0}"
                ).format(
                    """
                <a href="https://docs.indiacompliance.app/docs/ewaybill-and-einvoice/gst_settings" target="_blank">
                    Setup Credentials for e-Waybill / e-Invoice
                </a>
                """
                ),
                indicator="yellow",
            )

    def should_validate_credentials(self):
        return any(
            (
                self.has_value_changed("enable_api"),
                self.has_value_changed("enable_e_invoice"),
                self.has_value_changed("enable_e_waybill"),
                self.has_value_changed("sandbox_mode"),
                not self.is_child_table_same("credentials"),
            )
        )

    def validate_app_key(self, credential):
        if not credential.app_key or len(credential.app_key) != 32:
            credential.app_key = frappe.generate_hash(length=32)

    def validate_enable_api(self):
        if self.enable_api and self.has_value_changed("enable_api") and not can_enable_api(self):
            frappe.throw(_("Please counfigure your India Compliance Account to enable API features"))

        if self.sandbox_mode and self.autofill_party_info and self.has_value_changed("sandbox_mode"):
            frappe.msgprint(
                _("Autofill Party Information based on GSTIN is not supported in sandbox mode"),
            )

    def validate_e_invoice_applicable_companies(self):
        if not self.e_invoice_applicable_companies:
            frappe.throw(_("You must select at least one company to which e-Invoice is Applicable"))

        company_list = []
        for row in self.e_invoice_applicable_companies:
            if not row.applicable_from:
                frappe.throw(
                    _("Row #{0}: {1} is mandatory for enabling e-Invoice").format(
                        row.idx, frappe.bold(row.meta.get_label("applicable_from"))
                    )
                )

            if getdate(row.applicable_from) < getdate(E_INVOICE_START_DATE):
                frappe.throw(
                    _("Row #{0}: {1} date cannot be before {2}").format(
                        row.idx,
                        frappe.bold(row.meta.get_label("applicable_from")),
                        E_INVOICE_START_DATE,
                    )
                )

            if row.company in company_list:
                frappe.throw(
                    _("Row #{0}: {1} {2} appears multiple times").format(
                        row.idx, row.meta.get_label("company"), frappe.bold(row.company)
                    )
                )

            company_list.append(row.company)

    def validate_gstin_status_refresh_interval(self):
        if not (
            self.enable_api
            and self.validate_gstin_status
            and self.get("gstin_status_refresh_interval", 0) < 15
        ):
            return

        self.gstin_status_refresh_interval = 15
        frappe.msgprint(
            _("GSTIN status refresh interval is set to 15"),
            alert=True,
            indicator="yellow",
        )

    def is_sek_valid(self, gstin, throw=False, threshold=30):
        for credential in self.credentials:
            if credential.service == "Returns" and credential.gstin == gstin:
                break

        else:
            if throw:
                frappe.throw(_("No credential found for the GSTIN {0} in the GST Settings").format(gstin))

            return False

        if credential.session_expiry and credential.session_expiry > add_to_date(
            None, minutes=threshold * -1
        ):
            return True

    def has_valid_credentials(self, gstin, service, throw=False):
        for credential in self.credentials:
            if credential.gstin == gstin and credential.service == service:
                break
        else:
            message = _("No credential found for the GSTIN {0} in the GST Settings").format(gstin)

            if throw:
                frappe.throw(message)

            return False

        return True

    # GSTR 1 UTILITY
    def is_gstr1_api_enabled(self, gstin, warn_for_missing_credentials=False):
        if not is_production_api_enabled(self):
            return False

        if not self.enable_gstr_1_api:
            return False

        if not self.has_valid_credentials(gstin, "Returns"):
            if warn_for_missing_credentials:
                frappe.publish_realtime(
                    "show_missing_gst_credentials_message",
                    dict(
                        message=_(
                            "Credentials are missing for GSTIN {0} for service Returns in GST Settings"
                        ).format(gstin),
                        title=_("Missing Credentials"),
                    ),
                    user=frappe.session.user,
                )

            return False

        return True


@frappe.whitelist()
def disable_api_promo():
    if frappe.has_permission("GST Settings", "write"):
        _disable_api_promo()


@frappe.whitelist()
def enqueue_update_gst_category():
    frappe.has_permission("GST Settings", "write", throw=True)
    frappe.enqueue(update_gst_category, queue="long", timeout=6000)
    frappe.msgprint(
        _("Updating GST Category in background"),
        alert=True,
    )


def update_gst_category():
    if not is_api_enabled():
        return

    # get all Addresses with linked party
    address_without_category = frappe.get_all(
        "Address",
        fields=("name", "gstin"),
        filters={
            "link_doctype": ("in", GST_PARTY_TYPES),
            "link_name": ("!=", ""),
            "gst_category": ("in", ("", None)),
        },
    )

    # party-wise addresses
    category_map = {}
    gstin_info_map = {}

    for address in address_without_category:
        gstin = address.gstin

        if gstin not in gstin_info_map:
            gstin_info_map[gstin] = get_gstin_info(
                gstin, doc=frappe._dict(docname="Address", name=address.name)
            )

        gst_category = gstin_info_map[gstin].gst_category

        category_map.setdefault(gst_category, []).append(address.name)

    for gst_category, addresses in category_map.items():
        frappe.db.set_value("Address", {"name": ("in", addresses)}, "gst_category", gst_category)

    frappe.db.set_global("has_missing_gst_category", None)


def update_e_invoice_status(doctypes=E_INVOICE_DOCTYPES):
    """
    - Update e-Invoice status based on Applicability
    - Update "Pending" and "Not Applicable" Status
    """

    gst_settings = frappe.get_cached_doc("GST Settings")

    companies = [None]
    if gst_settings.apply_e_invoice_only_for_selected_companies:
        companies = frappe.get_all("Company", filters={"country": "India"}, pluck="name")

    for doctype in doctypes:
        if not gst_settings.enable_e_invoice:
            update_not_applicable_status(doctype=doctype)
            continue

        # NIC sandbox gives a self-invoice an IRN for any date
        ignore_date = gst_settings.sandbox_mode and doctype == "Purchase Invoice"

        for company in companies:
            e_invoice_applicability_date = get_e_invoice_applicability_date(
                company, gst_settings, throw=False, doctype=doctype
            )

            if not e_invoice_applicability_date:
                update_not_applicable_status(company=company, doctype=doctype)
                continue

            if ignore_date:
                update_pending_status(company=company, doctype=doctype)
                continue

            update_pending_status(e_invoice_applicability_date, company, doctype)
            update_not_applicable_status(e_invoice_applicability_date, company, doctype)


def get_e_invoice_applicability_date(company, settings=None, throw=True, doctype="Sales Invoice"):
    if not settings:
        settings = frappe.get_cached_doc("GST Settings")

    e_invoice_applicable_from = settings.e_invoice_applicable_from

    if settings.apply_e_invoice_only_for_selected_companies:
        for row in settings.e_invoice_applicable_companies:
            if company == row.company:
                e_invoice_applicable_from = row.applicable_from
                break

        else:
            return

    if doctype != "Purchase Invoice" or not e_invoice_applicable_from:
        return e_invoice_applicable_from

    if not settings.e_invoice_from_pi_applicable_from:
        return

    # self-invoices need both the company's e-Invoice date and the Purchase Invoice date to have passed
    return max(getdate(e_invoice_applicable_from), getdate(settings.e_invoice_from_pi_applicable_from))


def update_pending_status(e_invoice_applicability_date=None, company=None, doctype="Sales Invoice"):
    invoice = frappe.qb.DocType(doctype)

    query = (
        frappe.qb.update(invoice)
        .set(invoice.einvoice_status, "Pending")
        # Failed, Auto-Retry and Cancelled invoices keep their status: they were already handled
        .where(IfNull(invoice.einvoice_status, "").isin(("", "Not Applicable")))
        .where(IfNull(invoice.irn, "") == "")
        .where(invoice.docstatus == 1)
        .where(IfNull(invoice.company_gstin, "") != "")
        .where(invoice.is_opening != "Yes")
    )

    if doctype == "Purchase Invoice":
        query = query.where(invoice.is_reverse_charge == 1).where(IfNull(invoice.supplier_gstin, "") == "")
    else:
        query = query.where(
            IfNull(invoice.billing_address_gstin, "") != IfNull(invoice.company_gstin, "")
        ).where(
            (IfNull(invoice.place_of_supply, "") == "96-Other Countries")
            | (IfNull(invoice.billing_address_gstin, "") != "")
        )

    if e_invoice_applicability_date:
        query = query.where(invoice.posting_date >= e_invoice_applicability_date)

    gst_settings = frappe.get_cached_doc("GST Settings")
    if gst_settings.nil_exempt_e_invoice_treatment == "Do Not Generate":
        invoice_item = frappe.qb.DocType(f"{doctype} Item")
        # use subquery, not UPDATE..JOIN (invalid on postgres)
        query = query.where(
            invoice.name.isin(
                frappe.qb.from_(invoice_item)
                .select(invoice_item.parent)
                .where(invoice_item.gst_treatment.isin(TAXABLE_GST_TREATMENTS))
            )
        )

    if company:
        query = query.where(invoice.company == company)

    query.run()


def update_not_applicable_status(e_invoice_applicability_date=None, company=None, doctype="Sales Invoice"):
    invoice = frappe.qb.DocType(doctype)
    query = (
        frappe.qb.update(invoice)
        .set(invoice.einvoice_status, "Not Applicable")
        .where(IfNull(invoice.einvoice_status, "") == "Pending")
        .where(invoice.docstatus == 1)
    )
    if e_invoice_applicability_date:
        query = query.where(invoice.posting_date < e_invoice_applicability_date)

    if company:
        query = query.where(invoice.company == company)

    query.run()


def restrict_gstr_1_transaction_for(doc, gst_settings=None, action="submit"):
    """
    Check if the user is allowed to modify transactions before the GSTR-1 filing date
    Additionally, update the `is_not_latest_gstr1_data` field in the GST Return Log
    """
    posting_date = getdate(doc.posting_date)

    if not gst_settings:
        gst_settings = frappe.get_cached_doc("GST Settings")

    restrict = True

    if not gst_settings.restrict_changes_after_gstr_1:
        update_is_not_latest_gstr1_data(posting_date, doc.company_gstin)
        return

    gstr_1_filed_upto = get_gstr_1_filed_upto(doc.company_gstin)

    if not gstr_1_filed_upto:
        restrict = False

    elif posting_date > getdate(gstr_1_filed_upto):
        restrict = False

    if gst_settings.role_allowed_to_modify in frappe.get_roles() or frappe.session.user == "Administrator":
        restrict = False

    if restrict:
        return gstr_1_filed_upto

    # postprocess
    update_is_not_latest_gstr1_data(posting_date, doc.company_gstin)

    if posting_date <= getdate(gstr_1_filed_upto):
        add_comment_to_gst_return_log(doc, action)
