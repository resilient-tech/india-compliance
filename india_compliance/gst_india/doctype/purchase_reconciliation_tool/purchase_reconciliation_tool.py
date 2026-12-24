# Copyright (c) 2022, Resilient Tech and contributors
# For license information, please see license.txt

import re
from collections import defaultdict

import frappe
from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import (
    get_accounting_dimensions,
)
from frappe import _
from frappe.model.document import Document
from frappe.query_builder.functions import IfNull
from frappe.utils import add_to_date, cint, now_datetime
from frappe.utils.background_jobs import is_job_enqueued

from india_compliance.gst_india.api_classes.taxpayer_base import (
    TaxpayerBaseAPI,
    otp_handler,
)
from india_compliance.gst_india.constants import ORIGINAL_VS_AMENDED
from india_compliance.gst_india.doctype.purchase_reconciliation_tool import (
    BaseUtil,
    BillOfEntry,
    ISDInvoice,
    PurchaseInvoice,
    ReconciledData,
    Reconciler,
)
from india_compliance.gst_india.doctype.purchase_reconciliation_tool.purchase_reconciliation_utils import (
    copy_details as _copy_details,
)
from india_compliance.gst_india.doctype.purchase_reconciliation_tool.purchase_reconciliation_utils import (
    get_formatted_options,
    set_reconciliation_status,
    validate_documents_access,
)
from india_compliance.gst_india.doctype.purchase_reconciliation_tool.purchase_reconciliation_utils import (
    link_documents as _link_documents,
)
from india_compliance.gst_india.doctype.purchase_reconciliation_tool.purchase_reconciliation_utils import (
    unlink_documents as _unlink_documents,
)
from india_compliance.gst_india.utils import (
    get_gstin_list,
    get_json_from_file,
    get_party_for_gstin,
    get_timespan_date_range,
    is_api_enabled,
    period_sort_key,
    period_to_date,
    validate_company_gstin_access,
    validate_gstin_permission,
    validate_tool_access,
)
from india_compliance.gst_india.utils.exporter import COLOR_PALLATE, ExcelExporter
from india_compliance.gst_india.utils.gstin_info import (
    get_fy,
    get_latest_3b_filed_period,
    update_gstr_returns_info,
)
from india_compliance.gst_india.utils.gstr_2 import (
    IMPORT_CATEGORY,
    ISD_CATEGORY,
    ReturnType,
    download_gstr_2a,
    download_gstr_2b,
    is_gstr_1_file,
    save_gstr_2a,
    save_gstr_2b,
)
from india_compliance.gst_india.utils.itc_claim import compare_periods, format_period
from india_compliance.setup_wizard import can_fetch_gstin_info

STATUS_MAP = {
    "Accept": "Reconciled",
    "Pending": "Unreconciled",
    "Ignore": "Ignored",
}


