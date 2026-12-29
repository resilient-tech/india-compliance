import re

import frappe
<<<<<<< HEAD
from frappe.tests.utils import FrappeTestCase
=======
import frappe.defaults
from frappe.tests import IntegrationTestCase
>>>>>>> 89c027e (fix: popups no longer stay above later messages (#5794))

from india_compliance.audit_trail.utils import enable_audit_trail


class TestAccountsSettings(FrappeTestCase):
    def test_validate_change_in_enable_audit_trail_and_validate_delete_linked_ledger_entries(
        self,
    ):
        doc = frappe.get_doc("Accounts Settings")

        doc.enable_audit_trail = 1
        doc.save()

        doc.delete_linked_ledger_entries = 1
        self.assertRaisesRegex(
            frappe.ValidationError,
            re.compile(r"cannot be enabled to ensure Audit Trail integrity$"),
            doc.save,
        )

        doc.reload()

        doc.enable_audit_trail = 0
        self.assertRaisesRegex(
            frappe.ValidationError,
            re.compile(r"^(Audit Trail cannot be disabled once enabled*)"),
            doc.save,
        )

    def test_reminder_is_cleared_for_everyone_once_enabled(self):
        key = "needs_audit_trail_notification"
        frappe.db.set_single_value("Accounts Settings", "enable_audit_trail", 0)
        frappe.defaults.set_user_default(key, 1, user="test@example.com")

        enable_audit_trail()

        self.assertFalse(frappe.defaults.get_user_default(key, "test@example.com"))
