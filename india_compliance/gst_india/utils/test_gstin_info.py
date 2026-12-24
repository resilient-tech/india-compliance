import datetime
import unittest
from unittest.mock import Mock, patch

import frappe
import responses
from frappe.tests.utils import FrappeTestCase, change_settings
from responses import matchers

from india_compliance.gst_india.api_classes.api_url import API_URL, API_URL_CACHE_KEY, forget_api_url
from india_compliance.gst_india.api_classes.public import PublicAPI
from india_compliance.gst_india.utils.gstin_info import (
    get_fy,
    get_gstin_info,
    get_gstr_1_return_status,
    update_gstr_returns_info,
)


class TestGstinInfo(unittest.TestCase):
    MOCK_GSTIN_INFO = frappe._dict(
        {
            "gstin": "24AAUPV7468F1ZW",
            "legal_name": "NALIN VORA",
            "trade_name": "SHALIBHADRA METAL CORPORATION",
            "status": "Active",
            "taxpayer_type": "Regular",
            "business_type": "Proprietorship",
            "registered_on": "2017-07-01",
            "cancelled_on": None,
            "updated_on": "2018-04-14",
            "address": {
                "building_number": "Plot No. 420",
                "building_name": "National Highway No. 8",
                "floor": None,
                "street": "GIDC",
                "locality": None,
                "landmark": None,
                "location": "Por-Ramangamdi",
                "city": None,
                "district": "Vadodara",
                "state": "Gujarat",
                "pincode": "391243",
            },
            "additional_addresses": [
                {
                    "building_number": "8-A",
                    "building_name": None,
                    "floor": "Saimee society No.2",
                    "street": "Near Panchratna Apartment",
                    "locality": None,
                    "landmark": None,
                    "location": "Subhanpura",
                    "city": "Vadodara",
                    "district": "Vadodara",
                    "state": "Gujarat",
                    "pincode": "390023",
                },
                {
                    "building_number": "Plot No. 09",
                    "building_name": "SUN INDUSTRIAL PARK",
                    "floor": None,
                    "street": "Kubadthal",
                    "locality": None,
                    "landmark": "Sharda Vidyalaya",
                    "location": "Kubadthal",
                    "city": None,
                    "district": "Ahmedabad",
                    "state": "Gujarat",
                    "pincode": "382430",
                },
                {
                    "building_number": "4430 - Survey No. 43",
                    "building_name": "Gut No 1667",
                    "floor": None,
                    "street": "Opp Saheb Hotel, Highway 66, Kalmath",
                    "locality": "Osargaon, Kankavli",
                    "landmark": "Opp Saheb Hotel, Highway 66",
                    "location": "Osargaon",
                    "city": None,
                    "district": "Sindhudurg",
                    "state": "Maharashtra",
                    "pincode": "416602",
                },
                {
                    "building_number": "Shop No. 4",
                    "building_name": None,
                    "floor": None,
                    "street": "Beside Phonewale and Poojara Telecom Shops, Dilbahar Water Tank to Industrial Jewel Circle",
                    "locality": None,
                    "landmark": "Opp. Victoria Park",
                    "location": "Bhavnagar",
                    "city": None,
                    "district": "Bhavnagar",
                    "state": "Gujarat",
                    "pincode": "364002",
                },
                {
                    "building_number": "1",
                    "building_name": None,
                    "floor": None,
                    "street": "Industrial Estate Road " * 10,
                    "locality": None,
                    "landmark": "Near Textile Market",
                    "location": "Surat",
                    "city": None,
                    "district": "Surat",
                    "state": "Gujarat",
                    "pincode": "395003",
                },
                {
                    "building_number": "12",
                    "building_name": None,
                    "floor": None,
                    "street": "Ganesh Nagar Road",
                    "locality": "Ganesh Nagar",
                    "landmark": "Near Bus Stand",
                    "location": "Gandhidham Industrial Area",
                    "city": None,
                    "district": "Kachchh",
                    "state": "Gujarat",
                    "pincode": "370201",
                },
            ],
        }
    )

    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        cls.gstin = "24AAUPV7468F1ZW"
        cls.mock_public_api_patcher = patch("india_compliance.gst_india.utils.gstin_info.PublicAPI")
        cls.mock_public_api = cls.mock_public_api_patcher.start()

    @classmethod
    def tearDownClass(cls):
        cls.mock_public_api_patcher.stop()

    def test_get_gstin_info(self):
        self.mock_public_api.return_value = Mock()
        self.mock_public_api.return_value.get_gstin_info.return_value = self.MOCK_GSTIN_INFO
        gstin_info = get_gstin_info(self.gstin)
        self.assertDictEqual(
            gstin_info,
            {
                "gstin": "24AAUPV7468F1ZW",
                "business_name": "Shalibhadra Metal Corporation",
                "legal_name": "NALIN VORA",
                "trade_name": "SHALIBHADRA METAL CORPORATION",
                "gst_category": "Registered Regular",
                "status": "Active",
                "all_addresses": [
                    {
                        "address_line1": "Plot No. 420, National Highway No. 8",
                        "address_line2": "GIDC, Por-Ramangamdi",
                        "city": "Vadodara",
                        "state": "Gujarat",
                        "pincode": "391243",
                        "country": "India",
                    },
                    {
                        "address_line1": "8-A, Saimee Society No.2",
                        "address_line2": "Near Panchratna Apartment, Subhanpura",
                        "city": "Vadodara",
                        "state": "Gujarat",
                        "pincode": "390023",
                        "country": "India",
                    },
                    {
                        "address_line1": "Plot No. 09, Sun Industrial Park",
                        "address_line2": "Kubadthal, Sharda Vidyalaya",
                        "city": "Ahmedabad",
                        "state": "Gujarat",
                        "pincode": "382430",
                        "country": "India",
                    },
                    {
                        "address_line1": "4430 - Survey No. 43, Gut No 1667",
                        "address_line2": "Opp Saheb Hotel, Highway 66, Kalmath, Kankavli, Osargaon",
                        "city": "Sindhudurg",
                        "state": "Maharashtra",
                        "pincode": "416602",
                        "country": "India",
                    },
                    {
                        "address_line1": "Shop No. 4",
                        "address_line2": (
                            "Beside Phonewale and Poojara Telecom Shops, Dilbahar Water Tank to Industrial Jewel Circle,"
                            " Opp. Victoria Park"
                        ),
                        "city": "Bhavnagar",
                        "state": "Gujarat",
                        "pincode": "364002",
                        "country": "India",
                    },
                    {
                        "address_line1": "1",
                        "address_line2": ("Industrial Estate Road " * 10).strip(),
                        "city": "Surat",
                        "state": "Gujarat",
                        "pincode": "395003",
                        "country": "India",
                    },
                    {
                        "address_line1": "12, Ganesh Nagar Road",
                        "address_line2": "Near Bus Stand, Ganesh Nagar, Gandhidham Industrial Area",
                        "city": "Kachchh",
                        "state": "Gujarat",
                        "pincode": "370201",
                        "country": "India",
                    },
                ],
                "permanent_address": {
                    "address_line1": "Plot No. 420, National Highway No. 8",
                    "address_line2": "GIDC, Por-Ramangamdi",
                    "city": "Vadodara",
                    "state": "Gujarat",
                    "pincode": "391243",
                    "country": "India",
                },
            },
        )

    def test_business_name_falls_back_to_legal_name(self):
        """Trade name is preferred for Proprietorship / HUF, but may be empty"""
        self.mock_public_api.return_value = Mock()
        self.mock_public_api.return_value.get_gstin_info.return_value = frappe._dict(
            {**self.MOCK_GSTIN_INFO, "trade_name": None}
        )
        gstin_info = get_gstin_info(self.gstin)
        self.assertEqual(gstin_info.business_name, "Nalin Vora")

    def test_march_gstr_1_is_found_in_its_own_financial_year(self):
        """March GSTR-1 shows as Not Filed if looked up in the next financial year"""
        self.assertEqual(get_fy("022026"), "2025-26")
        self.assertEqual(get_fy("032026"), "2025-26")
        self.assertEqual(get_fy("042026"), "2026-27")

        e_filed_lists = {
            "2025-26": [{"return_type": "GSTR1", "return_period": "032026", "status": "Filed"}],
            "2026-27": [{"return_type": "GSTR1", "return_period": "042026", "status": "Filed"}],
        }
        with patch(
            "india_compliance.gst_india.utils.gstin_info.update_gstr_returns_info",
            side_effect=lambda company, gstin, fy: e_filed_lists[fy],
        ):
            status = get_gstr_1_return_status("_Test Indian Registered Company", self.gstin, "032026")

        self.assertEqual(status, "Filed")

    def test_failed_returns_lookup_is_logged_once_per_request(self):
        """A public API failure stopped the 2B download and the IMS period list, once per month."""
        frappe.local.request_cache.clear()
        self.mock_public_api.return_value = Mock()
        self.mock_public_api.return_value.get_returns_info.side_effect = frappe.ValidationError("timed out")

        with patch.dict(frappe.flags, {"in_test": False}):
            self.assertRaises(
                frappe.ValidationError,
                update_gstr_returns_info,
                "_Test Indian Registered Company",
                self.gstin,
                "2025-26",
            )

            for _ in range(2):
                self.assertIsNone(
                    update_gstr_returns_info(
                        "_Test Indian Registered Company", self.gstin, "2025-26", throw=False
                    )
                )

        self.assertEqual(self.mock_public_api.return_value.get_returns_info.call_count, 2)

    def test_tcs_gstin_info(self):
        self.mock_public_api.return_value = Mock()
        self.mock_public_api.return_value.get_gstin_info.return_value = frappe._dict(
            {
                "gstin": "29AABCF8078M1C8",
                "legal_name": "FLIPKART INDIA PRIVATE LIMITED",
                "trade_name": "FLIPKART INDIA PRIVATE LIMITED",
                "status": "Active",
                "taxpayer_type": "Tax Collector (Electronic Commerce Operator)",
                "business_type": "Private Limited Company",
                "registered_on": "2020-06-29",
                "cancelled_on": None,
                "updated_on": None,
                "address": {
                    "building_number": "ALYSSA, BEGONIA AND CLOVER",
                    "building_name": "EMBASSY TECH VILLAGE OUTER RING ROAD",
                    "floor": None,
                    "street": "DEVARABEESANAHALLI VILLAGE VARTHUR HOBLI",
                    "locality": None,
                    "landmark": None,
                    "location": "BENGALURU",
                    "city": None,
                    "district": "Bengaluru Rural",
                    "state": "Karnataka",
                    "pincode": "560103",
                },
                "additional_addresses": [],
            }
        )
        gstin_info = get_gstin_info("29AABCF8078M1C8")
        self.assertDictEqual(
            gstin_info,
            {
                "gstin": "29AABCF8078M1C8",
                "business_name": "Flipkart India Private Limited",
                "legal_name": "FLIPKART INDIA PRIVATE LIMITED",
                "trade_name": "FLIPKART INDIA PRIVATE LIMITED",
                "gst_category": "Tax Collector",
                "status": "Active",
                "all_addresses": [
                    {
                        "address_line1": "Alyssa, Begonia and Clover, Embassy Tech Village Outer Ring Road",
                        "address_line2": "Devarabeesanahalli Village Varthur Hobli, Bengaluru",
                        "city": "Bengaluru Rural",
                        "state": "Karnataka",
                        "pincode": "560103",
                        "country": "India",
                    }
                ],
                "permanent_address": {
                    "address_line1": "Alyssa, Begonia and Clover, Embassy Tech Village Outer Ring Road",
                    "address_line2": "Devarabeesanahalli Village Varthur Hobli, Bengaluru",
                    "city": "Bengaluru Rural",
                    "state": "Karnataka",
                    "pincode": "560103",
                    "country": "India",
                },
            },
        )

    def test_oidar_gstin_info(self):
        self.mock_public_api.return_value = Mock()
        self.mock_public_api.return_value.get_gstin_info.return_value = frappe._dict(
            {
                "gstin": "9917SGP29001OST",
                "legal_name": "GOOGLE ASIA PACIFIC PTE LTD",
                "trade_name": None,
                "status": "Active",
                "taxpayer_type": "Non-Resident Online Services Provider and/or Non-Resident Online Money Gaming Supplier",
                "business_type": "NA",
                "registered_on": "2017-07-01",
                "cancelled_on": None,
                "updated_on": None,
                "address": {
                    "building_number": None,
                    "building_name": None,
                    "floor": None,
                    "street": None,
                    "locality": None,
                    "landmark": None,
                    "location": None,
                    "city": None,
                    "district": None,
                    "state": None,
                    "pincode": None,
                },
                "additional_addresses": [],
            }
        )
        gstin_info = get_gstin_info("9917SGP29001OST")
        self.assertDictEqual(
            gstin_info,
            {
                "gstin": "9917SGP29001OST",
                "business_name": "Google Asia Pacific Pte LTD",
                "legal_name": "GOOGLE ASIA PACIFIC PTE LTD",
                "trade_name": "",
                "gst_category": "Overseas",
                "status": "Active",
            },
        )


