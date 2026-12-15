from unittest.mock import patch

import frappe
<<<<<<< HEAD
from frappe.tests.utils import FrappeTestCase
=======
from frappe.tests import IntegrationTestCase, change_settings
>>>>>>> d1d40d0 (perf: fetch GSTIN info only when party GSTIN or GST category changes)


class TestUtils(FrappeTestCase):
    def test_validate_new_party(self):
        party = frappe.new_doc("Customer", customer_name="Resilient Tech", gstin="24AUTPV8831F1ZZ")
        party.save()

        self.assertEqual(party.gst_category, "Registered Regular")

    @change_settings(
        "GST Settings",
        {"enable_api": 1, "api_secret": "test", "sandbox_mode": 0, "autofill_party_info": 1},
    )
    @patch("india_compliance.gst_india.utils.gstin_info.PublicAPI")
    def test_gstin_info_fetched_only_when_gstin_or_category_changes(self, public_api):
        """A party re-save without a GSTIN or GST Category change must not call the GSTIN API again."""
        get_gstin_info = public_api.return_value.get_gstin_info
        get_gstin_info.return_value = frappe._dict(gstin="24AUTPV8831F1ZZ", dty="Composition", sts="Active")

        party = frappe.new_doc(
            "Customer", customer_name="_Test GSTIN Fetch Customer", gstin="24AUTPV8831F1ZZ"
        )
        party.save()
        self.assertEqual(party.gst_category, "Registered Composition")
        self.assertEqual(get_gstin_info.call_count, 1)

        party.customer_details = "Re-saved without a GSTIN change"
        party.save()
        self.assertEqual(party.gst_category, "Registered Composition")
        self.assertEqual(get_gstin_info.call_count, 1)

        get_gstin_info.return_value = frappe._dict(gstin="24AAUPV7468F1ZW", dty="Regular", sts="Active")
        party.gstin = "24AAUPV7468F1ZW"
        party.save()
        self.assertEqual(party.gst_category, "Registered Regular")
        self.assertEqual(get_gstin_info.call_count, 2)

        party.gst_category = "SEZ"
        party.save()
        self.assertEqual(party.gst_category, "Registered Regular")
        self.assertEqual(get_gstin_info.call_count, 3)

    def test_validate_deemed_export_party(self):
        party = frappe.new_doc(
            "Customer",
            customer_name="Resilient Tech",
            gstin="24AUTPV8831F1ZZ",
            gst_category="Deemed Export",
        )
        party.save()

        self.assertEqual(party.gst_category, "Deemed Export")

    def test_validate_new_party_with_tcs(self):
        # Allow TCS GSTIN
        party = frappe.new_doc(
            "Customer",
            customer_name="Flipkart India Private Limited",
            gstin="29AABCF8078M1C8",
        )

        party.insert()

    def test_validate_oidar_party(self):
        party = frappe.new_doc(
            "Supplier",
            supplier_name="Google Asia Pacific Pte Ltd",
            country="Singapore",
            gstin="9917SGP29001OST",
        )
        party.insert()

        self.assertEqual(party.gst_category, "Overseas")
        self.assertEqual(party.pan, "")

    def test_oidar_gstin_on_address_does_not_set_pan(self):
        party = frappe.new_doc(
            "Supplier",
            supplier_name="_Test OIDAR Backfill Supplier",
            supplier_type="Company",
        )
        party.insert()
        self.assertEqual(party.gst_category, "Unregistered")

        frappe.get_doc(
            {
                "doctype": "Address",
                "address_title": "_Test OIDAR Backfill",
                "address_type": "Billing",
                "address_line1": "70 Pasir Panjang Road",
                "city": "Singapore",
                "country": "Singapore",
                "gstin": "9917SGP29001OST",
                "gst_category": "Overseas",
                "links": [{"link_doctype": "Supplier", "link_name": party.name}],
            }
        ).insert()

        party.reload()
        self.assertEqual(party.gstin, "9917SGP29001OST")
        self.assertEqual(party.gst_category, "Overseas")
        self.assertEqual(party.pan, "")