class PurchaseReconciliationTool(Document):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.ReconciledData = ReconciledData(**self.get_reco_doc())

    def get_reco_doc(self):
        fields = (
            "company",
            "company_gstin",
            "gst_return",
            "from_date",
            "to_date",
            "include_ignored",
        )
        return {field: self.get(field) for field in fields}

    def onload(self):
        date_range = [self.from_date, self.to_date]

        self.set_onload(
            "has_missing_2b_documents",
            has_missing_2b_documents(date_range, ReturnType.GSTR2B, self.company_gstin, self.company),
        )

    @frappe.whitelist()
    def reconcile_and_generate_data(self):
        validate_tool_access(self.doctype, self)

        # reconcile purchases and inward supplies
        if frappe.flags.in_install or frappe.flags.in_migrate:
            return

        self.reconcile()
        self.ReconciledData = ReconciledData(**self.get_reco_doc())

        return self.ReconciledData.get()

    def reconcile(self):
        _Reconciler = Reconciler(**self.get_reco_doc())
        for row in ORIGINAL_VS_AMENDED:
            _Reconciler.reconcile(row["original"], row["amended"])

    @frappe.whitelist()
    def upload_gstr(self, return_type: str, period: str, file_path: str, company_gstin: str | None = None):
        frappe.has_permission("Purchase Reconciliation Tool", "write", throw=True)

        if period != self.get_return_period_from_file(return_type, file_path):
            frappe.throw(
                _("Return period {0} is not the one in the file. Please attach the file again.").format(
                    period
                ),
                title=_("Invalid Return Period"),
            )

        return_type = ReturnType(return_type)
        json_data = get_json_from_file(file_path)
        return_data = json_data if return_type == ReturnType.GSTR2A else json_data.data
        gstin = return_data.get("gstin")
        self.validate_gstin_in_file(gstin, company_gstin)

        if return_type == ReturnType.GSTR2A:
            return save_gstr_2a(gstin, period, json_data)

        if return_type == ReturnType.GSTR2B:
            return save_gstr_2b(gstin, period, json_data)

    def validate_gstin_in_file(self, gstin, selected_gstin):
        title = _("Invalid GSTIN")
        if not gstin:
            frappe.throw(
                _("Could not fetch GSTIN from file, make sure you have selected the correct file!"),
                title=title,
            )

        if selected_gstin and selected_gstin not in ("All", gstin):
            frappe.throw(
                _("The file is for GSTIN {0}, but Company GSTIN is {1}. Please select {0} or All.").format(
                    gstin, selected_gstin
                ),
                title=title,
            )

        if gstin not in get_gstin_list(self.company, exclude_isd=True):
            frappe.throw(
                _("The file is for GSTIN {0}, which is not in the Company GSTIN list of {1}.").format(
                    gstin, self.company
                ),
                title=title,
            )

        validate_company_gstin_access(gstin)

    @frappe.whitelist()
    @validate_gstin_permission
    @otp_handler
    def download_gstr(
        self,
        company_gstin: str,
        date_range: str | list,
        return_type: str | None = None,
        return_period: str | None = None,
        force: bool = False,
    ):
        frappe.has_permission("Purchase Reconciliation Tool", "write", throw=True)

        job_id = f"purchase_reconciliation_tool:{company_gstin}:{return_type}"

        if is_job_enqueued(job_id):
            return {
                "message": _(
                    "A download job is already in progress for the GSTIN - {0} and Return Type - {1}"
                ).format(company_gstin, return_type),
            }

        TaxpayerBaseAPI(company_gstin).validate_auth_token()

        frappe.enqueue(
            download_gstr,
            company_gstin=company_gstin,
            date_range=date_range,
            return_type=return_type,
            return_period=return_period,
            force=force,
            queue="long",
            job_id=job_id,
            now=frappe.flags.in_test,
            timeout=1800,
            deduplicate=True,
        )

    @frappe.whitelist()
    @validate_gstin_permission
    def get_import_history(
        self,
        company_gstin: str,
        return_type: str,
        date_range: str | list,
        for_download: bool = True,
    ):
        frappe.has_permission("Purchase Reconciliation Tool", "write", throw=True)

        if not return_type:
            return

        pending_download = defaultdict(set)
        download_history = defaultdict(set)

        has_single_gstin = company_gstin != "All"
        action = "Download" if for_download else "Upload"

        return_type = ReturnType(return_type)
        company_gstins = get_gstin_list(self.company) if company_gstin == "All" else [company_gstin]

        for gst_no in company_gstins:
            periods = BaseUtil.get_periods(date_range, return_type, gst_no, True)

            history = get_import_history(gst_no, return_type, periods)
            history = {(log.return_period, log.gstin): log for log in history}

            for period in periods:
                download_row = history.get((period, gst_no))

                if not download_row:
                    pending_download[period].add(gst_no)

                elif has_single_gstin:
                    download_history[period].add(download_row.last_updated_on.strftime("%d-%m-%Y %H:%M:%S"))

        # ensure data order is maintained
        def get_map(data):
            return [[k, v] for k, v in data.items()]

        return {
            "pending_download": (get_map(pending_download) or f"No Pending {action}s"),
            "download_history": (get_map(download_history) or f"No {action} History"),
        }

    @frappe.whitelist()
    def get_return_period_from_file(self, return_type: str, file_path: str):
        """
        Permissions check not necessary as response is not sensitive
        """
        if not file_path:
            return

        return_type = ReturnType(return_type)
        try:
            json_data = get_json_from_file(file_path)
            if return_type == ReturnType.GSTR2A:
                return None if is_gstr_1_file(json_data) else json_data.get("fp")

            if return_type == ReturnType.GSTR2B:
                return json_data.get("data").get("rtnprd")

        except Exception:
            pass

    @frappe.whitelist()
    def get_date_range(self, period: str):
        """
        Permissions check not necessary as response is not sensitive
        """
        if not period or period == "Custom":
            return

        return get_timespan_date_range(period.lower(), self.company)

    @frappe.whitelist()
    def get_invoice_details(self, purchase_name: str | None, inward_supply_name: str | None):
        validate_tool_access(self.doctype, self)

        self.ReconciledData = ReconciledData(**self.get_reco_doc())
        return self.ReconciledData.get_manually_matched_data(purchase_name, inward_supply_name)

    @frappe.whitelist()
    def link_documents(
        self,
        purchase_invoice_name: str | None,
        inward_supply_name: str | None,
        link_doctype: str | None,
    ):
        validate_tool_access(self.doctype, self)

        purchases, inward_supplies = _link_documents(purchase_invoice_name, inward_supply_name, link_doctype)

        return self.ReconciledData.get(purchases, inward_supplies)

    @frappe.whitelist()
    def unlink_documents(self, data: str | list, exclude_from_reconciliation: bool = False):
        validate_tool_access(self.doctype, self)

        purchases, inward_supplies = _unlink_documents(data, exclude_from_reconciliation)

        return self.ReconciledData.get(purchases, inward_supplies)

    @frappe.whitelist()
    def copy_details(self, data: str | list, fields: str | list | None = None):
        validate_tool_access(self.doctype, self)

        copied = _copy_details(data, fields, tool=self.doctype)

        if not copied:
            return

        purchases, inward_supplies = copied

        return self.ReconciledData.get(purchases, inward_supplies)

    @frappe.whitelist()
    def apply_action(self, data: str | dict | frappe._dict | list, action: str):
        validate_tool_access(self.doctype, self)

        data = frappe.parse_json(data)
        status = STATUS_MAP.get(action)

        inward_supplies = []
        purchases = []
        boe = []
        isd = []

        for doc in data:
            # a doc with both sides is matched, a doc with one side is not
            is_linked = doc.get("inward_supply_name") and doc.get("purchase_invoice_name")

            if action == "Ignore" and is_linked:
                continue

            elif "Accept" in action and not is_linked:
                continue

            if inward_supply_name := doc.get("inward_supply_name"):
                inward_supplies.append(inward_supply_name)

            purchase_doctype = doc.get("purchase_doctype")
            if purchase_doctype == "Purchase Invoice":
                purchases.append(doc.get("purchase_invoice_name"))

            elif purchase_doctype == "Bill of Entry":
                boe.append(doc.get("purchase_invoice_name"))

            elif purchase_doctype == "ISD Recipient Invoice":
                isd.append(doc.get("purchase_invoice_name"))

        validate_documents_access(
            {
                "GST Inward Supply": inward_supplies,
                "Purchase Invoice": purchases,
                "Bill of Entry": boe,
                "ISD Recipient Invoice": isd,
            }
        )

        if inward_supplies:
            frappe.db.set_value("GST Inward Supply", {"name": ("in", inward_supplies)}, "action", action)

        set_reconciliation_status("Purchase Invoice", purchases, status)
        set_reconciliation_status("Bill of Entry", boe, status)
        set_reconciliation_status("ISD Recipient Invoice", isd, status)

    @frappe.whitelist()
    def get_link_options(self, doctype: str, filters: dict | frappe._dict):
        validate_tool_access(self.doctype, self)

        if isinstance(filters, dict):
            filters = frappe._dict(filters)

        # no dates picked, so fall back to the window the unmatched lookup uses
        filters.from_date = filters.get("from_date") or self.ReconciledData.purchase_from_date
        filters.to_date = filters.get("to_date") or self.to_date

        options = []
        if doctype == "Purchase Invoice":
            options = self.get_purchase_invoice_options(filters)

        elif doctype == "GST Inward Supply":
            options = self.get_inward_supply_options(filters)

        elif doctype == "Bill of Entry":
            options = self.get_bill_of_entry_options(filters)

        elif doctype == "ISD Recipient Invoice":
            options = self.get_isd_recipient_invoice_options(filters)

        # filters go back so the dialog can show the window actually applied
        return {"options": options, "filters": filters}

    def get_purchase_invoice_options(self, filters):
        PI = frappe.qb.DocType("Purchase Invoice")
        query = (
            self.ReconciledData.query_purchase_invoice(["gst_category", "is_return"])
            .where(PI.supplier_gstin.like(f"%{filters.supplier_gstin}%"))
            .where(PI.posting_date[filters.from_date : filters.to_date])
        )

        if not filters.show_matched:
            query = query.where(PI.name.notin(PurchaseInvoice.query_matched_purchase_invoice()))

        return get_formatted_options(query.run(as_dict=True))

    def get_inward_supply_options(self, filters):
        GSTR2 = frappe.qb.DocType("GST Inward Supply")
        query = (
            self.ReconciledData.query_inward_supply(["classification"])
            .where(IfNull(GSTR2.supplier_gstin, "").like(f"%{filters.supplier_gstin}%"))
            .where(GSTR2.bill_date[filters.from_date : filters.to_date])
        )

        if self.gst_return == "GSTR 2B":
            query = query.where(
                GSTR2.return_period_2b.isin(BaseUtil._get_periods(self.from_date, self.to_date))
            )

        if filters.get("purchase_doctype") == "Purchase Invoice":
            query = query.where(GSTR2.classification.notin(IMPORT_CATEGORY))
        elif filters.get("purchase_doctype") == "Bill of Entry":
            query = query.where(GSTR2.classification.isin(IMPORT_CATEGORY))
        elif filters.get("purchase_doctype") == "ISD Recipient Invoice":
            query = query.where(GSTR2.classification.isin(ISD_CATEGORY))

        if not filters.show_matched:
            query = query.where(IfNull(GSTR2.link_name, "") == "")

        return get_formatted_options(query.run(as_dict=True))

    def get_bill_of_entry_options(self, filters):
        BOE = frappe.qb.DocType("Bill of Entry")
        query = self.ReconciledData.query_bill_of_entry().where(
            BOE.posting_date[filters.from_date : filters.to_date]
        )

        if not filters.show_matched:
            query = query.where(BOE.name.notin(BillOfEntry.query_matched_bill_of_entry()))

        return get_formatted_options(query.run(as_dict=True))

    def get_isd_recipient_invoice_options(self, filters):
        ISD = frappe.qb.DocType("ISD Recipient Invoice")
        query = (
            self.ReconciledData.query_isd_invoice()
            .where(IfNull(ISD.party_gstin, "").like(f"%{filters.supplier_gstin}%"))
            .where(ISD.posting_date[filters.from_date : filters.to_date])
        )

        if not filters.show_matched:
            query = query.where(ISD.name.notin(ISDInvoice.query_match_isd_invoices()))

        return get_formatted_options(query.run(as_dict=True))


