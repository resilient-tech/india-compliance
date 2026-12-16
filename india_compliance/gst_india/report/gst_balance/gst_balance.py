# Copyright (c) 2023, Resilient Tech and contributors
# For license information, please see license.txt

import frappe
from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import (
    get_accounting_dimensions,
    get_dimension_with_children,
)
from frappe import _
from frappe.desk.reportview import build_match_conditions
from frappe.query_builder.functions import Sum
from frappe.utils import cstr
from pypika.terms import Bracket, LiteralValue

from india_compliance.gst_india.utils import (
    get_all_gst_accounts,
    get_gstin_list,
    validate_company_access,
)
from india_compliance.patches.post_install.update_company_gstin import (
    execute as _update_company_gstin,
)
from india_compliance.patches.post_install.update_company_gstin import (
    get_indian_companies,
    toggle_allow_on_submit,
)
from india_compliance.patches.post_install.update_company_gstin import (
    get_pending_voucher_types as get_voucher_types_missing_gstin,
)


def execute(filters=None):
    validate_company_access(filters.get("company"), "GL Entry")

    report = GSTBalanceReport(filters)
    columns = report.get_columns()

    if not report.gst_accounts:
        return columns, []

    if not filters.show_summary:
        data = report.get_trial_balance_data()

    else:
        data = report.get_summary_data()

    message = None
    if report.has_missing_gstin:
        message = '<div class="form-message red">{}</div>'.format(
            _(
                "Some transactions use GST accounts but have no Company GSTIN, so this report may be incorrect. Use Update GSTIN to fix them."
            )
        )

    return columns, data, message


@frappe.whitelist(methods=["POST"])
def get_pending_voucher_types(company: str | None = None):
    validate_company_access(company, "GL Entry")

    company_accounts = get_all_gst_accounts(company)
    if not company_accounts:
        return [], []

    voucher_types = get_voucher_types_missing_gstin(company_accounts)
    if voucher_types:
        toggle_allow_on_submit(True, voucher_types)

    return voucher_types, company_accounts


@frappe.whitelist(methods=["POST"])
def update_company_gstin(company: str | None = None):
    companies = [frappe._dict(name=company)] if company else get_indian_companies()

    allowed, skipped = [], []
    for row in companies:
        if validate_company_access(row.name, "Journal Entry", perm="write", throw=False):
            allowed.append(row)
        elif frappe.has_permission("Company", doc=row.name):
            skipped.append(row.name)

    if not allowed:
        frappe.throw(_("You are not permitted to update Company GSTIN."), frappe.PermissionError)

    _update_company_gstin(allowed)
    return skipped


