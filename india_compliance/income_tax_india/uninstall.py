from frappe.custom.doctype.custom_field.custom_field import delete_custom_fields

from india_compliance.income_tax_india.constants.custom_fields import CUSTOM_FIELDS


def before_uninstall():
    delete_custom_fields(CUSTOM_FIELDS, bypass_hooks=True)
