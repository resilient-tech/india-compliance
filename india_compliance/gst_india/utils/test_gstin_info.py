import unittest
from unittest.mock import Mock, patch

import frappe
import responses
from frappe.tests.utils import FrappeTestCase, change_settings
from responses import matchers

from india_compliance.gst_india.utils.gstin_info import (
    get_fy,
    get_gstin_info,
    get_gstr_1_return_status,
    update_gstr_returns_info,
)


class TestGstinInfo(unittest.TestCase):
    MOCK_GSTIN_INFO = frappe._dict(
        {
            "adadr": [
                {
                    "addr": {
                        "bnm": "",
                        "bno": "8-A",
                        "city": "Vadodara",
                        "dst": "Vadodara",
                        "flno": "Saimee society No.2",
                        "lg": "",
                        "loc": "Subhanpura",
                        "lt": "",
                        "pncd": "390023",
                        "st": "Near Panchratna Apartment",
                        "stcd": "Gujarat",
                    },
                    "ntr": "Office / Sale Office",
                },
                {
                    "addr": {
                        "bnm": "SUN INDUSTRIAL PARK",
                        "bno": "Plot No. 09",
                        "dst": "Ahmedabad",
                        "flno": "",
                        "landMark": "Sharda Vidyalaya",
                        "loc": "Kubadthal",
                        "locality": None,
                        "pncd": "382430",
                        "st": "Kubadthal",
                        "stcd": "Gujarat",
                    },
                    "ntr": "Factory / Manufacturing",
                },
                {
                    "addr": {
                        "bnm": "Gut No 1667",
                        "bno": "4430 - Survey No. 43",
                        "dst": "Sindhudurg",
                        "flno": "",
                        "landMark": "Opp Saheb Hotel, Highway 66",
                        "loc": "Osargaon",
                        "locality": "Osargaon, Kankavli",
                        "pncd": "416602",
                        "st": "Opp Saheb Hotel, Highway 66, Kalmath",
                        "stcd": "Maharashtra",
                    },
                    "ntr": "Warehouse / Depot",
                },
                {
                    "addr": {
                        "bnm": "",
                        "bno": "Shop No. 4",
                        "dst": "Bhavnagar",
                        "flno": "",
                        "landMark": "Opp. Victoria Park",
                        "loc": "Bhavnagar",
                        "locality": "",
                        "pncd": "364002",
                        "st": "Beside Phonewale and Poojara Telecom Shops, Dilbahar Water Tank to Industrial Jewel Circle",
                        "stcd": "Gujarat",
                    },
                    "ntr": "Retail Business",
                },
                {
                    "addr": {
                        "bnm": "",
                        "bno": "1",
                        "dst": "Surat",
                        "flno": "",
                        "landMark": "Near Textile Market",
                        "loc": "Surat",
                        "locality": "",
                        "pncd": "395003",
                        "st": "Industrial Estate Road " * 10,
                        "stcd": "Gujarat",
                    },
                    "ntr": "Warehouse / Depot",
                },
                {
                    "addr": {
                        "bnm": "",
                        "bno": "12",
                        "dst": "Kachchh",
                        "flno": "",
                        "landMark": "Near Bus Stand",
                        "loc": "Gandhidham Industrial Area",
                        "locality": "Ganesh Nagar",
                        "pncd": "370201",
                        "st": "Ganesh Nagar Road",
                        "stcd": "Gujarat",
                    },
                    "ntr": "Office / Sale Office",
                },
            ],
            "ctb": "Proprietorship",
            "ctj": "RANGE-V",
            "ctjCd": "TA0105",
            "cxdt": "",
            "dty": "Regular",
            "gstin": "24AAUPV7468F1ZW",
            "lgnm": "NALIN VORA",
            "lstupdt": "14/04/2018",
            "nba": [
                "Recipient of Goods or Services",
                "Wholesale Business",
                "Factory / Manufacturing",
                "Works Contract",
                "Office / Sale Office",
            ],
            "pradr": {
                "addr": {
                    "bnm": "National Highway No. 8",
                    "bno": "Plot No. 420",
                    "city": "",
                    "dst": "Vadodara",
                    "flno": "",
                    "lg": "",
                    "loc": "Por-Ramangamdi",
                    "lt": "",
                    "pncd": "391243",
                    "st": "GIDC",
                    "stcd": "Gujarat",
                },
                "ntr": (
                    "Recipient of Goods or Services, Wholesale Business, Factory /"
                    " Manufacturing, Works Contract"
                ),
            },
            "rgdt": "01/07/2017",
            "stj": "Ghatak 42 (Vadodara)",
            "stjCd": "GJ042",
            "sts": "Active",
            "tradeNam": "SHALIBHADRA METAL CORPORATION",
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
            {**self.MOCK_GSTIN_INFO, "tradeNam": ""}
        )
        gstin_info = get_gstin_info(self.gstin)
        self.assertEqual(gstin_info.business_name, "Nalin Vora")

    def test_march_gstr_1_is_found_in_its_own_financial_year(self):
        """March GSTR-1 shows as Not Filed if looked up in the next financial year"""
        self.assertEqual(get_fy("022026"), "2025-26")
        self.assertEqual(get_fy("032026"), "2025-26")
        self.assertEqual(get_fy("042026"), "2026-27")

        e_filed_lists = {
            "2025-26": [{"rtntype": "GSTR1", "ret_prd": "032026", "status": "Filed"}],
            "2026-27": [{"rtntype": "GSTR1", "ret_prd": "042026", "status": "Filed"}],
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
                "ntcrbs": "SPO",
                "stjCd": "KA003",
                "lgnm": "FLIPKART INDIA PRIVATE LIMITED",
                "stj": "State - Karnataka,Division - DGSTO-4, Bengaluru, LOCAL GST Office - LGSTO 015 - Bengaluru",
                "dty": "Tax Collector (Electronic Commerce Operator)",
                "cxdt": "",
                "gstin": "29AABCF8078M1C8",
                "lstupdt": "",
                "rgdt": "29/06/2020",
                "ctb": "Private Limited Company",
                "pradr": {
                    "addr": {
                        "bnm": "EMBASSY TECH VILLAGE OUTER RING ROAD",
                        "st": "DEVARABEESANAHALLI VILLAGE VARTHUR HOBLI",
                        "loc": "BENGALURU",
                        "bno": "ALYSSA, BEGONIA AND CLOVER",
                        "dst": "Bengaluru Rural",
                        "lt": "",
                        "locality": "",
                        "pncd": "560103",
                        "landMark": "",
                        "stcd": "Karnataka",
                        "geocodelvl": "",
                        "flno": "",
                        "lg": "",
                    }
                },
                "tradeNam": "FLIPKART INDIA PRIVATE LIMITED",
                "sts": "Active",
                "ctjCd": "YT0802",
                "ctj": "Commissionerate - BENGALURU EAST,Division - EAST DIVISION-8,Range - RANGE-BED8 (Jurisdictional Office)",
                "einvoiceStatus": "No",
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
                "canclDt": "",
                "ctb": "NA",
                "ctj": (
                    "State - CBIC,Zone - BENGALURU,Commissionerate - BENGALURU WEST,"
                    "Division - WEST OIDAR SERVICES,Range - RANGE-BOIDAR (Jurisdictional Office)"
                ),
                "ctjCd": "YU1002",
                "cxdt": "",
                "dty": (
                    "Non-Resident Online Services Provider and/or Non-Resident Online Money Gaming Supplier"
                ),
                "einvoiceStatus": "No",
                "gstin": "9917SGP29001OST",
                "lgnm": "GOOGLE ASIA PACIFIC PTE LTD",
                "lstupdt": "",
                "pradr": None,
                "rgdt": "01/07/2017",
                "rsnCd": "",
                "stj": "NA",
                "stjCd": "NA",
                "sts": "Active",
                "tradeNam": "",
                "typeOfSup": "OIDAR",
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


class TestGstinInvalidInfo(FrappeTestCase):
    @responses.activate
    @change_settings("GST Settings", {"validate_gstin_status": 1, "sandbox_mode": 0})
    def test_invalid_gstin(self):
        gstin = "24AQTPC8950E1ZO"
        url = "https://asp.resilient.tech/commonapi/search"

        responses.add(
            responses.GET,
            url,
            json={
                "errorCode": "FO8000",
                "gstin": "24AQTPC8950E1ZO",
                "message": "No records found",
                "sts": "Invalid",
                "success": False,
            },
            match=[matchers.query_param_matcher({"action": "TP", "gstin": gstin})],
        )

        gstin_info = get_gstin_info(gstin)
        self.assertEqual(gstin_info.status, "Invalid")
        self.assertEqual(gstin_info.business_name, "")
