import frappe
from erpnext.patches.v17_0.move_company_default_accounts_to_child_table import (
    execute as move_default_accounts,
)

from india_compliance.gst_india.constants.default_accounts import DEFAULT_ACCOUNT_PURPOSES
from india_compliance.utils.custom_fields import delete_old_fields


def execute():
    # ERPNext moves the accounts of a column only when Company has no field for it
    delete_old_fields([purpose.fieldname for purpose in DEFAULT_ACCOUNT_PURPOSES], "Company")
    frappe.clear_cache(doctype="Company")

    move_default_accounts()
