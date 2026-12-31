import json

import frappe
from erpnext.accounts.party import _get_party_details
from frappe.tests.utils import FrappeTestCase

from india_compliance.gst_india.overrides.payment_entry import update_party_details
from india_compliance.gst_india.overrides.transaction import (
    get_gst_details,
    get_party_details_for_subcontracting,
)

COMPANY = "_Test Indian Registered Company"
COMPANY_GSTIN = "24AAQCA8719H1ZC"
CUSTOMER = "_Test Registered Customer"
CUSTOMER_GSTIN = "24AANFA2641L1ZF"
SUPPLIER = "_Test Registered Supplier"
SUPPLIER_GSTIN = "24AABCR6898M1ZN"
ADDRESS = "_Test Registered Customer-Billing"
SUPPLIER_ADDRESS = "_Test Registered Supplier-Billing"
COMPANY_ADDRESS = "_Test Indian Registered Company-Billing"


class TestPartyDetails(FrappeTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.portal_user = cls.create_user("portal", "Customer", user_type="Website User")
        cls.accounts_user = cls.create_user("accounts", "Accounts User")
        # can select a customer, but not read it
        cls.delivery_user = cls.create_user("delivery", "Delivery User")
        # no access to addresses
        cls.stock_user = cls.create_user("stock", "Stock User")
        # no access to customers
        cls.purchase_user = cls.create_user("purchase", "Purchase User")
        # can read only one supplier
        cls.restricted_user = cls.create_user("restricted", "Purchase User")
        frappe.get_doc(
            {
                "doctype": "User Permission",
                "user": cls.restricted_user,
                "allow": "Supplier",
                "for_value": "_Test Unregistered Supplier",
            }
        ).insert(ignore_if_duplicate=True)

    @classmethod
    def create_user(cls, name, role, user_type="System User"):
        user = frappe.get_doc(
            {
                "doctype": "User",
                "email": f"party-details-{name}@example.com",
                "first_name": name,
                "user_type": user_type,
                "send_welcome_email": 0,
            }
        ).insert(ignore_if_duplicate=True)
        user.add_roles(role)
        return user.name

    def test_portal_user_gets_no_party_details(self):
        for method, doctype, party_details in (
            (get_gst_details, "Sales Invoice", {"customer": CUSTOMER}),
            (get_gst_details, "Purchase Invoice", {"supplier": SUPPLIER}),
            (get_gst_details, "Sales Invoice", {"customer_address": ADDRESS}),
            (get_gst_details, "Sales Invoice", {"shipping_address_name": ADDRESS}),
            (get_gst_details, "Purchase Invoice", {"supplier_address": SUPPLIER_ADDRESS}),
            (get_gst_details, "Stock Entry", {"bill_from_address": SUPPLIER_ADDRESS}),
            (get_gst_details, "Stock Entry", {"bill_to_address": ADDRESS}),
            (update_party_details, "Payment Entry", {"customer": CUSTOMER}),
            (get_party_details_for_subcontracting, "Subcontracting Order", {"supplier": SUPPLIER}),
        ):
            with (
                self.subTest(method=method.__name__, party_details=party_details),
                self.set_user(self.portal_user),
            ):
                self.assertRaises(frappe.PermissionError, method, json.dumps(party_details), doctype, COMPANY)

    def test_filter_is_not_accepted_as_a_party(self):
        for doctype, fieldname in (
            ("Sales Invoice", "customer"),
            ("Purchase Invoice", "supplier"),
            ("Sales Invoice", "customer_address"),
            ("Purchase Invoice", "supplier_address"),
            ("Stock Entry", "bill_from_address"),
            ("Stock Entry", "bill_to_address"),
        ):
            for value in ({"name": ["like", "_Test%"]}, ["like", "_Test%"]):
                party_details = json.dumps({fieldname: value})
                with self.subTest(fieldname=fieldname, value=value), self.set_user(self.accounts_user):
                    self.assertRaises(
                        (frappe.PermissionError, frappe.DoesNotExistError),
                        get_gst_details,
                        party_details,
                        doctype,
                        COMPANY,
                    )

    def test_staff_gets_party_details(self):
        for user in (self.accounts_user, self.delivery_user):
            with self.subTest(user=user), self.set_user(user):
                details = get_gst_details(json.dumps({"customer": CUSTOMER}), "Delivery Note", COMPANY)
                self.assertEqual(details.billing_address_gstin, CUSTOMER_GSTIN)

                details = get_gst_details(json.dumps({"supplier": SUPPLIER}), "Purchase Receipt", COMPANY)
                self.assertEqual(details.supplier_gstin, SUPPLIER_GSTIN)

        with self.set_user(self.accounts_user):
            details = update_party_details(json.dumps({"customer": CUSTOMER}), "Payment Entry", COMPANY)
            self.assertEqual(details["customer_address"], ADDRESS)
            self.assertEqual(details["place_of_supply"], "24-Gujarat")

    def test_subcontracting_checks_the_supplier_and_its_address(self):
        for doctype, party_details in (
            ("Subcontracting Order", {"supplier": SUPPLIER}),
            ("Stock Entry", {"supplier": SUPPLIER, "purpose": "Send to Subcontractor"}),
        ):
            args = (json.dumps(party_details), doctype, COMPANY)
            with self.subTest(doctype=doctype):
                with self.set_user(self.purchase_user):
                    details = get_party_details_for_subcontracting(*args)
                    self.assertIn(SUPPLIER_ADDRESS, details.values())

                # reads suppliers, but not their addresses
                with self.set_user(self.stock_user):
                    self.assertTrue(frappe.has_permission("Supplier", "read", doc=SUPPLIER))
                    self.assertRaises(frappe.PermissionError, get_party_details_for_subcontracting, *args)

                # reads addresses, but only another supplier
                with self.set_user(self.restricted_user):
                    self.assertTrue(frappe.has_permission("Supplier", "read"))
                    self.assertTrue(frappe.has_permission("Address", "read", doc=SUPPLIER_ADDRESS))
                    self.assertRaises(frappe.PermissionError, get_party_details_for_subcontracting, *args)

    def test_company_address_needs_no_address_permission(self):
        party_details = json.dumps(
            {
                "purpose": "Material Transfer",
                "bill_from_address": COMPANY_ADDRESS,
                "bill_to_address": COMPANY_ADDRESS,
                "bill_to_gstin": COMPANY_GSTIN,
            }
        )
        with self.set_user(self.stock_user):
            self.assertFalse(frappe.has_permission("Address", "read", doc=COMPANY_ADDRESS))

            details = get_gst_details(party_details, "Stock Entry", COMPANY)
            self.assertEqual(details.place_of_supply, "24-Gujarat")

    def test_foreign_company_needs_no_permission(self):
        party_details = json.dumps({"customer": CUSTOMER, "customer_address": ADDRESS})
        with self.set_user(self.stock_user):
            details = get_gst_details(party_details, "Delivery Note", "_Test Foreign Company")

        self.assertEqual(details, {})

    def test_server_code_can_skip_the_permission_check(self):
        with self.set_user(self.purchase_user):
            self.assertRaises(
                frappe.PermissionError,
                get_gst_details,
                json.dumps({"customer": CUSTOMER}),
                "Sales Order",
                COMPANY,
            )

            # ERPNext fetches the party with ignore_permissions, and gets the GST details through a hook
            details = _get_party_details(
                CUSTOMER,
                party_type="Customer",
                company=COMPANY,
                doctype="Sales Order",
                ignore_permissions=True,
            )

        self.assertEqual(details.place_of_supply, "24-Gujarat")
