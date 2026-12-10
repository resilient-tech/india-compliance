import frappe
from frappe.tests import IntegrationTestCase

COMPANY = "_Test Indian Registered Company"


class TestBankAccountIFSCCode(IntegrationTestCase):
    def make_bank_account(self, **kwargs):
        bank = frappe.get_doc(
            {"doctype": "Bank", "bank_name": f"Test Bank {frappe.generate_hash(length=6)}"}
        ).insert(ignore_permissions=True)
        self.addCleanup(frappe.delete_doc, "Bank", bank.name, ignore_permissions=True)

        doc = frappe.get_doc(
            {
                "doctype": "Bank Account",
                "bank": bank.name,
                "account_name": "Test Account",
                "account_no": frappe.generate_hash(length=9),
                "company": COMPANY,
                **kwargs,
            }
        )
        self.addCleanup(
            lambda: (
                doc.delete(ignore_permissions=True) if frappe.db.exists("Bank Account", doc.name) else None
            )
        )
        return doc

    def test_valid_ifsc_is_normalized(self):
        doc = self.make_bank_account(ifsc_code=" sbin0123456 ")
        doc.insert(ignore_permissions=True)
        self.assertEqual(doc.ifsc_code, "SBIN0123456")

    def test_invalid_ifsc_is_rejected(self):
        doc = self.make_bank_account(ifsc_code="SBIN1234567")
        self.assertRaisesRegex(
            frappe.ValidationError,
            "IFSC Code.*is invalid",
            doc.insert,
        )

    def test_party_account_ifsc_is_validated_without_company(self):
        # Supplier/customer bank accounts have no company; their IFSC must still validate
        invalid = self.make_bank_account(
            company=None, party_type="Supplier", party="_Test Registered Supplier", ifsc_code="SBIN1234567"
        )
        self.assertRaisesRegex(frappe.ValidationError, "IFSC Code.*is invalid", invalid.insert)

        valid = self.make_bank_account(
            company=None, party_type="Supplier", party="_Test Registered Supplier", ifsc_code=" sbin0123456 "
        )
        valid.insert(ignore_permissions=True)
        self.assertEqual(valid.ifsc_code, "SBIN0123456")

    def test_empty_ifsc_is_allowed(self):
        doc = self.make_bank_account()
        doc.insert(ignore_permissions=True)
        self.assertFalse(doc.ifsc_code)