def download_gstr(
    company_gstin,
    date_range,
    return_type,
    return_period=None,
    force=False,
):
    return_type = ReturnType(return_type)

    if return_period:
        periods = [return_period]
    else:
        periods = BaseUtil.get_periods(date_range, return_type, company_gstin)
        periods = get_periods_to_download(company_gstin, return_type, periods, download_all=force)

    if not periods:
        return

    latest_period = max(periods, key=period_sort_key)
    _check_gstr3b_status(company_gstin, latest_period)

    try:
        if return_type == ReturnType.GSTR2A:
            return download_gstr_2a(company_gstin, periods)

        if return_type == ReturnType.GSTR2B:
            return download_gstr_2b(company_gstin, periods)

    except Exception as e:
        frappe.log_error(title="2A/2B Download Failed")
        frappe.publish_realtime(
            "gstr_2a_2b_download_message",
            {
                "title": _("2A/2B Download Failed"),
                "message": str(e),
                "indicator": "red",
            },
            user=frappe.session.user,
        )


def _check_gstr3b_status(gstin, return_period):
    """
    Checks if the previous return period's GSTR-3B filing status is up-to-date locally.
    If not, initiates a status update from the GST Portal via Public API.
    """
    if not (gstin and return_period):
        return

    company = get_party_for_gstin(gstin, "Company")
    last_filed_period = get_latest_3b_filed_period(company, gstin)
    if last_filed_period:
        last_filed_period = last_filed_period[0]

    prev_period = format_period(add_to_date(period_to_date(return_period), months=-1))

    # If last filed period is recent enough (>= prev_period), local data is fresh
    if last_filed_period and compare_periods(last_filed_period, prev_period) >= 0:
        return

    if not can_fetch_gstin_info():
        return

    try:
        update_gstr_returns_info(company, gstin, get_fy(prev_period))
    except Exception:
        frappe.log_error(title="GSTR-3B Status Update Failed")


