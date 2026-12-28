# Copyright (c) 2023, Resilient Tech and Contributors
# See license.txt
import frappe
import responses
from frappe.tests import IntegrationTestCase, change_settings
from responses import matchers

from india_compliance.gst_india.doctype.gstin.gstin import (
    create_or_update_gstin_status,
    validate_gst_transporter_id,
)

TEST_GSTIN = "24AANFA2641L1ZK"

TRANSPORTER_ID_API_RESPONSE = {
    "success": True,
    "message": "Transporter details are fetched successfully",
    "result": {
        "transin": TEST_GSTIN,
        "tradeName": "_Test Transporter ID Comapany",
        "legalName": "_Test Transporter ID Comapany",
        "address1": "address 1",
        "address2": "address 2",
        "stateCode": "24",
        "pinCode": "390020",
    },
}


class TestGSTIN(IntegrationTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()

    @responses.activate
    @change_settings("GST Settings", {"validate_gstin_status": 1, "sandbox_mode": 0})
    def test_validate_gst_transporter_id(self):
        self.mock_get_transporter_details_response()

        validate_gst_transporter_id(TEST_GSTIN)

    @responses.activate
    @change_settings("GST Settings", {"sandbox_mode": 0})
    def test_is_blocked_changes_only_when_api_sends_it(self):
        gstin = "24AAUPV7468F1ZW"

        def update_from_e_invoice_api(block_status):
            return create_or_update_gstin_status(
                response=frappe._dict(gstin=gstin, status="ACT", is_blocked=block_status)
            )

        def assert_is_blocked(is_blocked):
            self.assertEqual(is_blocked, frappe.db.get_value("GSTIN", gstin, "is_blocked"))

        # public API
        responses.add(
            responses.GET,
            "https://asp.resilient.tech/commonapi/search",
            json={"success": True, "result": {"gstin": gstin, "sts": "Active", "rgdt": "01/07/2017"}},
            match=[matchers.query_param_matcher({"action": "TP", "gstin": gstin})],
            status=200,
        )

        for block_status, is_blocked in (("B", 1), ("U", 0)):
            gstin_doc = update_from_e_invoice_api(block_status)
            assert_is_blocked(is_blocked)

            gstin_doc.update_gstin_status()
            assert_is_blocked(is_blocked)

        # blank block status
        update_from_e_invoice_api("B")
        update_from_e_invoice_api(None)
        assert_is_blocked(1)

    def mock_get_transporter_details_response(self):
        url = "https://asp.resilient.tech/ewb/Master/GetTransporterDetails"

        responses.add(
            responses.GET,
            url,
            json=TRANSPORTER_ID_API_RESPONSE,
            match=[matchers.query_param_matcher({"trn_no": TEST_GSTIN})],
            status=200,
        )
