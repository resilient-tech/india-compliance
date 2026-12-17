import frappe
from playwright.sync_api import expect

from ui_tests.base import UITest
from ui_tests.pages.quick_entry_page import QuickEntryPage
from ui_tests.utils.transaction import verify_autofilled_values

CUSTOMER = "_Test Quick Entry Customer"
# made up, with a valid check digit; the 4th letter of its PAN, C, marks a company
GSTIN = "24AAJCQ5826E1ZF"
EMAIL = "accounts@example.com"
ADDRESS = {"address_line1": "12 Ring Road", "city": "Ahmedabad", "_pincode": "380001"}


class TestCustomerQuickEntry(UITest):
    def test_new_customer_saves_its_gstin_address_and_contact(self):
        invoice = self.open_form("Sales Invoice")
        quick_entry = QuickEntryPage(self.page, "Customer").open_from_link("customer", CUSTOMER)

        # autofill
        quick_entry.fill_fields({"_gstin": GSTIN})
        # sandbox mode skips the portal, so these come from the GSTIN itself
        expect(quick_entry.field("customer_type")).to_have_value("Company")
        expect(quick_entry.field("gst_category")).to_have_value("Registered Regular")
        expect(quick_entry.field("state")).to_have_value("Gujarat")

        # save
        quick_entry.fill_fields({"_email_id": EMAIL, **ADDRESS})
        customer = quick_entry.save()

        # saved
        saved = frappe.db.get_value(
            "Customer", customer, ["gstin", "gst_category", "customer_type"], as_dict=True
        )
        assert saved == {"gstin": GSTIN, "gst_category": "Registered Regular", "customer_type": "Company"}

        address = get_linked("Address", customer, ["gstin", "state", "pincode"])
        assert address == [{"gstin": GSTIN, "state": "Gujarat", "pincode": ADDRESS["_pincode"]}]

        contact = get_linked("Contact", customer, ["email_id"])
        assert contact == [{"email_id": EMAIL}]

        # invoice
        verify_autofilled_values(invoice, {"customer": customer, "billing_address_gstin": GSTIN})

    @classmethod
    def teardown_class(cls):
        # quick entry saves through frappe.client.save, which UITest does not record
        for customer in frappe.get_all("Customer", {"customer_name": CUSTOMER}, pluck="name"):
            for doctype in ("Contact", "Address"):
                for linked in get_linked(doctype, customer, ["name"]):
                    frappe.delete_doc(
                        doctype, linked.name, force=True, ignore_permissions=True, delete_permanently=True
                    )

            frappe.delete_doc(
                "Customer", customer, force=True, ignore_permissions=True, delete_permanently=True
            )

        frappe.db.commit()  # nosemgrep
        super().teardown_class()


def get_linked(doctype: str, customer: str, fields: list[str]) -> list[dict]:
    return frappe.get_all(
        doctype,
        filters=[
            ["Dynamic Link", "link_doctype", "=", "Customer"],
            ["Dynamic Link", "link_name", "=", customer],
        ],
        fields=fields,
    )