def get_periods_to_download(company_gstin, return_type, periods, download_all=False):
    if return_type == ReturnType.GSTR2B:
        periods = filter_redownload_periods(company_gstin, return_type, periods)

    if download_all:
        return periods

    # get missing periods
    existing_periods = get_import_history(company_gstin, return_type, periods, pluck="return_period")

    return [period for period in periods if period not in existing_periods]


def filter_redownload_periods(company_gstin, return_type, periods):
    # check if redownload is useful. not useful if data is downloaded after 3B is filed
    dont_redownload = get_import_history(
        company_gstin, return_type, periods, fields=("return_period", "dont_redownload")
    )
    dont_redownload = [log.return_period for log in dont_redownload if log.dont_redownload]

    return [period for period in periods if period not in dont_redownload]


def get_import_history(
    company_gstins: list | str,
    return_type: ReturnType,
    periods: list[str],
    *,
    fields=None,
    pluck=None,
):
    if not (fields or pluck):
        fields = (
            "return_period",
            "classification",
            "data_not_found",
            "last_updated_on",
            "request_id",
            "gstin",
        )

    if isinstance(company_gstins, str):
        company_gstins = [company_gstins]

    return frappe.db.get_all(
        "GSTR Import Log",
        filters={
            "gstin": ("in", company_gstins),
            "return_type": return_type.value,
            "return_period": ("in", periods),
        },
        fields=fields,
        pluck=pluck,
    )


@frappe.whitelist()
@validate_gstin_permission
def get_date_range_and_check_missing_documents(
    period: str,
    company: str | None = None,
    company_gstin: str | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
):
    # a module method: a form method sends the form back and can undo newer date edits
    frappe.has_permission("Purchase Reconciliation Tool", "read", throw=True)

    if period == "Custom":
        date_range = [from_date, to_date]
    else:
        date_range = get_timespan_date_range(period.lower(), company)

    if not (date_range and all(date_range)):
        return

    return {
        "date_range": date_range,
        "has_missing_2b_documents": has_missing_2b_documents(
            date_range, ReturnType.GSTR2B, company_gstin, company
        ),
    }


def has_missing_2b_documents(date_range, return_type: ReturnType, company_gstin, company):
    company_gstins = get_gstin_list(company) if company_gstin == "All" else [company_gstin]

    for gstin in company_gstins:
        periods = BaseUtil.get_periods(date_range, return_type, gstin, True)

        if not periods:
            continue

        history = get_import_history(gstin, return_type, periods)
        history = {(log.return_period, log.gstin): log for log in history}

        if not history:
            return True

        for period in periods:
            download = history.get((period, gstin))
            if not download or download.data_not_found or download.request_id:
                return True

    return False


@frappe.whitelist()
def generate_excel_attachment(data: str | list, doc: str | dict | frappe._dict):
    doc = frappe._dict(frappe.parse_json(doc))
    validate_tool_access("Purchase Reconciliation Tool", doc, "email")

    build_data = BuildExcel(doc, data, is_supplier_specific=True, email=True)

    xlsx_file, filename = build_data.export_data()
    xlsx_data = xlsx_file.getvalue()

    # Upload attachment for email xlsx data using communication make() method
    file = frappe.get_doc(
        {
            "doctype": "File",
            "attached_to_doctype": "Purchase Reconciliation Tool",
            "attached_to_name": "Purchase Reconciliation Tool",
            "file_name": f"{filename}.xlsx",
            "is_private": 1,
            "content": xlsx_data,
        }
    )
    file.save(ignore_permissions=True)
    return [file]


@frappe.whitelist()
def download_excel_report(
    data: str | list, doc: str | dict | frappe._dict, is_supplier_specific: bool = False
):
    doc = frappe._dict(frappe.parse_json(doc))
    validate_tool_access("Purchase Reconciliation Tool", doc, "export")

    build_data = BuildExcel(doc, data, is_supplier_specific)
    build_data.export_data()


def parse_params(fun):
    def wrapper(*args, **kwargs):
        args = (frappe.parse_json(arg) for arg in args)
        kwargs = {k: frappe.parse_json(v) for k, v in kwargs.items()}
        return fun(*args, **kwargs)

    return wrapper


class AutoReconcile:
    def __init__(self):
        self.gst_settings = frappe.get_cached_doc("GST Settings")
        self.today = frappe.utils.getdate()

        self.inward_supply_from_date = frappe.utils.add_months(
            frappe.utils.get_first_day(self.today),
            -cint(self.gst_settings.inward_supply_period - 1),
        )
        self.reconciliation_companies = self.get_reconciliation_company_list()

    def download_gst_returns(self):
        if not self.is_reconciliation_enabled():
            return

        gstins = self.get_gstins_with_valid_credentials()

        for gstin in gstins:
            # suppliers keep adding bills to 2A until 3B is filed
            download_gstr(
                date_range=[self.get_first_day_without_3b_filed(gstin), self.today],
                company_gstin=gstin,
                return_type=ReturnType.GSTR2A.value,
                force=True,
            )

            for return_type in (ReturnType.GSTR2A, ReturnType.GSTR2B):
                download_gstr(
                    date_range=[
                        self.inward_supply_from_date.strftime("%Y-%m-%d"),
                        self.today.strftime("%Y-%m-%d"),
                    ],
                    company_gstin=gstin,
                    return_type=return_type.value,
                )

    def get_first_day_without_3b_filed(self, gstin):
        company = get_party_for_gstin(gstin, "Company")
        if not (last_filed_period := get_latest_3b_filed_period(company, gstin)):
            return self.inward_supply_from_date

        return max(
            self.inward_supply_from_date,
            add_to_date(period_to_date(last_filed_period[0]), months=1),
        )

    def get_gstins_with_valid_credentials(self):
        valid_gstins = set()

        for row in self.gst_settings.credentials:
            if not self.is_authenticated_credential(row):
                continue

            valid_gstins.add(row.gstin)

        return valid_gstins

    def is_authenticated_credential(self, credential_row):
        """Returns True if reconciliation is enabled for the company and the session is valid"""
        return (
            credential_row.company in self.reconciliation_companies
            and credential_row.session_expiry
            and credential_row.session_expiry >= now_datetime()
        )

    def reconcile_purchases(self):
        """Reconcile purchases for selected companies and GSTINs with valid credentials"""
        if not self.is_reconciliation_enabled():
            return

        for company in self.reconciliation_companies:
            self.reconcile_purchases_for_company(company)

    def reconcile_purchases_for_company(self, company):
        frappe.get_doc(
            {
                "doctype": "Purchase Reconciliation Tool",
                "company": company,
                "company_gstin": "All",
                "gst_return": "Both GSTR 2A & 2B",
                "from_date": self.inward_supply_from_date,
                "to_date": self.today,
                "include_ignored": 0,
            }
        ).reconcile()

    def get_reconciliation_company_list(self):
        """Returns list of companies for which auto reconciliation is enabled and credentials are available"""
        companies = set()
        for credential in self.gst_settings.credentials:
            if credential.service == "Returns":
                companies.add(credential.company)

        return companies

    def is_reconciliation_enabled(self):
        """Returns True if auto reconciliation is enabled for the current day"""
        if not is_api_enabled(self.gst_settings):
            return False

        if self.gst_settings.sandbox_mode:
            return False

        return self.gst_settings.enable_auto_reconciliation and self.gst_settings.get(
            "reconcile_on_" + frappe.utils.getdate().strftime("%A").lower()
        )


