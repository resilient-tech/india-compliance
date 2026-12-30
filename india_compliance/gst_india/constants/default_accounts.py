"""Default accounts that India Compliance adds to the Default Accounts table of a Company."""

from erpnext.accounts.default_accounts import DefaultAccountPurpose
from frappe import N_

# all apps share one list of purposes, a later app replaces the same key without an error
IC_CUSTOMS_DUTY_EXPENSE = "IC_CUSTOMS_DUTY_EXPENSE"
IC_CUSTOMS_DUTY_PAYABLE = "IC_CUSTOMS_DUTY_PAYABLE"
IC_GST_EXPENSE = "IC_GST_EXPENSE"
IC_ISD_PROVISIONAL = "IC_ISD_PROVISIONAL"

DEFAULT_ACCOUNT_PURPOSES = (
    DefaultAccountPurpose(
        key=IC_CUSTOMS_DUTY_EXPENSE,
        label=N_("Default Customs Duty Expense Account"),
        filters={"root_type": "Expense"},
        fieldname="default_customs_expense_account",
    ),
    DefaultAccountPurpose(
        key=IC_CUSTOMS_DUTY_PAYABLE,
        label=N_("Default Customs Duty Payable Account"),
        filters={"root_type": "Liability"},
        fieldname="default_customs_payable_account",
    ),
    DefaultAccountPurpose(
        key=IC_GST_EXPENSE,
        label=N_("Default GST Expense Account"),
        filters={},
        fieldname="default_gst_expense_account",
    ),
    DefaultAccountPurpose(
        key=IC_ISD_PROVISIONAL,
        label=N_("Default ISD Provisional Account"),
        filters={},
        fieldname="default_isd_provisional_account",
    ),
)


def get_default_account_purposes():
    return {purpose.key: purpose for purpose in DEFAULT_ACCOUNT_PURPOSES}