class GSTBalanceReport:
    def __init__(self, filters=None):
        self.filters = frappe._dict(filters or {})
        self.validate_filters()
        self.gst_accounts = get_all_gst_accounts(self.filters.company)
        self.gl_entry = frappe.qb.DocType("GL Entry")
        self.has_missing_gstin = False
        self.accounting_dimensions = get_accounting_dimensions(as_list=False) or []
        self.accounting_dimensions.extend(
            [
                {
                    "fieldname": "cost_center",
                    "document_type": "Cost Center",
                },
                {
                    "fieldname": "project",
                    "document_type": "Project",
                },
            ]
        )

        self.update_child_filters()

    def validate_filters(self):
        if not self.filters.company:
            frappe.throw(_("Please select a Company"))

        if not self.filters.from_date and not self.filters.show_summary:
            frappe.throw(_("Please select a From Date"))

        if not self.filters.to_date:
            frappe.throw(_("Please select a To Date"))

        if not self.filters.show_summary and self.filters.from_date > self.filters.to_date:
            frappe.throw(_("From Date cannot be greater than To Date"))

    def update_child_filters(self):
        for dimension in self.accounting_dimensions:
            dimension = frappe._dict(dimension)
            if self.filters.get(dimension.fieldname):
                if frappe.get_cached_value("DocType", dimension.document_type, "is_tree"):
                    self.filters[dimension.fieldname] = get_dimension_with_children(
                        dimension.document_type,
                        self.filters.get(dimension.fieldname),
                    )

    def get_columns(self):
        company_currency = frappe.get_cached_value("Company", self.filters.get("company"), "default_currency")

        if not self.filters.show_summary:
            return [
                {
                    "fieldname": "account",
                    "label": _("Account"),
                    "fieldtype": "Link",
                    "options": "Account",
                    "width": 250,
                },
                {
                    "fieldname": "opening_debit",
                    "label": _("Opening (Dr)"),
                    "fieldtype": "Currency",
                    "options": company_currency,
                    "width": 150,
                },
                {
                    "fieldname": "opening_credit",
                    "label": _("Opening (Cr)"),
                    "fieldtype": "Currency",
                    "options": company_currency,
                    "width": 150,
                },
                {
                    "fieldname": "debit",
                    "label": _("Debit"),
                    "fieldtype": "Currency",
                    "options": company_currency,
                    "width": 150,
                },
                {
                    "fieldname": "credit",
                    "label": _("Credit"),
                    "fieldtype": "Currency",
                    "options": company_currency,
                    "width": 150,
                },
                {
                    "fieldname": "closing_debit",
                    "label": _("Closing (Dr)"),
                    "fieldtype": "Currency",
                    "options": company_currency,
                    "width": 150,
                },
                {
                    "fieldname": "closing_credit",
                    "label": _("Closing (Cr)"),
                    "fieldtype": "Currency",
                    "options": company_currency,
                    "width": 150,
                },
            ]

        else:
            columns = [
                {
                    "fieldname": "account",
                    "label": _("Account"),
                    "fieldtype": "Link",
                    "options": "Account",
                    "width": 250,
                }
            ]

            self.company_gstins = get_gstin_list(self.filters.company)
            for gstin in self.company_gstins:
                columns.append(
                    {
                        "fieldname": f"gstin_{gstin}",
                        "label": gstin,
                        "fieldtype": "Currency",
                        "options": company_currency,
                        "width": 150,
                    }
                )

            return columns

    def get_trial_balance_data(self):
        opening_balance = self.get_opening_balance()
        transactions = self.get_transactions()

        def _process_opening_balance(account, is_debit=True):
            row = opening_balance.get(account, {})
            balance = row.get("debit", 0) - row.get("credit", 0)

            if is_debit:
                return max(balance, 0)
            else:
                return max(-balance, 0)

        data = frappe._dict()
        for account in self.gst_accounts:
            transaction = transactions.get(account, {})
            data[account] = frappe._dict(
                {
                    "account": account,
                    "opening_debit": _process_opening_balance(account, is_debit=True),
                    "opening_credit": _process_opening_balance(account, is_debit=False),
                    "debit": transaction.get("debit", 0),
                    "credit": transaction.get("credit", 0),
                    "closing_debit": 0,
                    "closing_credit": 0,
                }
            )

            closing_balance = (data[account]["opening_debit"] + data[account]["debit"]) - (
                data[account]["opening_credit"] + data[account]["credit"]
            )

            if closing_balance > 0:
                data[account]["closing_debit"] = closing_balance
            else:
                data[account]["closing_credit"] = abs(closing_balance)

        return list(data.values())

    def get_summary_data(self):
        rows = self.get_gl_rows(self.gl_entry.posting_date <= self.filters.to_date)
        if not self.company_gstins:
            return []

        balances = {(row.account, row.company_gstin): row.debit - row.credit for row in rows}

        data = []
        for account in self.gst_accounts:
            row = frappe._dict(account=account)
            for gstin in self.company_gstins:
                row[f"gstin_{gstin}"] = balances.get((account, gstin), 0)

            data.append(row)

        return data

    def get_transactions(self):
        return self.get_account_wise_dict(
            self.get_gl_rows(
                (self.gl_entry.posting_date >= self.filters.from_date)
                & (self.gl_entry.posting_date <= self.filters.to_date)
                & (self.gl_entry.is_opening == "No")
            )
        )

    def get_opening_balance(self):
        return self.get_account_wise_dict(
            self.get_gl_rows(
                (self.gl_entry.posting_date < self.filters.from_date)
                | (
                    (self.gl_entry.posting_date >= self.filters.from_date)
                    & (self.gl_entry.posting_date <= self.filters.to_date)
                    & (self.gl_entry.is_opening == "Yes")
                )
            )
        )

    def get_gl_rows(self, condition):
        rows = self.get_gl_query().where(condition).run(as_dict=True)
        if any(not row.company_gstin for row in rows):
            self.has_missing_gstin = True

        return rows

    def get_gl_query(self):
        query = (
            frappe.qb.from_(self.gl_entry)
            .select(
                self.gl_entry.account,
                self.gl_entry.company_gstin,
                Sum(self.gl_entry.debit).as_("debit"),
                Sum(self.gl_entry.credit).as_("credit"),
            )
            .where(self.gl_entry.is_cancelled == 0)
            .where(self.gl_entry.company == self.filters.company)
            .where(self.gl_entry.account.isin(self.gst_accounts))
            .groupby(self.gl_entry.account, self.gl_entry.company_gstin)
        )

        # sum only rows the user may read, so User Permissions on Cost Center, Project etc. apply
        if match_conditions := build_match_conditions("GL Entry"):
            query = query.where(Bracket(LiteralValue(match_conditions)))

        query = self.prepare_conditions(query)

        return query

    def prepare_conditions(self, query):
        query = query.where(
            (self.gl_entry.finance_book.isin([cstr(self.filters.finance_book), ""]))
            | (self.gl_entry.finance_book.isnull())
        )

        for dimension in self.accounting_dimensions:
            dimension = frappe._dict(dimension)
            if self.filters.get(dimension.fieldname):
                query = query.where(
                    (self.gl_entry[dimension.fieldname]).isin(self.filters.get(dimension.fieldname))
                )

        return query

    def get_account_wise_dict(self, rows):
        data = {}
        for row in rows:
            if self.filters.company_gstin and row.company_gstin != self.filters.company_gstin:
                continue

            balance = data.setdefault(row.account, frappe._dict(debit=0, credit=0))
            balance.debit += row.debit
            balance.credit += row.credit

        return data