def auto_download_gstr():
    """Auto download GSTR 2A and 2B"""
    # downloading 2A on every run can outlast the 5 minutes a scheduled job gets
    frappe.enqueue(
        download_gst_returns,
        queue="long",
        timeout=1800,
        job_id="auto_download_gstr",
        deduplicate=True,
    )


def download_gst_returns():
    AutoReconcile().download_gst_returns()


def auto_reconcile():
    """Auto reconcile purchases and inward supplies"""
    AutoReconcile().reconcile_purchases()


class BuildExcel:
    COLOR_PALLATE = COLOR_PALLATE

    @parse_params
    def __init__(self, doc, data, is_supplier_specific=False, email=False):
        """
        :param doc: purchase reconciliation tool doc
        :param data: data to be exported
        :param is_supplier_specific: if true, data will be downloded for specific supplier
        :param email: send the file as email
        """
        self.doc = doc
        self.data = data
        self.is_supplier_specific = is_supplier_specific
        self.email = email
        self.set_headers()
        self.set_filters()

    def export_data(self):
        """Exports data to an excel file"""
        excel = ExcelExporter()
        excel.create_sheet(
            sheet_name="Match Summary Data",
            filters=self.filters,
            headers=self.match_summary_header,
            data=self.get_match_summary_data(),
            default_data_format={"bg_color": self.COLOR_PALLATE.light_gray},
            default_header_format={"bg_color": self.COLOR_PALLATE.dark_gray},
        )

        if not self.is_supplier_specific:
            excel.create_sheet(
                sheet_name="Supplier Data",
                filters=self.filters,
                headers=self.supplier_header,
                data=self.get_supplier_data(),
                default_data_format={"bg_color": self.COLOR_PALLATE.light_gray},
                default_header_format={"bg_color": self.COLOR_PALLATE.dark_gray},
            )

        excel.create_sheet(
            sheet_name="Invoice Data",
            filters=self.filters,
            merged_headers=self.get_merge_headers(),
            headers=self.invoice_header,
            data=self.get_invoice_data(),
            default_data_format={"bg_color": self.COLOR_PALLATE.light_gray},
            default_header_format={"bg_color": self.COLOR_PALLATE.dark_gray},
        )

        excel.remove_sheet("Sheet")

        file_name = self.get_file_name()
        if self.email:
            xlsx_data = excel.save_workbook()
            return [xlsx_data, file_name]

        excel.export(file_name)

    def set_headers(self):
        """Sets headers for the excel file"""

        self.match_summary_header = self.get_match_summary_columns()
        self.supplier_header = self.get_supplier_columns()
        self.invoice_header = self.get_invoice_columns()

    def set_filters(self):
        """Add filters to the sheet"""

        label = "2B" if self.doc.gst_return == "GSTR 2B" else "2A/2B"
        self.period = f"{self.doc.from_date} to {self.doc.to_date}"

        self.filters = frappe._dict(
            {
                "Company Name": self.doc.company,
                "GSTIN": self.doc.company_gstin,
                f"Return Period ({label})": self.period,
            }
        )

    def get_merge_headers(self):
        """Returns merged_headers for the excel file"""
        return frappe._dict(
            {
                "2A / 2B": ["inward_supply_bill_no", "inward_supply_cess"],
                "Purchase Data": ["purchase_bill_no", "purchase_cess"],
            }
        )

    def get_match_summary_data(self):
        return self.process_data(
            self.data.get("match_summary"),
            self.match_summary_header,
        )

    def get_supplier_data(self):
        return self.process_data(self.data.get("supplier_summary"), self.supplier_header)

    def get_invoice_data(self):
        data = ReconciledData(**self.doc).get_consolidated_data(
            self.data.get("purchases"),
            self.data.get("inward_supplies"),
            prefix="inward_supply",
        )

        # name the file as the supplier tab names this supplier
        supplier = (self.data.get("supplier_summary") or data)[0]

        # remove special characters (not allowed in excel sheet name)
        self.supplier_name = re.sub(r"[<>[\]?:|*]", "", supplier.get("supplier_name"))
        self.supplier_gstin = supplier.get("supplier_gstin")

        return self.process_data(data, self.invoice_header)

    def process_data(self, data, column_list):
        """return required list of dict for the excel file"""
        if not data:
            return

        out = []
        fields = [d.get("fieldname") for d in column_list]
        for row in data:
            new_row = {}
            for field in fields:
                if field not in row:
                    row[field] = None

                self.assign_value(field, row, new_row)

            out.append(new_row)

        return out

    def assign_value(self, field, source_data, target_data):
        if source_data.get(field) is None:
            target_data[field] = None
            return

        if "is_reverse_charge" in field:
            target_data[field] = "Yes" if source_data.get(field) else "No"
            return

        if field in ("gstr_1_filled", "gstr_3b_filled"):
            target_data[field] = "Yes" if source_data.get(field) else "No"
            return

        target_data[field] = source_data.get(field)

    def get_file_name(self):
        """Returns file name for the excel file"""
        if not self.is_supplier_specific:
            return f"{self.doc.company_gstin}_{self.period}_report"

        file_name = f"{self.supplier_name}_{self.supplier_gstin}"
        return file_name.replace(" ", "_")

    def get_match_summary_columns(self):
        """
        Defaults:
            - bg_color: self.COLOR_PALLATE.dark_gray
            - bg_color_data": self.COLOR_PALLATE.light_gray
            - bold: 1
            - align_header: "center"
            - align_data: "general"
            - width: 20
        """
        return [
            {
                "label": "Match Status",
                "fieldname": "match_status",
                "data_format": {"horizontal": "left"},
                "header_format": {"horizontal": "center"},
            },
            {
                "label": "Count \n 2A/2B Docs",
                "fieldname": "inward_supply_count",
                "fieldtype": "Int",
                "data_format": {"number_format": "#,##0"},
            },
            {
                "label": "Count \n Purchase Docs",
                "fieldname": "purchase_count",
                "fieldtype": "Int",
                "data_format": {"number_format": "#,##0"},
            },
            {
                "label": "Taxable Amount Diff \n 2A/2B - Purchase",
                "fieldname": "taxable_value_difference",
                "fieldtype": "Float",
                "data_format": {
                    "bg_color": self.COLOR_PALLATE.light_pink,
                    "number_format": "0.00",
                },
                "header_format": {
                    "bg_color": self.COLOR_PALLATE.dark_pink,
                },
            },
            {
                "label": "Tax Difference \n 2A/2B - Purchase",
                "fieldname": "tax_difference",
                "fieldtype": "Float",
                "data_format": {
                    "bg_color": self.COLOR_PALLATE.light_pink,
                    "number_format": "0.00",
                },
                "header_format": {
                    "bg_color": self.COLOR_PALLATE.dark_pink,
                },
            },
            {
                "label": "%Action Taken",
                "fieldname": "action_taken_count",
                "data_format": {"number_format": "0.00%"},
                "width": 12,
            },
        ]

    def get_supplier_columns(self):
        return [
            {
                "label": "Supplier Name",
                "fieldname": "supplier_name",
                "data_format": {"horizontal": "left"},
            },
            {
                "label": "Supplier GSTIN",
                "fieldname": "supplier_gstin",
                "data_format": {"horizontal": "left"},
            },
            {
                "label": "Count \n 2A/2B Docs",
                "fieldname": "inward_supply_count",
                "fieldtype": "Int",
                "data_format": {"number_format": "#,##0"},
            },
            {
                "label": "Count \n Purchase Docs",
                "fieldname": "purchase_count",
                "fieldtype": "Int",
                "data_format": {
                    "number_format": "#,##0",
                },
            },
            {
                "label": "Taxable Amount Diff \n 2A/2B - Purchase",
                "fieldname": "taxable_value_difference",
                "fieldtype": "Float",
                "data_format": {
                    "bg_color": self.COLOR_PALLATE.light_pink,
                    "number_format": "0.00",
                },
                "header_format": {
                    "bg_color": self.COLOR_PALLATE.dark_pink,
                },
            },
            {
                "label": "Tax Difference \n 2A/2B - Purchase",
                "fieldname": "tax_difference",
                "fieldtype": "Float",
                "data_format": {
                    "bg_color": self.COLOR_PALLATE.light_pink,
                    "number_format": "0.00",
                },
                "header_format": {
                    "bg_color": self.COLOR_PALLATE.dark_pink,
                },
            },
            {
                "label": "%Action Taken",
                "fieldname": "action_taken_count",
                "data_format": {"number_format": "0.00%"},
                "header_format": {
                    "width": 12,
                },
            },
        ]

    def get_invoice_columns(self):
        self.dimension_fields = ["project", "cost_center", *get_accounting_dimensions()]
        dimension_columns = [
            {
                "label": frappe.unscrub(dimension),
                "fieldname": dimension,
                "data_format": {
                    "horizontal": "left",
                },
            }
            for dimension in self.dimension_fields
        ]

        self.pr_columns = [
            {
                "label": "Bill No",
                "fieldname": "purchase_bill_no",
                "compare_with": "inward_supply_bill_no",
                "data_format": {
                    "horizontal": "left",
                    "bg_color": self.COLOR_PALLATE.light_green,
                },
                "header_format": {
                    "bg_color": self.COLOR_PALLATE.green,
                    "width": 12,
                },
            },
            {
                "label": "Bill Date",
                "fieldname": "purchase_bill_date",
                "compare_with": "inward_supply_bill_date",
                "data_format": {
                    "horizontal": "center",
                    "bg_color": self.COLOR_PALLATE.light_green,
                },
                "header_format": {
                    "bg_color": self.COLOR_PALLATE.green,
                    "width": 12,
                },
            },
            {
                "label": "Supplier GSTIN",
                "fieldname": "purchase_supplier_gstin",
                "compare_with": "inward_supply_supplier_gstin",
                "data_format": {
                    "horizontal": "left",
                    "bg_color": self.COLOR_PALLATE.light_green,
                },
                "header_format": {
                    "bg_color": self.COLOR_PALLATE.green,
                    "width": 15,
                },
            },
            {
                "label": "Place of Supply",
                "fieldname": "purchase_place_of_supply",
                "compare_with": "inward_supply_place_of_supply",
                "data_format": {
                    "horizontal": "left",
                    "bg_color": self.COLOR_PALLATE.light_green,
                },
                "header_format": {
                    "bg_color": self.COLOR_PALLATE.green,
                    "width": 12,
                },
            },
            {
                "label": "Reverse Charge",
                "fieldname": "purchase_is_reverse_charge",
                "compare_with": "inward_supply_is_reverse_charge",
                "data_format": {
                    "horizontal": "center",
                    "bg_color": self.COLOR_PALLATE.light_green,
                },
                "header_format": {
                    "bg_color": self.COLOR_PALLATE.green,
                    "width": 12,
                },
            },
            {
                "label": "Taxable Value",
                "fieldname": "purchase_taxable_value",
                "compare_with": "inward_supply_taxable_value",
                "fieldtype": "Float",
                "data_format": {
                    "bg_color": self.COLOR_PALLATE.light_green,
                    "number_format": "0.00",
                },
                "header_format": {
                    "bg_color": self.COLOR_PALLATE.green,
                    "width": 12,
                },
            },
            {
                "label": "CGST",
                "fieldname": "purchase_cgst",
                "compare_with": "inward_supply_cgst",
                "fieldtype": "Float",
                "data_format": {
                    "bg_color": self.COLOR_PALLATE.light_green,
                    "number_format": "0.00",
                },
                "header_format": {
                    "bg_color": self.COLOR_PALLATE.green,
                    "width": 12,
                },
            },
            {
                "label": "SGST",
                "fieldname": "purchase_sgst",
                "compare_with": "inward_supply_sgst",
                "fieldtype": "Float",
                "data_format": {
                    "bg_color": self.COLOR_PALLATE.light_green,
                    "number_format": "0.00",
                },
                "header_format": {
                    "bg_color": self.COLOR_PALLATE.green,
                    "width": 12,
                },
            },
            {
                "label": "IGST",
                "fieldname": "purchase_igst",
                "compare_with": "inward_supply_igst",
                "fieldtype": "Float",
                "data_format": {
                    "bg_color": self.COLOR_PALLATE.light_green,
                    "number_format": "0.00",
                },
                "header_format": {
                    "bg_color": self.COLOR_PALLATE.green,
                    "width": 12,
                },
            },
            {
                "label": "CESS",
                "fieldname": "purchase_cess",
                "compare_with": "inward_supply_cess",
                "fieldtype": "Float",
                "data_format": {
                    "bg_color": self.COLOR_PALLATE.light_green,
                    "number_format": "0.00",
                },
                "header_format": {
                    "bg_color": self.COLOR_PALLATE.green,
                    "width": 12,
                },
            },
        ]

        self.inward_supply_columns = [
            {
                "label": "Bill No",
                "fieldname": "inward_supply_bill_no",
                "compare_with": "purchase_bill_no",
                "data_format": {
                    "horizontal": "left",
                    "bg_color": self.COLOR_PALLATE.light_blue,
                },
                "header_format": {
                    "bg_color": self.COLOR_PALLATE.sky_blue,
                    "width": 12,
                },
            },
            {
                "label": "Bill Date",
                "fieldname": "inward_supply_bill_date",
                "compare_with": "purchase_bill_date",
                "data_format": {
                    "horizontal": "center",
                    "bg_color": self.COLOR_PALLATE.light_blue,
                },
                "header_format": {
                    "bg_color": self.COLOR_PALLATE.sky_blue,
                    "width": 12,
                },
            },
            {
                "label": "Supplier GSTIN",
                "fieldname": "inward_supply_supplier_gstin",
                "compare_with": "purchase_supplier_gstin",
                "data_format": {
                    "horizontal": "left",
                    "bg_color": self.COLOR_PALLATE.light_blue,
                },
                "header_format": {
                    "bg_color": self.COLOR_PALLATE.sky_blue,
                    "width": 15,
                },
            },
            {
                "label": "Place of Supply",
                "fieldname": "inward_supply_place_of_supply",
                "compare_with": "purchase_place_of_supply",
                "data_format": {
                    "horizontal": "left",
                    "bg_color": self.COLOR_PALLATE.light_blue,
                },
                "header_format": {
                    "bg_color": self.COLOR_PALLATE.sky_blue,
                    "width": 12,
                },
            },
            {
                "label": "Reverse Charge",
                "fieldname": "inward_supply_is_reverse_charge",
                "compare_with": "purchase_is_reverse_charge",
                "data_format": {
                    "horizontal": "center",
                    "bg_color": self.COLOR_PALLATE.light_blue,
                },
                "header_format": {
                    "bg_color": self.COLOR_PALLATE.sky_blue,
                    "width": 12,
                },
            },
            {
                "label": "Taxable Value",
                "fieldname": "inward_supply_taxable_value",
                "compare_with": "purchase_taxable_value",
                "fieldtype": "Float",
                "data_format": {
                    "number_format": "0.00",
                    "bg_color": self.COLOR_PALLATE.light_blue,
                },
                "header_format": {
                    "bg_color": self.COLOR_PALLATE.sky_blue,
                    "width": 12,
                },
            },
            {
                "label": "CGST",
                "fieldname": "inward_supply_cgst",
                "compare_with": "purchase_cgst",
                "fieldtype": "Float",
                "data_format": {
                    "number_format": "0.00",
                    "bg_color": self.COLOR_PALLATE.light_blue,
                },
                "header_format": {
                    "bg_color": self.COLOR_PALLATE.sky_blue,
                    "width": 12,
                },
            },
            {
                "label": "SGST",
                "fieldname": "inward_supply_sgst",
                "compare_with": "purchase_sgst",
                "fieldtype": "Float",
                "data_format": {
                    "number_format": "0.00",
                    "bg_color": self.COLOR_PALLATE.light_blue,
                },
                "header_format": {
                    "bg_color": self.COLOR_PALLATE.sky_blue,
                    "width": 12,
                },
            },
            {
                "label": "IGST",
                "fieldname": "inward_supply_igst",
                "compare_with": "purchase_igst",
                "fieldtype": "Float",
                "data_format": {
                    "number_format": "0.00",
                    "bg_color": self.COLOR_PALLATE.light_blue,
                },
                "header_format": {
                    "bg_color": self.COLOR_PALLATE.sky_blue,
                    "width": 12,
                },
            },
            {
                "label": "CESS",
                "fieldname": "inward_supply_cess",
                "compare_with": "purchase_cess",
                "fieldtype": "Float",
                "data_format": {
                    "number_format": "0.00",
                    "bg_color": self.COLOR_PALLATE.light_blue,
                },
                "header_format": {
                    "bg_color": self.COLOR_PALLATE.sky_blue,
                    "width": 12,
                },
            },
        ]

        inv_columns = [
            {
                "label": "Action Status",
                "fieldname": "action",
                "data_format": {"horizontal": "center"},
            },
            {
                "label": "Match Status",
                "fieldname": "match_status",
                "data_format": {"horizontal": "left"},
            },
            {
                "label": "Supplier Name",
                "fieldname": "supplier_name",
                "data_format": {"horizontal": "left"},
            },
            {
                "label": "PAN",
                "fieldname": "pan",
                "data_format": {"horizontal": "center"},
                "header_format": {
                    "width": 15,
                },
            },
            {
                "label": "Classification",
                "fieldname": "classification",
                "data_format": {"horizontal": "center"},
                "header_format": {
                    "width": 14,
                },
            },
            *dimension_columns,
            {
                "label": "Inward Supply Name",
                "fieldname": "inward_supply_name",
                "data_format": {
                    "horizontal": "left",
                },
            },
            {
                "label": "Purchase Document Name",
                "fieldname": "purchase_invoice_name",
                "data_format": {
                    "horizontal": "left",
                },
            },
            {
                "label": "Taxable Value Difference",
                "fieldname": "taxable_value_difference",
                "fieldtype": "Float",
                "data_format": {
                    "bg_color": self.COLOR_PALLATE.light_pink,
                    "number_format": "0.00",
                },
                "header_format": {
                    "bg_color": self.COLOR_PALLATE.dark_pink,
                    "width": 12,
                },
            },
            {
                "label": "Tax Difference",
                "fieldname": "tax_difference",
                "fieldtype": "Float",
                "data_format": {
                    "bg_color": self.COLOR_PALLATE.light_pink,
                    "number_format": "0.00",
                },
                "header_format": {
                    "bg_color": self.COLOR_PALLATE.dark_pink,
                    "width": 12,
                },
            },
            {
                "label": "Differences",
                "fieldname": "differences",
                "data_format": {
                    "horizontal": "left",
                    "bg_color": self.COLOR_PALLATE.light_pink,
                },
                "header_format": {
                    "bg_color": self.COLOR_PALLATE.dark_pink,
                    "width": 25,
                },
            },
            {
                "label": "GSTR-2B Period",
                "fieldname": "return_period_2b",
                "data_format": {"horizontal": "center"},
                "header_format": {"width": 15},
            },
            {
                "label": "ITC Claim Period (Books)",
                "fieldname": "itc_claim_period",
                "data_format": {"horizontal": "center"},
                "header_format": {"width": 15},
            },
            {
                "label": "ITC Availability",
                "fieldname": "itc_availability",
                "data_format": {"horizontal": "left"},
                "header_format": {"width": 12},
            },
            {
                "label": "Reason for ITC Unavailability",
                "fieldname": "reason_itc_unavailability",
                "data_format": {"horizontal": "left"},
                "header_format": {"width": 25},
            },
            {
                "label": "GSTR-1 Filed",
                "fieldname": "gstr_1_filled",
                "data_format": {"horizontal": "center"},
                "header_format": {"width": 12},
            },
            {
                "label": "GSTR-3B Filed",
                "fieldname": "gstr_3b_filled",
                "data_format": {"horizontal": "center"},
                "header_format": {"width": 12},
            },
            {
                "label": "IRN Source",
                "fieldname": "irn_source",
                "data_format": {"horizontal": "center"},
                "header_format": {"width": 15},
            },
            {
                "label": "IRN Number",
                "fieldname": "irn_number",
                "data_format": {"horizontal": "left"},
                "header_format": {"width": 35},
            },
            {
                "label": "IRN Generation Date",
                "fieldname": "irn_gen_date",
                "data_format": {"horizontal": "center"},
                "header_format": {"width": 15},
            },
        ]

        if self.doc.company_gstin == "All":
            self.inward_supply_columns.insert(
                3,
                {
                    "label": "Company GSTIN",
                    "fieldname": "inward_supply_company_gstin",
                    "compare_with": "purchase_company_gstin",
                    "data_format": {
                        "horizontal": "left",
                        "bg_color": self.COLOR_PALLATE.light_blue,
                    },
                    "header_format": {
                        "bg_color": self.COLOR_PALLATE.sky_blue,
                        "width": 15,
                    },
                },
            )
            self.pr_columns.insert(
                3,
                {
                    "label": "Company GSTIN",
                    "fieldname": "purchase_company_gstin",
                    "compare_with": "inward_supply_company_gstin",
                    "data_format": {
                        "horizontal": "left",
                        "bg_color": self.COLOR_PALLATE.light_green,
                    },
                    "header_format": {
                        "bg_color": self.COLOR_PALLATE.green,
                        "width": 15,
                    },
                },
            )

        inv_columns.extend(self.inward_supply_columns)
        inv_columns.extend(self.pr_columns)

        return inv_columns
