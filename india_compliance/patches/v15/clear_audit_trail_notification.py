import frappe.defaults

from india_compliance.audit_trail.utils import is_audit_trail_enabled


def execute():
    # left for users who haven't logged in since it was enabled
    if is_audit_trail_enabled():
        frappe.defaults.clear_default("needs_audit_trail_notification")
