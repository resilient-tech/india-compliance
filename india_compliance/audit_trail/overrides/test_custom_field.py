import re

import frappe
from frappe.tests import IntegrationTestCase

from india_compliance.audit_trail.utils import get_audit_trail_doctypes


class TestCustomField(IntegrationTestCase):
    def setUp(self):
        # set explicitly, since a previous run can leave this either way
        frappe.db.set_single_value("Accounts Settings", "enable_audit_trail", 1)
        self.addCleanup(frappe.db.set_single_value, "Accounts Settings", "enable_audit_trail", 0)

        # skips adding the column, whose DDL commits, so each test's field is rolled back with it
        frappe.flags.in_create_custom_fields = True
        self.addCleanup(setattr, frappe.flags, "in_create_custom_fields", False)

    def get_ignore_versioning_custom_field(self, doctype, ignore_versioning=1):
        # the flag also skips clearing the cache, so a meta built with this field would outlive the rollback
        self.addCleanup(frappe.clear_cache, doctype=doctype)

        return frappe.get_doc(
            {
                "doctype": "Custom Field",
                "dt": doctype,
                "fieldname": f"_test_{frappe.generate_hash(length=8)}",
                "label": "Test Ignore Versioning",
                "fieldtype": "Data",
                "ignore_versioning": ignore_versioning,
            }
        )

    def assertCannotEnableIgnoreVersioning(self, fn):
        self.assertRaisesRegex(
            frappe.ValidationError,
            re.compile(r"^(Cannot enable Ignore Versioning for*)"),
            fn,
        )

    def test_ignore_versioning_cannot_be_enabled_for_audit_trail_doctype(self):
        doc = self.get_ignore_versioning_custom_field("Sales Invoice")

        self.assertCannotEnableIgnoreVersioning(doc.insert)

        doc = self.get_ignore_versioning_custom_field("Sales Invoice", ignore_versioning=0)
        doc.insert()
        doc.ignore_versioning = 1

        self.assertCannotEnableIgnoreVersioning(doc.save)

    def test_ignore_versioning_cannot_be_enabled_for_child_table(self):
        # child table changes are recorded in the parent's Version
        self.assertIn("Sales Invoice Item", get_audit_trail_doctypes(include_children=True))

        doc = self.get_ignore_versioning_custom_field("Sales Invoice Item")

        self.assertCannotEnableIgnoreVersioning(doc.insert)

    def test_ignore_versioning_is_allowed_for_other_doctypes(self):
        doc = self.get_ignore_versioning_custom_field("ToDo")
        doc.insert()

        self.assertEqual(doc.ignore_versioning, 1)

    def test_existing_ignore_versioning_is_kept(self):
        frappe.db.set_single_value("Accounts Settings", "enable_audit_trail", 0)

        # the user's own choice, made before the Audit Trail was enabled
        doc = self.get_ignore_versioning_custom_field("Sales Invoice").insert()
        self.assertEqual(doc.ignore_versioning, 1)

        frappe.db.set_single_value("Accounts Settings", "enable_audit_trail", 1)

        # the value is unchanged, so it is left as it is
        doc.label = "Test Ignore Versioning Renamed"
        doc.save()

        self.assertEqual(doc.ignore_versioning, 1)