class TestGstinInfoRequest(FrappeTestCase):
    GSTIN = "24AUTPV8831F1ZZ"
    URL = f"{API_URL}/gst/gstin/{GSTIN}"

    def setUp(self):
        frappe.cache.set_value(API_URL_CACHE_KEY, API_URL)
        self.addCleanup(forget_api_url)

    @responses.activate
    @change_settings("GST Settings", {"sandbox_mode": 0, "archive_party_info_days": 7})
    def test_saved_response_is_used_again(self):
        responses.get(
            self.URL,
            json={
                "success": True,
                "data": {
                    "gstin": self.GSTIN,
                    "legal_name": "NALIN VORA",
                    "trade_name": None,
                    "status": "Active",
                    "registered_on": "2017-07-01",
                    "cancelled_on": None,
                    "address": {"building_number": "12", "district": "Vadodara", "floor": None},
                    "additional_addresses": [],
                },
            },
        )

        for _ in range(2):
            gstin_info = get_gstin_info(self.GSTIN)
            self.assertEqual(gstin_info.business_name, "Nalin Vora")
            self.assertEqual(gstin_info.permanent_address["address_line1"], "12")

        self.assertEqual(len(responses.calls), 1)
        self.assertEqual(
            frappe.db.get_value("GSTIN", self.GSTIN, "registration_date"), datetime.date(2017, 7, 1)
        )

    @responses.activate
    @change_settings("GST Settings", {"validate_gstin_status": 1, "sandbox_mode": 0})
    def test_invalid_gstin(self):
        responses.get(
            self.URL,
            json={
                "success": False,
                "error": {
                    "type": "not_found",
                    "code": "gstin_not_found",
                    "message": "No taxpayer has this GSTIN.",
                    "source": "upstream",
                },
            },
            status=404,
        )

        gstin_info = get_gstin_info(self.GSTIN)
        self.assertEqual(gstin_info.status, "Invalid")
        self.assertEqual(gstin_info.business_name, "")

    @responses.activate
    @change_settings("GST Settings", {"sandbox_mode": 0})
    def test_filed_returns(self):
        responses.get(
            f"{self.URL}/returns",
            json={
                "success": True,
                "data": [{"return_type": "GSTR1", "period": "2026-03", "status": "Filed"}],
            },
            match=[matchers.query_param_matcher({"financial_year": "2025-26"})],
        )

        filed_returns = PublicAPI().get_returns_info(self.GSTIN, "2025-26")
        self.assertEqual(filed_returns[0].return_period, "032026")
