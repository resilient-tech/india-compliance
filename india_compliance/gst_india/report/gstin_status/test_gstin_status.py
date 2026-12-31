# Copyright (c) 2026, Resilient Tech and contributors
# For license information, please see license.txt

import frappe
from frappe.tests import IntegrationTestCase, change_settings

from india_compliance.gst_india.doctype.gstin.gstin import create_or_update_gstin_status
from india_compliance.gst_india.report.gstin_status.gstin_status import execute


class TestGSTINStatus(IntegrationTestCase):
    GSTIN = "24AABCR6898M1ZN"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        # the report reads the cached status, which is only populated by the GSTIN API
        frappe.get_doc(
            {
                "doctype": "GSTIN",
                "gstin": cls.GSTIN,
                "status": "Active",
                "registration_date": frappe.utils.getdate(),
                "is_blocked": 0,
            }
        ).insert(ignore_if_duplicate=True, ignore_mandatory=True)

    def run_report(self, **filters):
        _columns, data = execute(frappe._dict(filters))
        return data

    def test_lists_both_party_types(self):
        rows = self.run_report()

        self.assertTrue(rows)
        self.assertEqual({"Customer", "Supplier"}, {row["party_type"] for row in rows})

    def test_party_type_filter(self):
        rows = self.run_report(party_type="Supplier")

        self.assertTrue(rows)
        self.assertEqual({"Supplier"}, {row["party_type"] for row in rows})

    def test_status_filter(self):
        rows = self.run_report(status="Active")

        self.assertTrue(rows)
        self.assertEqual({"Active"}, {row["status"] for row in rows})
        self.assertIn(self.GSTIN, {row["gstin"] for row in rows})

    @change_settings("Selling Settings", {"cust_master_name": "Naming Series"})
    @change_settings("Buying Settings", {"supp_master_name": "Naming Series"})
    def test_gstin_only_on_address_with_naming_series(self):
        for party_type in ("Customer", "Supplier"):
            # party
            field = f"{party_type.lower()}_name"
            party = frappe.get_doc({"doctype": party_type, field: f"_Test GSTIN Status {party_type}"})
            party.insert()

            # address
            frappe.get_doc(
                {
                    "doctype": "Address",
                    "address_title": party.get(field),
                    "address_type": "Billing",
                    "address_line1": "Test Address",
                    "city": "Test City",
                    "state": "Gujarat",
                    "pincode": "380015",
                    "country": "India",
                    "gstin": self.GSTIN,
                    "gst_category": "Registered Regular",
                    "links": [{"link_doctype": party_type, "link_name": party.name}],
                }
            ).insert()
            # an address also fills an unregistered party's GSTIN
            party.db_set("gstin", None)

            # report
            for filters in ({}, {"party_type": party_type}):
                rows = [row for row in self.run_report(**filters) if row["party"] == party.name]

                self.assertEqual(1, len(rows))
                self.assertEqual(self.GSTIN, rows[0]["gstin"])
                self.assertEqual(party_type, rows[0]["party_type"])
                self.assertEqual(party.get(field), rows[0]["party_name"])

    def test_is_blocked_is_blank_until_gstin_is_checked(self):
        gstin = "24AAUPV7468F1ZW"
        supplier = frappe.get_doc(
            {
                "doctype": "Supplier",
                "supplier_name": "_Test GSTIN Status Blocked",
                "gstin": gstin,
                "gst_category": "Registered Regular",
            }
        ).insert()

        def get_is_blocked():
            rows = [row for row in self.run_report() if row["party"] == supplier.name]
            self.assertEqual(1, len(rows))
            return rows[0]["is_blocked"]

        # never checked
        self.assertIsNone(get_is_blocked())

        # checked
        for block_status, is_blocked in (("U", "No"), ("B", "Yes")):
            create_or_update_gstin_status(
                response=frappe._dict(gstin=gstin, status="ACT", is_blocked=block_status)
            )
            self.assertEqual(is_blocked, get_is_blocked())

    def test_invalid_party_type_filter(self):
        with self.assertRaisesRegex(frappe.ValidationError, "Party Type must be either"):
            self.run_report(party_type="Employee")
