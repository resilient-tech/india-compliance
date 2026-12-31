import json
import re
from contextlib import contextmanager
from unittest.mock import patch

import frappe
import jwt
import responses
import time_machine
from erpnext.controllers.sales_and_purchase_return import make_return_doc
from frappe.desk.notifications import get_open_count
from frappe.modules.patch_handler import get_patches_from_app
from frappe.tests import IntegrationTestCase, change_settings
from frappe.utils import add_to_date, get_datetime, getdate, now_datetime
from frappe.utils.data import format_date
from responses import matchers

from india_compliance.exceptions import GSPServerError, NotApplicableError
from india_compliance.gst_india.api_classes.api_url import API_URL, OLD_API_URL
from india_compliance.gst_india.api_classes.nic.e_invoice import EInvoiceAPI
from india_compliance.gst_india.constants import SHIP_TO_GSTIN_APPLICABLE_DATE
from india_compliance.gst_india.doctype.gst_settings.gst_settings import update_e_invoice_status
from india_compliance.gst_india.overrides.test_transaction import (
    create_cess_accounts,
    create_refund_transaction,
)
from india_compliance.gst_india.utils import clear_server_down, load_doc
from india_compliance.gst_india.utils.e_invoice import (
    EInvoiceData,
    auto_cancel_e_invoice_e_waybill,
    cancel_e_invoice,
    enqueue_bulk_e_invoice_generation,
    generate_e_invoice,
    handle_duplicate_irn,
    handle_duplicate_irn_using_taxpayer_api,
    mark_e_invoice_as_cancelled,
    mark_e_invoice_as_generated,
    retry_e_invoice_e_waybill_generation,
    validate_e_invoice_applicability,
    validate_if_e_invoice_can_be_cancelled,
)
from india_compliance.gst_india.utils.e_waybill import EWaybillData, generate_e_waybill
from india_compliance.gst_india.utils.test_e_waybill import (
    update_dates_for_test_data as update_dates_for_e_waybill_test_data,
)
from india_compliance.gst_india.utils.tests import (
    _append_taxes,
    append_item,
    create_purchase_invoice,
    create_sales_invoice,
)
from india_compliance.tests.erpnext_test_utils import create_account


class EInvoiceTestMixin:
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        frappe.db.set_single_value(
            "GST Settings",
            {
                "enable_api": 1,
                "enable_e_invoice": 1,
                "auto_generate_e_waybill": 0,
                "auto_generate_e_invoice": 0,
                "enable_e_waybill": 1,
                "fetch_e_waybill_data": 0,
                "attach_e_waybill_print": 0,
                "apply_e_invoice_only_for_selected_companies": 0,
                "enable_retry_einv_ewb_generation": 1,
                "auto_cancel_e_invoice": 0,
                "restrict_cancel_if_e_invoice_final": 0,
            },
        )
        cls.e_invoice_test_data = frappe._dict(
            frappe.get_file_json(
                frappe.get_app_path("india_compliance", "gst_india", "data", "test_e_invoice.json")
            )
        )
        update_dates_for_test_data(cls.e_invoice_test_data)

    def setUp(self):
        super().setUp()
        # server error in one test shouldn't fail fast the next
        clear_server_down("e-Invoice", "e-Waybill")

    def _mock_e_invoice_response(self, data, api="ei/api/invoice"):
        """Mock response for e-Invoice API"""
        url = OLD_API_URL + "/test/" + api

        responses.add(
            responses.POST,
            url,
            body=json.dumps(data.get("response_data")),
            match=[matchers.json_params_matcher(data.get("request_data"))],
            status=200,
        )

        # Mock get e_invoice by IRN response
        data = self.e_invoice_test_data.get("get_e_invoice_by_irn")

        responses.add(
            responses.GET,
            url + "/irn",
            body=json.dumps(data.get("response_data")),
            match=[matchers.query_string_matcher(data.get("request_data"))],
            status=200,
        )


class TestEInvoice(EInvoiceTestMixin, IntegrationTestCase):
    def test_request_data_for_different_shipping_dispatch_address(self):
        test_data = self.e_invoice_test_data.goods_item_with_ewaybill
        si = create_sales_invoice(
            **test_data.get("kwargs"),
            qty=1000,
            do_not_submit=True,
            is_in_state=True,
        )

        self.assertDictEqual(
            test_data.get("request_data"),
            EInvoiceData(si).get_data(),
        )

        si.update(
            {
                "dispatch_address_name": "_Test Indian Registered Company-Shipping",
                "shipping_address_name": "_Test Registered Customer-Billing-1",
            }
        )
        si.save()

        self.assertDictEqual(
            test_data.get("request_data")
            | self.e_invoice_test_data.dispatch_details
            | self.e_invoice_test_data.shipping_details,
            EInvoiceData(si).get_data(),
        )

    @change_settings("GST Settings", {"sandbox_mode": 0})
    def test_e_invoice_ship_to_gstin_outside_sandbox(self):
        """Outside sandbox, an unregistered consignee yields ShipDtls.Gstin == 'URP'
        while the registered buyer keeps its real GSTIN. A differing dispatch address
        adds DispDtls (the e-Waybill transaction-type-4 analog: both dispatch and
        ship-to differ).
        """
        si = create_sales_invoice(
            company_address="_Test Indian Registered Company-Billing",
            dispatch_address_name="_Test Indian Registered Company-Shipping",
            customer="_Test Registered Customer",
            customer_address="_Test Registered Customer-Billing",
            shipping_address_name="_Test Unregistered Consignee-Shipping",
            is_in_state=True,
            do_not_submit=True,
        )

        data = EInvoiceData(si).get_data()

        self.assertNotEqual(data["BuyerDtls"]["Gstin"], "URP")
        self.assertEqual(data["ShipDtls"]["Gstin"], "URP")
        self.assertTrue(data["ShipDtls"]["LglNm"])
        self.assertIn("DispDtls", data)

    @change_settings("GST Settings", {"sandbox_mode": 0})
    def test_e_invoice_for_same_buyer_and_ship_to_gstin(self):
        """Two addresses of the same party is a regular transaction, since Ship To
        GSTIN can't be the same as Buyer GSTIN. ERROR CODE: 2323"""
        si = create_sales_invoice(
            company_address="_Test Indian Registered Company-Billing",
            customer="_Test Registered Customer",
            customer_address="_Test Registered Customer-Billing",
            # different address, same GSTIN as the billing address
            shipping_address_name="_Test Registered Customer Warehouse-Shipping",
            is_in_state=True,
            do_not_submit=True,
        )

        # before rollout -> reported as-is, so production is unaffected
        with time_machine.travel(
            get_datetime(add_to_date(SHIP_TO_GSTIN_APPLICABLE_DATE, days=-1)), tick=True
        ):
            self.assertIn("ShipDtls", EInvoiceData(si).get_data())

        # on/after rollout -> omitted, as Ship To GSTIN is mandatory from here
        with time_machine.travel(get_datetime(SHIP_TO_GSTIN_APPLICABLE_DATE), tick=False):
            self.assertNotIn("ShipDtls", EInvoiceData(si).get_data())

    @change_settings("GST Settings", {"enable_overseas_transactions": 1})
    def test_request_data_for_foreign_transactions(self):
        test_data = self.e_invoice_test_data.foreign_transaction
        si = create_sales_invoice(
            **test_data.get("kwargs"),
            qty=1000,
            do_not_submit=True,
        )
        si.update(
            {
                "shipping_bill_number": "1234",
                "shipping_bill_date": frappe.utils.today(),
                "port_code": "INABG1",
            }
        )

        self.assertDictEqual(
            test_data.get("request_data"),
            EInvoiceData(si).get_data(),
        )

        # USD invoice on a USD receivable: amount due still goes in INR
        si = create_sales_invoice(
            **test_data.get("kwargs"),
            currency="USD",
            conversion_rate=100,
            debit_to=create_account(
                account_name="Debtors USD",
                account_type="Receivable",
                parent_account="Accounts Receivable - _TIRC",
                company="_Test Indian Registered Company",
                account_currency="USD",
            ),
            qty=10,
            do_not_submit=True,
        )
        self.assertEqual(si.outstanding_amount, 1000)
        self.assertEqual(EInvoiceData(si).get_data()["PayDtls"]["PaymtDue"], 100000)

    @change_settings("GST Settings", {"sandbox_mode": 1})
    def test_e_invoice_ship_to_gstin_in_sandbox(self):
        """In sandbox (Bill To-Ship To), ShipDtls.Gstin is mandatory:
        - in case GSTIN is not present "URP" is used
        - for registered sanbox's GSTIN is provided, which must differ
          from the buyer GSTIN ('buyer and shipping gstin can't be the same')
        """
        # unregistered shipping address -> ShipDtls stays URP, buyer substituted
        si = create_sales_invoice(
            company_address="_Test Indian Registered Company-Billing",
            customer="_Test Registered Customer",
            customer_address="_Test Registered Customer-Billing",
            shipping_address_name="_Test Unregistered Consignee-Shipping",
            is_in_state=True,
            do_not_submit=True,
        )
        data = EInvoiceData(si).get_data()
        self.assertEqual(data["ShipDtls"]["Gstin"], "URP")
        self.assertEqual(data["BuyerDtls"]["Gstin"], "36AMBPG7773M002")

        # registered consignee -> sandbox GSTIN, distinct from the buyer GSTIN
        si = create_sales_invoice(
            company_address="_Test Indian Registered Company-Billing",
            customer="_Test Registered Customer",
            customer_address="_Test Registered Customer-Billing",
            shipping_address_name="_Test Registered Customer-Billing-1",
            is_in_state=True,
            do_not_submit=True,
        )
        data = EInvoiceData(si).get_data()
        self.assertEqual(data["ShipDtls"]["Gstin"], "02AMBPG7773M002")
        self.assertNotEqual(data["ShipDtls"]["Gstin"], data["BuyerDtls"]["Gstin"])

    @change_settings("Stock Settings", {"enable_serial_and_batch_no_for_item": 1})
    def test_batch_details_in_item_list(self):
        # a batch item blocks switching batch numbers off again: drop it before the setting is restored
        frappe.db.savepoint("batch_details")
        try:
            # setup
            frappe.get_doc(
                doctype="Item",
                item_code="_Test Batch Item",
                item_group="All Item Groups",
                stock_uom="Nos",
                gst_hsn_code="61149090",
                is_stock_item=1,
                has_batch_no=1,
            ).insert()

            with_expiry, without_expiry = (
                frappe.get_doc(
                    doctype="Batch", batch_id=batch_id, item="_Test Batch Item", expiry_date=expiry_date
                )
                .insert()
                .name
                for batch_id, expiry_date in (("_TEST-BATCH-1", "2030-03-31"), ("_TEST-BATCH-2", None))
            )

            si = create_sales_invoice(item_code="_Test Batch Item", is_in_state=True, do_not_save=True)
            si.items[0].batch_no = with_expiry
            si.append(
                "items", dict(si.items[0].as_dict(), name=None, idx=None, qty=2, batch_no=without_expiry)
            )
            si.insert()

            # check
            item_list = EInvoiceData(si).get_data()["ItemList"]
            self.assertEqual(item_list[0]["BchDtls"], {"Nm": with_expiry, "ExpDt": "31/03/2030"})
            self.assertEqual(item_list[1]["BchDtls"], {"Nm": without_expiry})
        finally:
            frappe.db.rollback(save_point="batch_details")

    def test_progressive_item_tax_amount(self):
        test_data = self.e_invoice_test_data.goods_item_with_ewaybill
        create_cess_accounts()

        si = create_sales_invoice(
            **test_data.get("kwargs"),
            item_tax_template="GST 12% - _TIRC",
            rate=7.6,
            is_in_state=True,
            do_not_submit=True,
        )

        append_item(
            si,
            frappe._dict(rate=7.6, item_tax_template="GST 12% - _TIRC", uom="Nos"),
        )
        _append_taxes(si, "Cess", rate=3)
        _append_taxes(si, "Cess Non Advol", charge_type="On Item Quantity", rate=0.2)
        si.save()
        si.submit()

        e_invoice_data = EInvoiceData(si)
        e_invoice_data.get_data()

        self.assertListEqual(
            e_invoice_data.item_list,
            [
                {
                    "SlNo": "1",
                    "PrdDesc": "Test Trading Goods 1",
                    "IsServc": "N",
                    "HsnCd": "61149090",
                    "Barcde": None,
                    "Unit": "NOS",
                    "Qty": 1.0,
                    "UnitPrice": 7.6,
                    "TotAmt": 7.6,
                    "Discount": 0,
                    "AssAmt": 7.6,
                    "PrdSlNo": "",
                    "GstRt": 12.0,
                    "IgstAmt": 0,
                    "CgstAmt": 0.46,
                    "SgstAmt": 0.46,
                    "CesRt": 3.0,
                    "CesAmt": 0.23,
                    "CesNonAdvlAmt": 0.2,
                    "OthChrg": 0,
                    "TotItemVal": 8.95,
                    "BchDtls": {"Nm": None, "ExpDt": None},
                },
                {
                    "SlNo": "2",
                    "PrdDesc": "Test Trading Goods 1",
                    "IsServc": "N",
                    "HsnCd": "61149090",
                    "Barcde": None,
                    "Unit": "NOS",
                    "Qty": 1.0,
                    "UnitPrice": 7.6,
                    "TotAmt": 7.6,
                    "Discount": 0,
                    "AssAmt": 7.6,
                    "PrdSlNo": "",
                    "GstRt": 12.0,
                    "IgstAmt": 0,
                    "CgstAmt": 0.45,
                    "SgstAmt": 0.45,
                    "CesRt": 3.0,
                    "CesAmt": 0.23,
                    "CesNonAdvlAmt": 0.2,
                    "OthChrg": 0,
                    "TotItemVal": 8.93,
                    "BchDtls": {"Nm": None, "ExpDt": None},
                },
            ],
        )

        total_item_wise_cgst = sum(row["CgstAmt"] for row in e_invoice_data.item_list)
        self.assertEqual(
            si.taxes[0].base_tax_amount_after_discount_amount,
            total_item_wise_cgst,
        )

        self.assertEqual(
            EInvoiceData(si).get_data().get("ValDtls").get("CgstVal"),
            total_item_wise_cgst,
        )
        self.assertEqual(0.86, EInvoiceData(si).get_data().get("ValDtls").get("CesVal"))

    @change_settings("Selling Settings", {"allow_multiple_items": 1})
    def test_validate_transaction(self):
        """Validation test for more than 1000 items in sales invoice"""
        si = create_sales_invoice(do_not_submit=True, is_in_state=True)
        item_row = si.get("items")[0]

        for _ in range(0, 1000):
            si.append(
                "items",
                {
                    "item_code": item_row.item_code,
                    "qty": item_row.qty,
                    "rate": item_row.rate,
                },
            )
        si.save()

        frappe.db.set_single_value("GST Settings", "e_invoice_applicable_from", "2021-01-01")

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(e-Invoice can only be generated.*)$"),
            EInvoiceData(si).validate_transaction,
        )

    @responses.activate
    @change_settings("GST Settings", {"use_fallback_for_nic": 1})
    def test_generate_e_invoice_with_cancelled_shipping_gstin_enriched(self):
        """Test error handling for cancelled shipping GSTIN - Enriched API (error 3029)"""

        test_data = self.e_invoice_test_data.get("gstin_error_3029_cancelled")
        si = create_sales_invoice(
            **test_data.get("kwargs"),
            qty=1000,
            is_in_state=True,
        )

        error_response = test_data.get("error_response_enriched")

        responses.add(
            responses.POST,
            OLD_API_URL + "/test/ei/api/invoice",
            json=error_response,
            status=200,
        )

        sync_gstin_response = test_data.get("sync_gstin_response_inactive")

        responses.add(
            responses.GET,
            OLD_API_URL + "/test/ei/api/master/syncgstin",
            match=[matchers.query_param_matcher({"gstin": "29AAACI1195H2ZH"})],
            json=sync_gstin_response,
            status=200,
        )

        with self.assertRaises(frappe.exceptions.ValidationError) as cm:
            generate_e_invoice(si.name)

        self.assertIn("GSTIN -29AAACI1195H2ZH is inactive or cancelled", str(cm.exception))

    @responses.activate
    @change_settings("GST Settings", {"use_fallback_for_nic": 0, "sandbox_mode": 0})
    def test_generate_e_invoice_with_cancelled_shipping_gstin_standard(self):
        """Test error handling for cancelled shipping GSTIN - Standard API (error 3029)"""

        test_data = self.e_invoice_test_data.get("gstin_error_3029_cancelled")
        si = create_sales_invoice(
            **test_data.get("kwargs"),
            qty=1000,
            is_in_state=True,
        )

        error_response = test_data.get("error_response_standard")

        responses.add(
            responses.POST,
            API_URL + "/gst/gov/irp/invoice",
            json=error_response,
            status=200,
        )

        sync_gstin_response = test_data.get("sync_gstin_response_inactive")

        responses.add(
            responses.GET,
            API_URL + "/gst/gov/irp/master/syncgstin",
            match=[matchers.query_param_matcher({"gstin": "29AAACI1195H2ZH"})],
            json=sync_gstin_response,
            status=200,
        )

        frappe.flags.bypass_auth = True
        try:
            with self.assertRaises(frappe.exceptions.ValidationError) as cm:
                generate_e_invoice(si.name)
        finally:
            frappe.flags.bypass_auth = False

        self.assertIn("GSTIN -29AAACI1195H2ZH is inactive or cancelled", str(cm.exception))

    @responses.activate
    def test_generate_e_invoice_with_goods_item(self):
        """Generate test e-Invoice for goods item"""
        frappe.db.set_single_value("GST Settings", {"auto_cancel_e_waybill": 0, "fetch_e_waybill_data": 0})

        test_data = self.e_invoice_test_data.get("goods_item_with_ewaybill")

        si = create_sales_invoice(
            **test_data.get("kwargs"),
            qty=1000,
            is_in_state=True,
        )

        # Assert if request data given in Json
        self.assertDictEqual(test_data.get("request_data"), EInvoiceData(si).get_data())

        # Mock response for generating irn
        self._mock_e_invoice_response(data=test_data)

        generate_e_invoice(si.name)

        # Assert if Integration Request Log generated
        self.assertDocumentEqual(
            {
                "output": frappe.as_json(test_data.get("response_data"), indent=4),
            },
            frappe.get_doc(
                "Integration Request",
                {"reference_doctype": "Sales Invoice", "reference_docname": si.name},
            ),
        )

        # Assert if Sales Doc updated
        self.assertDocumentEqual(
            {
                "irn": test_data.get("response_data").get("result").get("Irn"),
                "ewaybill": test_data.get("response_data").get("result").get("EwbNo"),
                "einvoice_status": "Generated",
                "distance": 2467,
            },
            frappe.get_doc("Sales Invoice", si.name),
        )

        self.assertDocumentEqual(
            {"name": test_data.get("response_data").get("result").get("Irn")},
            frappe.get_doc("e-Invoice Log", {"reference_name": si.name}),
        )
        self.assertDocumentEqual(
            {"name": test_data.get("response_data").get("result").get("EwbNo")},
            frappe.get_doc("e-Waybill Log", {"reference_name": si.name}),
        )

        # a form cached while the API was on still asks for the GST log counts
        gst_logs = ["e-Invoice Log", "e-Waybill Log", "Integration Request"]
        with change_settings("GST Settings", {"enable_api": 0}):
            counts = get_open_count("Sales Invoice", si.name, gst_logs)["count"]["external_links_found"]

        self.assertEqual({row["doctype"]: row["count"] for row in counts}, dict.fromkeys(gst_logs, 1))

    @responses.activate
    def test_generate_e_invoice_with_service_item(self):
        """Generate test e-Invoice for Service Item"""
        test_data = self.e_invoice_test_data.get("service_item")
        si = create_sales_invoice(
            **test_data.get("kwargs"),
            is_in_state=True,
        )

        # Assert if request data given in Json
        self.assertDictEqual(test_data.get("request_data"), EInvoiceData(si).get_data())

        # Mock response for generating irn
        self._mock_e_invoice_response(data=test_data)

        generate_e_invoice(si.name)

        # Assert if Integration Request Log generated
        self.assertDocumentEqual(
            {
                "output": frappe.as_json(test_data.get("response_data"), indent=4),
            },
            frappe.get_doc(
                "Integration Request",
                {"reference_doctype": "Sales Invoice", "reference_docname": si.name},
            ),
        )

        # Assert if Sales Doc updated
        self.assertDocumentEqual(
            {
                "irn": test_data.get("response_data").get("result").get("Irn"),
                "einvoice_status": "Generated",
            },
            frappe.get_doc("Sales Invoice", si.name),
        )

        self.assertDocumentEqual(
            {"name": test_data.get("response_data").get("result").get("Irn")},
            frappe.get_doc("e-Invoice Log", {"reference_name": si.name}),
        )

        self.assertFalse(frappe.db.get_value("e-Waybill Log", {"reference_name": si.name}, "name"))

    @change_settings("GST Settings", {"nil_exempt_e_invoice_treatment": "Do Not Generate"})
    def test_do_not_generate_for_nil_only_invoice(self):
        """e-Invoice should be blocked for all-nil/exempt invoices when set to Do Not Generate."""
        test_data = self.e_invoice_test_data.get("nil_exempted_item")
        si = create_sales_invoice(**test_data.get("kwargs"), do_not_submit=True, is_in_state=True)
        si.submit()

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r".*e-Invoice is not applicable for this invoice as all items are non-taxable."),
            validate_e_invoice_applicability,
            si,
        )

    @responses.activate
    @change_settings("GST Settings", {"nil_exempt_e_invoice_treatment": "Generate with Other Charges"})
    def test_generate_e_invoice_with_nil_exempted_item(self):
        """Generate e-Invoice for invoice containing Nil/Exempted items."""
        test_data = self.e_invoice_test_data.get("nil_exempted_item")
        si = create_sales_invoice(**test_data.get("kwargs"), do_not_submit=True, is_in_state=True)

        append_item(
            si,
            frappe._dict(
                rate=10,
                item_tax_template="GST 12% - _TIRC",
                uom="Nos",
                gst_hsn_code="61149090",
                gst_treatment="Taxable",
            ),
        )
        si.save()
        si.submit()

        # Assert if request data given in Json
        self.assertDictEqual(test_data.get("request_data"), EInvoiceData(si).get_data())

        # Mock response for generating irn
        self._mock_e_invoice_response(data=test_data)

        generate_e_invoice(si.name)

        # Assert if Integration Request Log generated
        self.assertDocumentEqual(
            {
                "output": frappe.as_json(test_data.get("response_data"), indent=4),
            },
            frappe.get_doc(
                "Integration Request",
                {"reference_doctype": "Sales Invoice", "reference_docname": si.name},
            ),
        )

        # Assert if Sales Doc updated
        self.assertDocumentEqual(
            {
                "irn": test_data.get("response_data").get("result").get("Irn"),
                "einvoice_status": "Generated",
            },
            frappe.get_doc("Sales Invoice", si.name),
        )

        self.assertDocumentEqual(
            {"name": test_data.get("response_data").get("result").get("Irn")},
            frappe.get_doc("e-Invoice Log", {"reference_name": si.name}),
        )

        self.assertFalse(frappe.db.get_value("e-Waybill Log", {"reference_name": si.name}, "name"))

    @change_settings("GST Settings", {"nil_exempt_e_invoice_treatment": "Generate with Other Charges"})
    def test_request_data_for_nil_only_invoice_with_other_charges(self):
        """Nil-only invoice: nil items in ItemList with AssAmt=0, item-level OthChrg=value."""
        test_data = self.e_invoice_test_data.get("nil_exempted_item")
        si = create_sales_invoice(**test_data.get("kwargs"), do_not_submit=True, is_in_state=True)

        request_data = EInvoiceData(si).get_data()

        self.assertEqual(1, len(request_data["ItemList"]))

        nil_item = request_data["ItemList"][0]
        self.assertEqual(0, nil_item["AssAmt"])
        self.assertEqual(0, nil_item["TotAmt"])
        self.assertEqual(0, nil_item["UnitPrice"])
        self.assertEqual(100, nil_item["OthChrg"])
        self.assertEqual(100, nil_item["TotItemVal"])

        self.assertEqual(0, request_data["ValDtls"]["AssVal"])
        self.assertEqual(0, request_data["ValDtls"]["OthChrg"])
        self.assertEqual(100, request_data["ValDtls"]["TotInvVal"])

    @change_settings("GST Settings", {"nil_exempt_e_invoice_treatment": "Generate with Taxable Values"})
    def test_request_data_for_nil_only_invoice_with_taxable_values(self):
        """Nil-only invoice: taxable values reported in item fields when setting is enabled; AssVal = total."""
        test_data = self.e_invoice_test_data.get("nil_exempted_item")
        si = create_sales_invoice(**test_data.get("kwargs"), do_not_submit=True, is_in_state=True)

        request_data = EInvoiceData(si).get_data()

        self.assertEqual(1, len(request_data["ItemList"]))

        nil_item = request_data["ItemList"][0]
        self.assertEqual(100, nil_item["AssAmt"])
        self.assertEqual(100, nil_item["TotAmt"])
        self.assertEqual(100, nil_item["UnitPrice"])
        self.assertEqual(0, nil_item["OthChrg"])
        self.assertEqual(100, nil_item["TotItemVal"])

        self.assertEqual(100, request_data["ValDtls"]["AssVal"])
        self.assertEqual(0, request_data["ValDtls"]["OthChrg"])
        self.assertEqual(100, request_data["ValDtls"]["TotInvVal"])

    @change_settings("GST Settings", {"nil_exempt_e_invoice_treatment": "Do Not Generate"})
    def test_request_data_for_mixed_invoice_with_do_not_generate(self):
        """Mixed invoice with Do Not Generate: nil items reported as item-level OthChrg (same as Generate with Other Charges); validation only blocks an all-nil invoice."""
        test_data = self.e_invoice_test_data.get("nil_exempted_item")
        si = create_sales_invoice(**test_data.get("kwargs"), do_not_submit=True, is_in_state=True)

        append_item(
            si,
            frappe._dict(
                rate=10,
                item_tax_template="GST 12% - _TIRC",
                uom="Nos",
                gst_hsn_code="61149090",
                gst_treatment="Taxable",
            ),
        )
        si.save()

        request_data = EInvoiceData(si).get_data()

        self.assertEqual(2, len(request_data["ItemList"]))

        nil_item = next(item for item in request_data["ItemList"] if item["GstRt"] == 0)
        taxable_item = next(item for item in request_data["ItemList"] if item["GstRt"] == 12.0)

        self.assertEqual(0, nil_item["AssAmt"])
        self.assertEqual(100, nil_item["OthChrg"])
        self.assertEqual(100, nil_item["TotItemVal"])

        self.assertEqual(10, taxable_item["AssAmt"])
        self.assertEqual(0, taxable_item["OthChrg"])
        self.assertEqual(11.2, taxable_item["TotItemVal"])

        self.assertEqual(10, request_data["ValDtls"]["AssVal"])

    @change_settings("GST Settings", {"nil_exempt_e_invoice_treatment": "Generate with Other Charges"})
    def test_request_data_with_nil_exempted_item_as_other_charges(self):
        """Mixed invoice with Generate with Other Charges: nil items in ItemList with item-level OthChrg."""
        test_data = self.e_invoice_test_data.get("nil_exempted_item")
        si = create_sales_invoice(**test_data.get("kwargs"), do_not_submit=True, is_in_state=True)

        append_item(
            si,
            frappe._dict(
                rate=10,
                item_tax_template="GST 12% - _TIRC",
                uom="Nos",
                gst_hsn_code="61149090",
                gst_treatment="Taxable",
            ),
        )
        si.save()

        request_data = EInvoiceData(si).get_data()

        self.assertEqual(2, len(request_data["ItemList"]))

        nil_item = next(item for item in request_data["ItemList"] if item["GstRt"] == 0)
        taxable_item = next(item for item in request_data["ItemList"] if item["GstRt"] == 12.0)

        self.assertEqual(0, nil_item["AssAmt"])
        self.assertEqual(0, nil_item["TotAmt"])
        self.assertEqual(0, nil_item["UnitPrice"])
        self.assertEqual(100, nil_item["OthChrg"])
        self.assertEqual(100, nil_item["TotItemVal"])

        self.assertEqual(10, taxable_item["AssAmt"])
        self.assertEqual(10, taxable_item["TotAmt"])
        self.assertEqual(10, taxable_item["UnitPrice"])
        self.assertEqual(0, taxable_item["OthChrg"])
        self.assertEqual(11.2, taxable_item["TotItemVal"])

        self.assertEqual(10, request_data["ValDtls"]["AssVal"])
        self.assertEqual(0, request_data["ValDtls"]["OthChrg"])
        self.assertEqual(111, request_data["ValDtls"]["TotInvVal"])

    @change_settings("GST Settings", {"nil_exempt_e_invoice_treatment": "Generate with Taxable Values"})
    def test_request_data_with_nil_exempted_item_as_line_item(self):
        """Nil/Exempted item should be reported with taxable values when setting is enabled."""
        test_data = self.e_invoice_test_data.get("nil_exempted_item")
        si = create_sales_invoice(**test_data.get("kwargs"), do_not_submit=True, is_in_state=True)

        append_item(
            si,
            frappe._dict(
                rate=10.04,
                item_tax_template="GST 12% - _TIRC",
                uom="Nos",
                gst_hsn_code="61149090",
                gst_treatment="Taxable",
            ),
        )
        si.save()

        request_data = EInvoiceData(si).get_data()

        self.assertEqual(2, len(request_data["ItemList"]))

        nil_item = next(item for item in request_data["ItemList"] if item["GstRt"] == 0)
        taxable_item = next(item for item in request_data["ItemList"] if item["GstRt"] == 12.0)

        self.assertEqual(100, nil_item["AssAmt"])
        self.assertEqual(100, nil_item["TotAmt"])
        self.assertEqual(100, nil_item["UnitPrice"])
        self.assertEqual(0, nil_item["GstRt"])
        self.assertEqual(0, nil_item["IgstAmt"])
        self.assertEqual(0, nil_item["CgstAmt"])
        self.assertEqual(0, nil_item["SgstAmt"])
        self.assertEqual(0, nil_item["OthChrg"])
        self.assertEqual(100, nil_item["TotItemVal"])

        self.assertEqual(10.04, taxable_item["AssAmt"])
        self.assertEqual(10.04, taxable_item["TotAmt"])
        self.assertEqual(10.04, taxable_item["UnitPrice"])
        self.assertEqual(12.0, taxable_item["GstRt"])
        self.assertEqual(0.6, taxable_item["CgstAmt"])
        self.assertEqual(0.6, taxable_item["SgstAmt"])
        self.assertEqual(11.24, taxable_item["TotItemVal"])

        self.assertEqual(110.04, request_data["ValDtls"]["AssVal"])
        self.assertEqual(0, request_data["ValDtls"]["OthChrg"])
        self.assertEqual(111, request_data["ValDtls"]["TotInvVal"])

    @responses.activate
    def test_credit_note_e_invoice_with_goods_item(self):
        """Generate test e-Invoice for returned Sales Invoices"""
        test_data = self.e_invoice_test_data.get("return_invoice")

        si = create_sales_invoice(
            item_tax_template="GST 12% - _TIRC",
            rate=7.6,
            is_in_state=True,
            do_not_submit=True,
            company_address="_Test Indian Registered Company-Billing",
        )

        append_item(
            si,
            frappe._dict(rate=7.6, item_tax_template="GST 12% - _TIRC", uom="Nos"),
        )
        si.save()
        si.submit()

        for data in test_data.get("request_data").get("RefDtls").get("PrecDocDtls"):
            data.update(
                {
                    "InvDt": format_date(si.posting_date, "dd/mm/yyyy"),
                    "InvNo": si.name,
                }
            )

        credit_note = make_return_doc("Sales Invoice", si.name)
        credit_note.save()
        credit_note.submit()

        # Assert if request data given in Json
        self.assertDictEqual(
            test_data.get("request_data"),
            EInvoiceData(frappe.get_doc("Sales Invoice", credit_note.name)).get_data(),
        )

        # Mock response for generating irn
        self._mock_e_invoice_response(data=test_data)

        generate_e_invoice(credit_note.name)

        # Assert if Integration Request Log generated
        self.assertDocumentEqual(
            {
                "output": frappe.as_json(test_data.get("response_data"), indent=4),
            },
            frappe.get_doc(
                "Integration Request",
                {
                    "reference_doctype": "Sales Invoice",
                    "reference_docname": credit_note.name,
                },
            ),
        )

        # Assert if Sales Doc updated
        self.assertDocumentEqual(
            {
                "irn": test_data.get("response_data").get("result").get("Irn"),
                "einvoice_status": "Generated",
            },
            frappe.get_doc("Sales Invoice", credit_note.name),
        )

        self.assertDocumentEqual(
            {"name": test_data.get("response_data").get("result").get("Irn")},
            frappe.get_doc("e-Invoice Log", {"reference_name": credit_note.name}),
        )

        self.assertFalse(frappe.db.get_value("e-Waybill Log", {"reference_name": credit_note.name}, "name"))

    @responses.activate
    def test_debit_note_e_invoice_with_goods_item(self):
        """Generate test e-Invoice for debit note with zero quantity"""
        test_data = self.e_invoice_test_data.get("debit_invoice")
        si = create_sales_invoice(
            customer_address=test_data.get("kwargs").get("customer_address"),
            shipping_address_name=test_data.get("kwargs").get("shipping_address_name"),
            company_address=test_data.get("kwargs").get("company_address"),
            is_in_state=True,
        )

        test_data.get("kwargs").update({"return_against": si.name})
        debit_note = create_sales_invoice(
            **test_data.get("kwargs"),
            do_not_submit=True,
            is_in_state=True,
        )

        debit_note.items[0].qty = 0
        debit_note.save()
        debit_note.submit()

        # Assert if request data given in Json
        self.assertDictEqual(test_data.get("request_data"), EInvoiceData(debit_note).get_data())

        # Mock response for generating irn
        self._mock_e_invoice_response(data=test_data)

        generate_e_invoice(debit_note.name)

        # Assert if Integration Request Log generated
        self.assertDocumentEqual(
            {
                "output": frappe.as_json(test_data.get("response_data"), indent=4),
            },
            frappe.get_doc(
                "Integration Request",
                {
                    "reference_doctype": "Sales Invoice",
                    "reference_docname": debit_note.name,
                },
            ),
        )

        # Assert if Sales Doc updated
        self.assertDocumentEqual(
            {
                "irn": test_data.get("response_data").get("result").get("Irn"),
                "einvoice_status": "Generated",
            },
            frappe.get_doc("Sales Invoice", debit_note.name),
        )

        self.assertDocumentEqual(
            {"name": test_data.get("response_data").get("result").get("Irn")},
            frappe.get_doc("e-Invoice Log", {"reference_name": debit_note.name}),
        )

        self.assertFalse(frappe.db.get_value("e-Waybill Log", {"reference_name": debit_note.name}, "name"))

    @responses.activate
    def test_cancel_e_invoice(self):
        """Test for generate and cancel e-Invoice
        - Test function `validate_if_e_invoice_can_be_cancelled`
        """

        test_data = self.e_invoice_test_data.get("goods_item_with_ewaybill")

        si = create_sales_invoice(**test_data.get("kwargs"), qty=1000, is_in_state=True)

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(IRN not found)$"),
            validate_if_e_invoice_can_be_cancelled,
            si,
        )

        test_data.get("response_data").get("result").update({"AckDt": str(now_datetime())})

        # Assert if request data given in Json
        self.assertDictEqual(test_data.get("request_data"), EInvoiceData(si).get_data())

        # Mock response for generating irn
        self._mock_e_invoice_response(data=test_data)

        generate_e_invoice(si.name)

        si_doc = load_doc("Sales Invoice", si.name, "cancel")
        si_doc.get_onload().get("e_invoice_info", {}).update({"acknowledged_on": None})

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(e-Invoice can only be cancelled.*)$"),
            validate_if_e_invoice_can_be_cancelled,
            si_doc,
        )

        cancelled_doc = self._cancel_e_invoice(si.name)

        self.assertDocumentEqual(
            {"einvoice_status": "Cancelled", "irn": ""},
            cancelled_doc,
        )
        self.assertDocumentEqual({"ewaybill": ""}, cancelled_doc)

    @responses.activate
    def test_irn_cancel_failure_after_e_waybill_cancel_is_retryable(self):
        """The e-Waybill is cancelled on the portal first and that is saved for good: if the IRN
        cancel is then rejected, local state matches the portal (e-Waybill gone, IRN active) and the
        IRN cancel can be retried on its own."""
        test_data = self.e_invoice_test_data.get("goods_item_with_ewaybill")
        si = create_sales_invoice(**test_data.get("kwargs"), qty=1000, is_in_state=True)
        test_data.get("response_data").get("result").update({"AckDt": str(now_datetime())})
        self._mock_e_invoice_response(data=test_data)
        generate_e_invoice(si.name)

        values = frappe._dict({"reason": "Data Entry Mistake", "remark": "Data Entry Mistake"})
        doc = load_doc("Sales Invoice", si.name, "cancel")

        cancel_e_waybill = self.e_invoice_test_data.get("cancel_e_waybill")
        cancel_e_waybill.get("response_data").get("result").update({"ewayBillNo": doc.ewaybill})
        self._mock_e_invoice_response(data=cancel_e_waybill, api="ei/api/ewayapi")

        # the portal rejects the IRN cancellation
        with patch.object(
            EInvoiceAPI, "cancel_irn", side_effect=frappe.ValidationError("IRN cancel rejected")
        ):
            self.assertRaises(frappe.ValidationError, cancel_e_invoice, doc.name, values=values)

        doc.reload()
        self.assertEqual(doc.ewaybill, "")  # gone on the portal, gone here
        self.assertEqual(doc.e_waybill_status, "Cancelled")
        self.assertTrue(frappe.db.get_value("e-Waybill Log", {"reference_name": doc.name}, "is_cancelled"))
        self.assertTrue(doc.irn)  # still active, still cancellable

        # retry: only the IRN is left to cancel
        cancel_irn = self.e_invoice_test_data.get("cancel_e_invoice")
        cancel_irn.get("response_data").get("result").update({"Irn": doc.irn})
        self._mock_e_invoice_response(data=cancel_irn, api="ei/api/invoice/cancel")
        cancel_e_invoice(doc.name, values=values)

        doc.reload()
        self.assertDocumentEqual({"einvoice_status": "Cancelled", "irn": ""}, doc)

    @responses.activate
    def test_auto_cancel_e_invoice(self):
        """Test for auto cancel e-Invoice on cancellation of Sales Invoice"""
        frappe.db.set_single_value("GST Settings", "auto_cancel_e_invoice", 1)
        test_data = self.e_invoice_test_data.get("service_item")
        si = create_sales_invoice(
            **test_data.get("kwargs"),
            is_in_state=True,
        )
        test_data.get("response_data").get("result").update({"AckDt": str(add_to_date(days=-2))})
        # Mock response for generating irnFser
        self._mock_e_invoice_response(data=test_data)

        generate_e_invoice(si.name)

        si_doc = load_doc("Sales Invoice", si.name, "cancel")

        # Assert e-Invoice is not cancellable
        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(e-Invoice can only be cancelled.*)$"),
            validate_if_e_invoice_can_be_cancelled,
            si_doc,
        )

        # document sholud be cancelled without any error if e-Invoice is not cancellable
        si_doc.cancel()
        frappe.db.set_single_value("GST Settings", "auto_cancel_e_invoice", 0)

    @responses.activate
    def test_mark_e_invoice_as_cancelled(self):
        """Test for mark e-Invoice as cancelled"""
        frappe.db.set_single_value("GST Settings", {"auto_cancel_e_waybill": 0, "fetch_e_waybill_data": 0})

        test_data = self.e_invoice_test_data.get("goods_item_with_ewaybill")

        si = create_sales_invoice(
            **test_data.get("kwargs"),
            qty=1000,
            is_in_state=True,
        )

        # Mock response for generating irn
        self._mock_e_invoice_response(data=test_data)

        generate_e_invoice(si.name)
        si.reload()
        si.cancel()

        amended = frappe.copy_doc(si)
        amended.update({"amended_from": si.name, "docstatus": 0})
        amended.insert()
        self.assertDocumentEqual(
            {"irn": None, "einvoice_status": None, "ewaybill": None, "e_waybill_status": None}, amended
        )

        amended.submit()
        self.assertEqual(amended.einvoice_status, "Pending")

        cancelled_on = get_datetime("2026-06-05 11:00:00")
        values = frappe._dict(
            {
                "reason": "Others",
                "remark": "Manually deleted from GSTR-1",
                "cancelled_on": str(cancelled_on),
            }
        )

        mark_e_invoice_as_cancelled("Sales Invoice", si.name, values)
        cancelled_doc = frappe.get_doc("Sales Invoice", si.name)

        self.assertDocumentEqual(
            {"einvoice_status": "Manually Cancelled", "irn": ""},
            cancelled_doc,
        )

        self.assertTrue(frappe.get_cached_value("e-Invoice Log", si.irn, "is_cancelled"), 1)
        self.assertEqual(
            frappe.get_cached_value("e-Invoice Log", si.irn, "cancelled_on"),
            cancelled_on,
        )

    def test_mark_e_invoice_as_generated(self):
        """Dates entered by the user should be stored as-is"""
        test_data = self.e_invoice_test_data.get("goods_item_with_ewaybill")

        si = create_sales_invoice(
            **test_data.get("kwargs"),
            qty=1000,
            is_in_state=True,
        )

        # day and month both <= 12 to catch incorrect day-first parsing
        ack_dt = get_datetime("2026-06-05 13:17:16")
        irn = "manual" + frappe.generate_hash(length=58)

        mark_e_invoice_as_generated(
            si.doctype,
            si.name,
            values={
                "irn": irn,
                "ack_no": "172512345678901",
                "ack_dt": str(ack_dt),
            },
        )

        e_invoice_log = frappe.get_doc("e-Invoice Log", irn)
        self.assertEqual(e_invoice_log.acknowledged_on, ack_dt)
        self.assertEqual(e_invoice_log.acknowledgement_number, "172512345678901")
        self.assertEqual(
            frappe.db.get_value("Sales Invoice", si.name, "einvoice_status"),
            "Manually Generated",
        )

    @change_settings("GST Settings", {"nil_exempt_e_invoice_treatment": "Generate with Other Charges"})
    def test_validate_e_invoice_applicability(self):
        """Test if e_invoicing is applicable"""

        si = create_sales_invoice(
            customer="_Test Registered Customer",
            gst_category="Registered Regular",
            do_not_submit=True,
            is_in_state=True,
        )

        same_gstin = create_sales_invoice(customer="_Test Registered Customer", do_not_save=True)
        same_gstin.company_gstin = same_gstin.billing_address_gstin = "24AAQCA8719H1ZC"
        same_gstin.insert()

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(
                r"^(e-Invoice is not applicable for transactions Out of Scope of GST \(Same GSTIN\))$"
            ),
            validate_e_invoice_applicability,
            same_gstin,
        )

        si.update(
            {
                "customer": "_Test Unregistered Customer",
                "gst_category": "Unregistered",
                "billing_address_gstin": "",
            }
        )

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(e-Invoice is not applicable for B2C invoices)$"),
            validate_e_invoice_applicability,
            si,
        )

        si.update(
            {
                "gst_category": "Registered Regular",
                "customer": "_Test Registered Customer",
                "billing_address_gstin": "24AANFA2641L1ZF",
                "irn": "706daeccda0ef6f818da78f3a2a05a1288731057373002289b46c3229289a2e7",
            }
        )

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(e-Invoice has already been generated .*)$"),
            validate_e_invoice_applicability,
            si,
        )

        si.irn = ""

        si.items = []
        append_item(
            si,
            frappe._dict(
                item_code="_Test Nil Rated Item",
                item_name="_Test Nil Rated Item",
                gst_hsn_code="61149090",
                gst_treatment="Nil-Rated",
            ),
        )
        self.assertTrue(validate_e_invoice_applicability(si))

        append_item(
            si,
            frappe._dict(
                rate=10,
                item_tax_template="GST 12% - _TIRC",
                uom="Nos",
                gst_hsn_code="61149090",
                gst_treatment="Taxable",
            ),
        )
        frappe.db.set_single_value("GST Settings", "enable_e_invoice", 0)

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(e-Invoice is not enabled in GST Settings)$"),
            validate_e_invoice_applicability,
            si,
        )

        frappe.db.set_single_value(
            "GST Settings",
            {
                "enable_e_invoice": 1,
                "apply_e_invoice_only_for_selected_companies": 0,
                "e_invoice_applicable_from": "2045-05-18",
            },
        )

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(e-Invoice is not applicable for invoices before.*)$"),
            validate_e_invoice_applicability,
            si,
        )

        gst_settings = frappe.get_cached_doc("GST Settings")
        gst_settings.update(
            {
                "apply_e_invoice_only_for_selected_companies": 1,
                "e_invoice_applicable_companies": [
                    {
                        "company": si.company,
                        "applicable_from": "2045-05-18",
                    },
                ],
            },
        )

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(e-Invoice is not applicable for invoices before.*)$"),
            validate_e_invoice_applicability,
            si,
        )

        si.company = "_Test Foreign Company"

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(e-Invoice is not applicable for company.*)$"),
            validate_e_invoice_applicability,
            si,
        )

        frappe.db.set_single_value(
            "GST Settings",
            {
                "e_invoice_applicable_from": str(get_datetime()),
                "apply_e_invoice_only_for_selected_companies": 0,
            },
        )

        # selected companies: a company not in the list leaves the listed company's invoices alone
        si = create_sales_invoice(customer_address="_Test Registered Customer-Billing", is_in_state=True)
        self.assertEqual(si.einvoice_status, "Pending")

        gst_settings = frappe.get_cached_doc("GST Settings")
        gst_settings.update(
            {
                "apply_e_invoice_only_for_selected_companies": 1,
                "e_invoice_applicable_companies": [{"company": si.company, "applicable_from": "2021-01-01"}],
            }
        )
        update_e_invoice_status()
        self.assertEqual(frappe.db.get_value("Sales Invoice", si.name, "einvoice_status"), "Pending")
        frappe.db.set_single_value("GST Settings", "apply_e_invoice_only_for_selected_companies", 0)

        # an unsupported doctype stops before the document is read
        for method, kwargs in (
            (generate_e_invoice, {}),
            (cancel_e_invoice, {"values": {}}),
            (mark_e_invoice_as_generated, {"values": {}}),
            (mark_e_invoice_as_cancelled, {"values": {}}),
        ):
            self.assertRaisesRegex(
                frappe.ValidationError,
                re.compile(r"^(Delivery Note is not supported for e-Invoice actions)$"),
                method,
                doctype="Delivery Note",
                docname=si.name,
                **kwargs,
            )

    @responses.activate
    @change_settings("GST Settings", {"enable_overseas_transactions": 1})
    def test_invoice_update_after_submit(self):
        frappe.db.set_single_value("GST Settings", {"auto_cancel_e_waybill": 0, "fetch_e_waybill_data": 0})

        test_data = self.e_invoice_test_data.get("goods_item_with_ewaybill")

        si = create_sales_invoice(**test_data.get("kwargs"), qty=1000, is_in_state=True)
        self._mock_e_invoice_response(data=test_data)
        generate_e_invoice(si.name)

        doc = load_doc("Sales Invoice", si.name, "submit")

        doc.group_same_items = True
        doc.save()

        self.assertEqual(
            frappe.parse_json(frappe.message_log[-1]).get("message"),
            "You have already generated e-Waybill/e-Invoice for this document."
            " This could result in mismatch of item details in e-Waybill/e-Invoice with print format.",
        )

        # a party address change re-checks the e-Invoice status, as a save does
        si = create_sales_invoice(is_in_state=True)
        self.assertEqual(si.einvoice_status, "Pending")

        for customer_address, expected_status in (
            ("_Test Unregistered Consignee-Shipping", "Not Applicable"),
            ("_Test Registered Customer-Billing", "Pending"),
        ):
            si.customer_address = customer_address
            si.save()
            self.assertEqual(
                frappe.db.get_value("Sales Invoice", si.name, "einvoice_status"), expected_status
            )

        # a Place of Supply change alone can turn an export into B2C: an overseas customer shipped to in India
        si = create_sales_invoice(
            customer="_Test Foreign Customer-1",
            customer_address="_Test Foreign Customer-1-Billing",
            shipping_address_name="_Test Foreign Customer-1-Shipping",
            place_of_supply="96-Other Countries",
            is_export_with_gst=1,
            is_out_state=True,
        )
        self.assertEqual(si.einvoice_status, "Pending")

        si.place_of_supply = "27-Maharashtra"
        si.save()
        self.assertEqual(frappe.db.get_value("Sales Invoice", si.name, "einvoice_status"), "Not Applicable")

        # the shipping bill often comes after the e-Invoice, so it stays editable
        si = create_sales_invoice(
            customer="_Test Foreign Customer-1",
            customer_address="_Test Foreign Customer-1-Billing",
            shipping_address_name="_Test Foreign Customer-1-Shipping",
            place_of_supply="96-Other Countries",
            is_export_with_gst=1,
            is_out_state=True,
        )
        mark_e_invoice_as_generated(
            si.doctype,
            si.name,
            values={
                "irn": "manual" + frappe.generate_hash(length=58),
                "ack_no": "172512345678902",
                "ack_dt": str(now_datetime()),
            },
        )

        for shipping_bill_number in ("7896542", "7896543"):
            doc = load_doc("Sales Invoice", si.name, "submit")
            doc.update(
                {
                    "port_code": "INNSA1",
                    "shipping_bill_number": shipping_bill_number,
                    "shipping_bill_date": getdate(),
                }
            )
            doc.save()

        self.assertEqual(frappe.db.get_value("Sales Invoice", si.name, "shipping_bill_number"), "7896543")

    @responses.activate
    def test_e_invoice_for_duplicate_irn(self):
        test_data = self.e_invoice_test_data.get("goods_item_with_ewaybill")

        si = create_sales_invoice(
            **test_data.get("kwargs"),
            qty=1000,
            is_in_state=True,
        )

        # Mock response for generating irn
        self._mock_e_invoice_response(data=test_data)
        generate_e_invoice(si.name)

        test_data_with_diff_value = self.e_invoice_test_data.get("duplicate_irn")

        si = create_sales_invoice(
            rate=1400,
            is_in_state=True,
            company_address="_Test Indian Registered Company-Billing",
        )
        self._mock_e_invoice_response(data=test_data_with_diff_value)

        # Assert if Invoice amount has changed
        self.assertRaisesRegex(
            frappe.ValidationError,
            re.compile(r"^(An e-Invoice already exists for Invoice.*)$"),
            generate_e_invoice,
            si.name,
        )

        # a different buyer GSTIN is named by the invoice's own field label
        self.assertRaisesRegex(
            frappe.ValidationError,
            re.compile(
                r".*<li>Billing Address GSTIN \(Previous: <strong>36AMBPG7773M002</strong>\)\.</li>.*"
            ),
            handle_duplicate_irn,
            doc=si,
            irn_data=test_data_with_diff_value["response_data"]["result"][0]["Desc"],
            invoice_data={
                "BuyerDtls": {"Gstin": "24AANFA2641L1ZF"},
                "ValDtls": {"TotInvVal": 1416.0},
            },
        )

    @responses.activate
    @change_settings("GST Settings", {"fetch_e_invoice_details_from_gst_portal": 1})
    def test_old_duplicate_irn_asks_for_gst_portal(self):
        si = self._create_invoice_for_duplicate_irn()
        test_data = self.e_invoice_test_data.get("duplicate_irn")
        irn_data = test_data["response_data"]["result"][0]["Desc"]

        responses.add(
            responses.POST,
            OLD_API_URL + "/test/ei/api/invoice",
            json=test_data["response_data"],
        )
        responses.add(
            responses.GET,
            OLD_API_URL + "/test/ei/api/invoice/irn",
            json={"success": False, "message": "2283 : IRN details cannot be provided"},
        )

        response = generate_e_invoice(si.name)

        self.assertEqual(response.error_code, "2283")
        self.assertEqual(response.irn_data, irn_data)
        self.assertEqual((response.doctype, response.docname), (si.doctype, si.name))
        self.assertFalse(frappe.db.get_value("Sales Invoice", si.name, "irn"))

    def test_duplicate_irn_from_gst_portal(self):
        si = self._create_invoice_for_duplicate_irn()
        invoice_data = EInvoiceData(si).get_data()
        irn_data = {"Irn": "a" * 64, "AckNo": "1", "AckDt": "2023-10-02 16:26:00"}

        # portal has no details
        self._assert_portal_details_refused(si, irn_data, None, "e-Invoice generation failed")

        # details of another document
        for section, key, value in (
            ("SellerDtls", "Gstin", "24AANFA2641L1ZF"),
            ("DocDtls", "Typ", "CRN"),
            ("DocDtls", "No", "another-no"),
        ):
            other_data = {**invoice_data, section: {**invoice_data[section], key: value}}
            self._assert_portal_details_refused(si, irn_data, other_data, "is not for Sales Invoice")

        # invoice changed after its e-Invoice was generated
        other_data = {**invoice_data, "ValDtls": {**invoice_data["ValDtls"], "TotInvVal": 1}}
        self._assert_portal_details_refused(si, irn_data, other_data, "An e-Invoice already exists")

        # same document: values come from the portal
        with self._mock_gst_portal(invoice_data, irn="b" * 64):
            handle_duplicate_irn_using_taxpayer_api(json.dumps(irn_data), si.name)

        si.reload()
        self.assertEqual((si.irn, si.einvoice_status), ("b" * 64, "Generated"))
        self.assertEqual(
            frappe.db.get_value("e-Invoice Log", si.irn, "acknowledgement_number"), "232210036743849"
        )

        # already generated
        with self._mock_gst_portal(invoice_data, irn="c" * 64):
            self.assertRaisesRegex(
                frappe.ValidationError,
                "already been generated",
                handle_duplicate_irn_using_taxpayer_api,
                irn_data,
                si.name,
            )

    def _create_invoice_for_duplicate_irn(self):
        return create_sales_invoice(
            rate=1400,
            is_in_state=True,
            company_address="_Test Indian Registered Company-Billing",
        )

    @contextmanager
    def _mock_gst_portal(self, invoice_data, irn):
        response = {"error_type": "no_docs_found", "error": {"error_cd": "EINV30107"}}
        if invoice_data:
            response = {
                "data": {
                    "Irn": irn,
                    "AckNo": "232210036743849",
                    "AckDt": "2023-10-02 16:26:00",
                    "SignedInvoice": jwt.encode({"data": json.dumps(invoice_data)}, "test" * 8),
                }
            }

        with patch("india_compliance.gst_india.utils.e_invoice.TaxpayerEInvoiceAPI") as api:
            api.return_value.sandbox_mode = False
            api.return_value.get_irn_details.return_value = frappe._dict(response)
            yield

    def _assert_portal_details_refused(self, si, irn_data, invoice_data, message):
        with self._mock_gst_portal(invoice_data, irn=irn_data["Irn"]):
            self.assertRaisesRegex(
                frappe.ValidationError, message, handle_duplicate_irn_using_taxpayer_api, irn_data, si.name
            )

        self.assertFalse(frappe.db.get_value("Sales Invoice", si.name, "irn"))

    @responses.activate
    def test_failed_e_invoice_generation(self):
        """Test error handling when e-Invoice generation fails (empty IRN)"""
        test_data = self.e_invoice_test_data.get("failed_e_invoice_generation")

        si = create_sales_invoice(
            rate=1000,
            is_in_state=True,
            company_address="_Test Indian Registered Company-Billing",
        )

        # Mock response for failed e-Invoice generation
        self._mock_e_invoice_response(data=test_data)

        # Assert that proper error is thrown when IRN is empty
        self.assertRaisesRegex(
            frappe.ValidationError,
            re.compile(r"^(e-Invoice generation failed)$"),
            generate_e_invoice,
            si.name,
        )

        # Ensure no e-Invoice Log is created
        self.assertFalse(frappe.db.get_value("e-Invoice Log", {"reference_name": si.name}, "name"))

        # Ensure Sales Invoice status is not updated
        si.reload()
        self.assertEqual(si.einvoice_status, "Failed")

        # a settings save that recomputes statuses keeps the failure
        gst_settings = frappe.get_doc("GST Settings")
        e_invoice_applicable_from = gst_settings.e_invoice_applicable_from
        gst_settings.e_invoice_applicable_from = getdate("2021-01-02")
        gst_settings.save()

        self.assertEqual(frappe.db.get_value("Sales Invoice", si.name, "einvoice_status"), "Failed")

        # so does an address change after submit, while the invoice still needs an e-Invoice
        si.customer_address = "_Test Registered Customer Warehouse-Shipping"
        si.save()
        self.assertEqual(frappe.db.get_value("Sales Invoice", si.name, "einvoice_status"), "Failed")

        # once it doesn't, the failure no longer applies
        si.customer_address = "_Test Unregistered Consignee-Shipping"
        si.save()
        self.assertEqual(frappe.db.get_value("Sales Invoice", si.name, "einvoice_status"), "Not Applicable")

        frappe.db.set_single_value("GST Settings", "e_invoice_applicable_from", e_invoice_applicable_from)

    def test_handle_duplicate_irn_response_enriched_api(self):
        """Test handle_duplicate_irn_response method for Enriched API"""
        from india_compliance.gst_india.api_classes.nic.e_invoice import (
            EnrichedEInvoiceAPI,
        )

        # Create API instance without initialization to avoid setup issues
        api = EnrichedEInvoiceAPI.__new__(EnrichedEInvoiceAPI)

        # Test case 1: Result is a list (typical for enriched API duplicate IRN)
        result_list = [
            frappe._dict(
                {
                    "InfCd": "DUPIRN",
                    "Desc": {
                        "Irn": "duplicate_irn_123",
                        "AckDt": "2025-08-20 12:00:00",
                        "AckNo": "123456789",
                    },
                }
            ),
            frappe._dict(
                {
                    "InfCd": "OTHER",
                    "Desc": {"Irn": "other_irn_456", "AckDt": "2025-08-20 13:00:00"},
                }
            ),
        ]

        processed_result = api.handle_duplicate_irn_response(result_list)

        # Should return the first DUPIRN info or first item
        self.assertEqual(processed_result.Desc.get("Irn"), "duplicate_irn_123")
        self.assertEqual(processed_result.InfCd, "DUPIRN")

        # Test case 2: Result is already a dict (normal case)
        result_dict = frappe._dict({"Irn": "normal_irn_789", "AckDt": "2025-08-20 14:00:00"})

        processed_result = api.handle_duplicate_irn_response(result_dict)

        # Should return the same dict
        self.assertEqual(processed_result.Irn, "normal_irn_789")

    def test_handle_duplicate_irn_response_standard_api(self):
        """Test handle_duplicate_irn_response method for Standard API"""
        from india_compliance.gst_india.api_classes.nic.e_invoice import (
            StandardEInvoiceAPI,
        )

        # Create API instance with mock setup to avoid initialization issues
        api = StandardEInvoiceAPI.__new__(StandardEInvoiceAPI)

        # Test case 1: Empty IRN with InfoDtls containing DUPIRN
        result_with_info_dtls = frappe._dict(
            {
                "Irn": "",
                "Status": 0,
                "InfoDtls": [
                    {
                        "InfCd": "DUPIRN",
                        "Desc": {
                            "Irn": "duplicate_irn_123",
                            "AckDt": "2025-08-20 12:00:00",
                            "AckNo": "123456789",
                        },
                    },
                    {
                        "InfCd": "OTHER",
                        "Desc": {
                            "Irn": "other_irn_456",
                            "AckDt": "2025-08-20 13:00:00",
                        },
                    },
                ],
            }
        )

        processed_result = api.handle_duplicate_irn_response(result_with_info_dtls)

        # Should return the DUPIRN info from InfoDtls
        self.assertEqual(processed_result.get("InfCd"), "DUPIRN")
        self.assertEqual(processed_result.get("Desc").get("Irn"), "duplicate_irn_123")

        # Test case 2: Empty IRN with InfoDtls but no DUPIRN
        result_no_dupirn = frappe._dict(
            {
                "Irn": "",
                "Status": 0,
                "InfoDtls": [
                    {
                        "InfCd": "OTHER",
                        "Desc": {
                            "Irn": "other_irn_789",
                            "AckDt": "2025-08-20 15:00:00",
                        },
                    }
                ],
            }
        )

        processed_result = api.handle_duplicate_irn_response(result_no_dupirn)

        # Should return the first item from InfoDtls
        self.assertEqual(processed_result.get("InfCd"), "OTHER")
        self.assertEqual(processed_result.get("Desc").get("Irn"), "other_irn_789")

        # Test case 3: Normal result with IRN (no processing needed)
        result_normal = frappe._dict({"Irn": "normal_irn_999", "AckDt": "2025-08-20 16:00:00", "Status": 1})

        processed_result = api.handle_duplicate_irn_response(result_normal)

        # Should return the same result unchanged
        self.assertEqual(processed_result.Irn, "normal_irn_999")
        self.assertEqual(processed_result.Status, 1)

    @change_settings("GST Settings", {"enable_overseas_transactions": 1})
    @change_settings("System Settings", {"currency_precision": 3})
    def test_refund_transaction_invoice_total(self):
        """Test for e-Invoice generation for Refund Transaction"""

        # invoice
        si = create_refund_transaction()
        si.items[0].rate = 100.25
        si.save()
        si.submit()

        # credit note
        credit_note = make_return_doc("Sales Invoice", si.name)
        credit_note.save()

        for doc in (si, credit_note):
            data = EInvoiceData(doc).get_data()

            self.assertEqual(data.get("ValDtls").get("TotInvVal"), 118.04)
            self.assertEqual(data.get("ValDtls").get("OthChrg"), 0)
            self.assertEqual(data.get("ValDtls").get("Discount"), 0)
            self.assertEqual(data.get("ValDtls").get("IgstVal"), 18.04)

    @responses.activate
    def test_cancellation_when_e_invoice_not_cancellable(self):
        """
        Test that a Sales Invoice cannot be cancelled if the associated e-Invoice is not cancellable configurable as per GST settings.
        """
        # Enable Setting
        frappe.db.set_single_value("GST Settings", "restrict_cancel_if_e_invoice_final", 1)

        test_data = self.e_invoice_test_data.get("service_item")
        si = create_sales_invoice(
            **test_data.get("kwargs"),
            is_in_state=True,
        )
        test_data.get("response_data").get("result").update({"AckDt": str(add_to_date(days=-2))})

        # Mock response for generating irn
        self._mock_e_invoice_response(data=test_data)

        generate_e_invoice(si.name)
        si.reload()

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(This document cannot be cancelled because the associated e-Invoice.*)$"),
            si.cancel,
        )

        # Disable Setting
        frappe.db.set_single_value("GST Settings", "restrict_cancel_if_e_invoice_final", 0)
        si.reload()
        si.cancel()

    def _cancel_e_invoice(self, invoice_no):
        values = frappe._dict({"reason": "Data Entry Mistake", "remark": "Data Entry Mistake"})
        doc = load_doc("Sales Invoice", invoice_no, "cancel")

        # Prepared e_waybill cancel data
        cancel_e_waybill = self.e_invoice_test_data.get("cancel_e_waybill")
        cancel_e_waybill.get("response_data").get("result").update({"ewayBillNo": doc.ewaybill})

        # Assert for Mock request data
        self.assertDictEqual(
            cancel_e_waybill.get("request_data"),
            EWaybillData(doc).get_data_for_cancellation(values),
        )

        # Prepared e_invoice cancel data
        cancel_irn_test_data = self.e_invoice_test_data.get("cancel_e_invoice")
        cancel_irn_test_data.get("response_data").get("result").update({"Irn": doc.irn})

        # Assert for Mock request data
        self.assertTrue(
            cancel_e_waybill.get("request_data"),
        )

        # Mock response for cancel e_waybill
        self._mock_e_invoice_response(
            data=cancel_e_waybill,
            api="ei/api/ewayapi",
        )

        # Mock response for cancel e_invoice
        self._mock_e_invoice_response(
            data=cancel_irn_test_data,
            api="ei/api/invoice/cancel",
        )

        # cancel the invoice first, then the portal: the IRN stays cancellable for 24h
        doc.cancel()

        cancel_e_invoice(doc.name, values=values)

        cancelled = frappe.get_doc("Sales Invoice", doc.name)
        self.assertEqual(cancelled.docstatus, 2)

        return cancelled

    @change_settings("GST Settings", {"enable_overseas_transactions": 1})
    def test_sez_supply_type(self):
        si = create_sales_invoice(
            customer_address="_Test Registered Customer-Billing-1",
            is_export_with_gst=1,
            is_out_state=True,
            do_not_submit=True,
        )

        def assert_supply_type(sez_codes_from, expected):
            frappe.db.set_single_value("GST Settings", "e_invoice_sez_codes_applicable_from", sez_codes_from)
            self.assertEqual(EInvoiceData(si).get_data()["TranDtls"]["SupTyp"], expected)

        self.addCleanup(
            frappe.db.set_single_value,
            "GST Settings",
            "e_invoice_sez_codes_applicable_from",
            frappe.get_cached_doc("GST Settings").e_invoice_sez_codes_applicable_from,
        )

        # SEZWP until the date
        assert_supply_type(None, "SEZWP")
        assert_supply_type(add_to_date(si.posting_date, days=1), "SEZWP")

        # from the date, split by authorised operations
        assert_supply_type(si.posting_date, "SEZWPA")
        si.is_sez_non_authorised_supply = 1
        si.save()
        assert_supply_type(si.posting_date, "SEZWPNA")


class TestPurchaseInvoiceEInvoice(EInvoiceTestMixin, IntegrationTestCase):
    """Breaks if a reverse charge self-invoice (RCMDOM / RCMIMP) can't get its IRN from a Purchase Invoice"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        frappe.db.set_single_value(
            "GST Settings",
            {
                "e_invoice_from_pi_applicable_from": "2021-01-01",
                "e_invoice_applicable_from": "2021-01-01",
                "enable_e_waybill_from_pi": 1,
            },
        )

    @change_settings(
        "GST Settings",
        {
            "auto_generate_e_invoice": 1,
            "auto_cancel_e_invoice": 1,
            "reason_for_e_invoice_cancellation": "Data Entry Mistake",
        },
    )
    @responses.activate
    def test_rcm_domestic_e_invoice_workflow(self):
        test_data = self.e_invoice_test_data.rcm_domestic
        self._mock_e_invoice_response(data=test_data)

        # generated on submit, like Sales Invoice; the mock matches the request data
        pi = create_purchase_invoice(**test_data.get("kwargs"))

        irn = test_data.get("response_data").get("result").get("Irn")
        self.assertDocumentEqual(
            {"irn": irn, "einvoice_status": "Generated"}, frappe.get_doc(pi.doctype, pi.name)
        )
        self.assertDocumentEqual(
            {"reference_doctype": "Purchase Invoice", "reference_name": pi.name},
            frappe.get_doc("e-Invoice Log", irn),
        )

        # the self-invoice IRN carries no ship-to details: only the plain e-Waybill API is mocked
        e_waybill_test_data = frappe._dict(
            frappe.get_file_json(
                frappe.get_app_path("india_compliance", "gst_india", "data", "test_e_waybill.json")
            )
        )
        update_dates_for_e_waybill_test_data(e_waybill_test_data)
        e_waybill_data = e_waybill_test_data.pi_data_for_unregistered_supplier
        responses.add(
            responses.POST,
            OLD_API_URL + "/test/ewb/ewayapi/",
            json=e_waybill_data.get("response_data"),
            match=[
                matchers.query_string_matcher(e_waybill_data.get("params")),
                matchers.json_params_matcher(e_waybill_data.get("request_data")),
            ],
        )
        generate_e_waybill(doctype="Purchase Invoice", docname=pi.name)
        self.assertEqual(
            frappe.db.get_value("Purchase Invoice", pi.name, "ewaybill"),
            str(e_waybill_data.get("response_data").get("result").get("ewayBillNo")),
        )

        # cancel within 24 hours: the IRN cancel is queued, then run here
        cancel_e_waybill = e_waybill_test_data.cancel_e_waybill
        responses.add(
            responses.POST,
            OLD_API_URL + "/test/ewb/ewayapi/",
            json=cancel_e_waybill.get("response_data"),
            match=[matchers.query_string_matcher(cancel_e_waybill.get("params"))],
        )
        cancel_irn = self.e_invoice_test_data.cancel_e_invoice
        self._mock_e_invoice_response(
            data={
                "request_data": {**cancel_irn.get("request_data"), "Irn": irn},
                "response_data": cancel_irn.get("response_data"),
            },
            api="ei/api/invoice/cancel",
        )

        pi.reload()
        with patch("frappe.enqueue") as mock_enqueue:
            pi.cancel()

        self.assertIn(
            (auto_cancel_e_invoice_e_waybill, "Purchase Invoice"),
            [(call.kwargs.get("action"), call.kwargs.get("doctype")) for call in mock_enqueue.call_args_list],
        )

        auto_cancel_e_invoice_e_waybill(doctype="Purchase Invoice", docname=pi.name)
        self.assertDocumentEqual(
            {"irn": "", "einvoice_status": "Cancelled", "ewaybill": ""},
            frappe.get_doc(pi.doctype, pi.name),
        )

    @responses.activate
    def test_rcm_domestic_credit_note(self):
        test_data = self.e_invoice_test_data.rcm_domestic
        pi = create_purchase_invoice(**test_data.get("kwargs"))
        self._mock_e_invoice_response(data=test_data)
        generate_e_invoice(doctype="Purchase Invoice", docname=pi.name)

        credit_note = make_return_doc("Purchase Invoice", pi.name)
        credit_note.submit()
        self.assertEqual(credit_note.einvoice_status, "Pending")

        return_data = self.e_invoice_test_data.rcm_domestic_return
        return_data["request_data"]["RefDtls"] = {
            "PrecDocDtls": [{"InvNo": pi.name, "InvDt": format_date(pi.posting_date, "dd/mm/yyyy")}]
        }
        self.assertDictEqual(return_data.get("request_data"), EInvoiceData(credit_note).get_data())

        self._mock_e_invoice_response(data=return_data)
        generate_e_invoice(doctype="Purchase Invoice", docname=credit_note.name)
        self.assertEqual(
            frappe.db.get_value("Purchase Invoice", credit_note.name, "irn"),
            return_data.get("response_data").get("result").get("Irn"),
        )

    @change_settings("GST Settings", {"auto_cancel_e_invoice": 1})
    @responses.activate
    def test_rcm_domestic_inter_state_with_goods_and_services(self):
        test_data = self.e_invoice_test_data.rcm_domestic_inter_state
        pi = create_purchase_invoice(**test_data.get("kwargs"), do_not_save=True)
        append_item(pi, frappe._dict(item_code="_Test Service Item", rate=1000))
        pi.insert()
        pi.submit()

        self.assertDictEqual(test_data.get("request_data"), EInvoiceData(pi).get_data())

    @change_settings("GST Settings", {"enable_overseas_transactions": 1})
    @responses.activate
    def test_rcm_import_of_services(self):
        test_data = self.e_invoice_test_data.rcm_import
        pi = create_purchase_invoice(**test_data.get("kwargs"))

        self.assertEqual(pi.einvoice_status, "Pending")
        self.assertDictEqual(test_data.get("request_data"), EInvoiceData(pi).get_data())

        self._mock_e_invoice_response(data=test_data)
        generate_e_invoice(doctype="Purchase Invoice", docname=pi.name)
        self.assertEqual(
            frappe.db.get_value("Purchase Invoice", pi.name, "einvoice_status"),
            "Generated",
        )

    @change_settings("GST Settings", {"sandbox_mode": 1, "e_invoice_reporting_time_limit_days": 30})
    @responses.activate
    def test_sandbox_self_invoice_skips_reporting_time_limit(self):
        self_invoice = create_purchase_invoice(**self.e_invoice_test_data.rcm_domestic.get("kwargs"))
        si = create_sales_invoice(customer_address="_Test Registered Customer-Billing", is_in_state=True)
        self._mock_e_invoice_response(data=self.e_invoice_test_data.rcm_domestic)

        # NIC sandbox gives a self-invoice an IRN for any date; a Sales Invoice keeps the limit
        with time_machine.travel(add_to_date(now_datetime(), days=31), tick=False):
            generate_e_invoice(self_invoice.name, doctype="Purchase Invoice")
            self.assertRaisesRegex(
                frappe.ValidationError,
                re.compile(r"^(e-Invoice cannot be generated because the posting date exceeds.*)$"),
                generate_e_invoice,
                si.name,
            )

        self.assertEqual(
            frappe.db.get_value(self_invoice.doctype, self_invoice.name, "einvoice_status"), "Generated"
        )

    @change_settings("GST Settings", {"sandbox_mode": 0, "e_invoice_reporting_time_limit_days": 30})
    def test_old_invoice_without_e_invoice_stays_not_applicable(self):
        invoices = (
            create_purchase_invoice(is_in_state=True),
            create_sales_invoice(customer="_Test Unregistered Customer", is_in_state=True),
        )

        with time_machine.travel(add_to_date(now_datetime(), days=31), tick=False):
            for invoice in invoices:
                self.assertEqual(invoice.einvoice_status, "Not Applicable")
                self.assertRaises(
                    NotApplicableError, generate_e_invoice, invoice.name, doctype=invoice.doctype
                )
                self.assertEqual(
                    frappe.db.get_value(invoice.doctype, invoice.name, "einvoice_status"), "Not Applicable"
                )

                # else a form opened before the attempt can't be saved
                self.assertEqual(
                    frappe.db.get_value(invoice.doctype, invoice.name, "modified"),
                    get_datetime(invoice.modified),
                )

    @change_settings("GST Settings", {"enable_overseas_transactions": 1, "sandbox_mode": 0})
    def test_e_invoice_applicability_for_purchase_invoice(self):
        rcm_kwargs = self.e_invoice_test_data.rcm_domestic.get("kwargs")

        # registered supplier issues its own invoice
        pi = create_purchase_invoice(is_reverse_charge=1, is_in_state_rcm=1)
        self.assertEqual(pi.einvoice_status, "Not Applicable")
        self.assertRaisesRegex(
            frappe.ValidationError,
            re.compile(r"^(e-Invoice is applicable only for reverse charge Purchase Invoices.*)$"),
            validate_e_invoice_applicability,
            pi,
        )

        # import of goods is not a self-invoice
        pi = create_purchase_invoice(supplier="_Test Foreign Supplier", update_stock=1)
        self.assertEqual(pi.einvoice_status, "Not Applicable")

        # import of services under reverse charge is one (RCMIMP)
        pi = create_purchase_invoice(**self.e_invoice_test_data.rcm_import.get("kwargs"))
        self.assertEqual(pi.einvoice_status, "Pending")

        opening = create_purchase_invoice(**rcm_kwargs, is_opening="Yes", do_not_submit=True)
        self.assertRaisesRegex(
            frappe.ValidationError,
            re.compile(
                r"^(e-Invoice is not applicable for transactions Out of Scope of GST \(Opening Entry\))$"
            ),
            validate_e_invoice_applicability,
            opening,
        )

        pi = create_purchase_invoice(**rcm_kwargs)

        address = frappe.get_doc("Address", "_Test Unregistered Supplier-Billing")
        address.pincode = ""
        address.save()
        self.addCleanup(frappe.db.set_value, "Address", address.name, "pincode", "380015")
        pi.reload()
        self.assertRaisesRegex(
            frappe.ValidationError,
            re.compile(r".*Postal Code.* is missing in Address.*"),
            EInvoiceData(pi).get_data,
        )

        self.assertRaisesRegex(
            frappe.ValidationError,
            re.compile(r".*Supplier Address.* is a mandatory field for generating e-Invoices$"),
            create_purchase_invoice,
            **{**rcm_kwargs, "supplier_address": ""},
        )

        pi = create_purchase_invoice(**rcm_kwargs, do_not_save=True)
        frappe.clear_messages()
        self.assertRaisesRegex(
            frappe.ValidationError,
            re.compile(r"^Transaction Name must be 16 characters or fewer to meet GST requirements$"),
            pi.insert,
            set_name="PINV-RCM-NAME-TOO-LONG",
        )
        # only the error, no warning before it
        self.assertEqual(sum("Transaction Name" in str(message) for message in frappe.message_log), 1)

        # a supplier address change after submit re-checks the e-Invoice status, as a save does
        pi = create_purchase_invoice(**rcm_kwargs)
        self.assertEqual(pi.einvoice_status, "Pending")

        for supplier_address, expected_status in (
            ("_Test Registered Supplier-Billing", "Not Applicable"),
            ("_Test Unregistered Supplier-Billing", "Pending"),
        ):
            pi.supplier_address = supplier_address
            pi.save()
            self.assertEqual(frappe.db.get_value(pi.doctype, pi.name, "einvoice_status"), expected_status)

        # Purchase Invoices follow their own start date; Sales Invoices keep theirs
        frappe.db.set_single_value("GST Settings", "e_invoice_from_pi_applicable_from", "2045-05-18")
        pi = create_purchase_invoice(**rcm_kwargs)
        self.assertEqual(pi.einvoice_status, "Not Applicable")
        si = create_sales_invoice(customer_address="_Test Registered Customer-Billing", is_in_state=True)
        self.assertEqual(si.einvoice_status, "Pending")

        # an earlier start date marks existing self-invoices pending; a later one takes them back
        # (a Purchase Invoice date change re-checks Purchase Invoices only, as GST Settings queues it)
        frappe.db.set_single_value("GST Settings", "e_invoice_from_pi_applicable_from", "2021-01-01")
        update_e_invoice_status(doctypes=("Purchase Invoice",))
        self.assertEqual(frappe.db.get_value(pi.doctype, pi.name, "einvoice_status"), "Pending")

        frappe.db.set_single_value("GST Settings", "e_invoice_from_pi_applicable_from", "2045-05-18")
        update_e_invoice_status(doctypes=("Purchase Invoice",))
        self.assertEqual(frappe.db.get_value(pi.doctype, pi.name, "einvoice_status"), "Not Applicable")
        self.assertRaisesRegex(
            frappe.ValidationError,
            re.compile(r"^(e-Invoice is not applicable for invoices before.*)$"),
            validate_e_invoice_applicability,
            pi,
        )

        # sandbox skips the dates for self-invoices, in the status and in the status job
        frappe.db.set_single_value("GST Settings", "sandbox_mode", 1)
        self_invoice = create_purchase_invoice(**rcm_kwargs)
        self.assertEqual(self_invoice.einvoice_status, "Pending")
        EInvoiceData(self_invoice).validate_transaction()

        update_e_invoice_status(doctypes=("Purchase Invoice",))
        for invoice in (pi, self_invoice):
            self.assertEqual(frappe.db.get_value(invoice.doctype, invoice.name, "einvoice_status"), "Pending")

        frappe.db.set_single_value("GST Settings", "sandbox_mode", 0)
        self.assertEqual(create_purchase_invoice(**rcm_kwargs).einvoice_status, "Not Applicable")
        self.assertRaisesRegex(
            frappe.ValidationError,
            re.compile(r"^(e-Invoice is not applicable for invoices before.*)$"),
            EInvoiceData(self_invoice).validate_transaction,
        )

        update_e_invoice_status(doctypes=("Purchase Invoice",))
        for invoice in (pi, self_invoice):
            self.assertEqual(
                frappe.db.get_value(invoice.doctype, invoice.name, "einvoice_status"), "Not Applicable"
            )

        # the later of the two dates applies
        frappe.db.set_single_value(
            "GST Settings",
            {"e_invoice_from_pi_applicable_from": "2021-01-01", "e_invoice_applicable_from": "2045-05-18"},
        )
        self.assertRaisesRegex(
            frappe.ValidationError,
            re.compile(r"^(e-Invoice is not applicable for invoices before.*)$"),
            validate_e_invoice_applicability,
            pi,
        )
        frappe.db.set_single_value("GST Settings", "e_invoice_applicable_from", "2021-01-01")

        # per company: only the listed company's self-invoices turn pending
        gst_settings = frappe.get_cached_doc("GST Settings")
        gst_settings.update(
            {
                "apply_e_invoice_only_for_selected_companies": 1,
                "e_invoice_applicable_companies": [{"company": pi.company, "applicable_from": "2021-01-01"}],
            }
        )
        update_e_invoice_status()
        self.assertEqual(frappe.db.get_value(pi.doctype, pi.name, "einvoice_status"), "Pending")

        gst_settings.e_invoice_applicable_companies[0].company = "_Test Foreign Company"
        update_e_invoice_status()
        self.assertEqual(frappe.db.get_value(pi.doctype, pi.name, "einvoice_status"), "Not Applicable")
        frappe.db.set_single_value("GST Settings", "apply_e_invoice_only_for_selected_companies", 0)

        self.assertRaisesRegex(
            frappe.ValidationError,
            re.compile(r"^(Delivery Note is not supported for e-Invoice actions)$"),
            EInvoiceData,
            frappe.new_doc("Delivery Note"),
        )

    def test_applicable_from_date_is_filled_when_enabled(self):
        gst_settings = frappe.get_doc("GST Settings")
        self.addCleanup(
            frappe.db.set_single_value,
            "GST Settings",
            {
                "e_invoice_from_pi_applicable_from": "2021-01-01",
                "e_invoice_applicable_from": "2021-01-01",
                "e_invoice_sez_codes_applicable_from": gst_settings.e_invoice_sez_codes_applicable_from,
            },
        )

        # an empty date, new or cleared, is filled on save
        for e_invoice_applicable_from, expected in (
            ("2021-01-01", "2026-12-15"),
            ("2027-02-01", "2027-02-01"),
        ):
            gst_settings.update(
                {
                    "e_invoice_from_pi_applicable_from": None,
                    "e_invoice_applicable_from": e_invoice_applicable_from,
                }
            )
            gst_settings.save()
            self.assertEqual(str(gst_settings.e_invoice_from_pi_applicable_from), expected)

        gst_settings.e_invoice_sez_codes_applicable_from = None
        gst_settings.save()
        self.assertEqual(str(gst_settings.e_invoice_sez_codes_applicable_from), "2027-01-01")

        gst_settings.e_invoice_from_pi_applicable_from = "2026-01-01"
        gst_settings.save()
        self.assertEqual(
            str(frappe.db.get_single_value("GST Settings", "e_invoice_from_pi_applicable_from")), "2026-01-01"
        )

    def test_upgrade_keeps_out_of_scope_invoices_out_of_pending(self):
        opening_self_invoice = create_purchase_invoice(
            **self.e_invoice_test_data.rcm_domestic.get("kwargs"), is_opening="Yes", do_not_submit=True
        )
        opening_sales_invoice = create_sales_invoice(
            customer_address="_Test Registered Customer-Billing",
            is_in_state=True,
            is_opening="Yes",
            do_not_submit=True,
        )
        # an opening entry can't book to a profit and loss account
        opening_self_invoice.items[0].expense_account = "Temporary Opening - _TIRC"
        opening_sales_invoice.items[0].income_account = "Temporary Opening - _TIRC"
        for invoice in (opening_self_invoice, opening_sales_invoice):
            invoice.submit()

        same_gstin_invoice = create_sales_invoice(
            customer_address="_Test Registered Customer-Billing", is_in_state=True
        )
        frappe.db.set_value(
            same_gstin_invoice.doctype,
            same_gstin_invoice.name,
            "billing_address_gstin",
            same_gstin_invoice.company_gstin,
        )

        self.addCleanup(
            frappe.db.set_single_value, "GST Settings", "e_invoice_from_pi_applicable_from", "2021-01-01"
        )

        # as a site from before these features has them: no Purchase Invoice date, taxable items, no status
        frappe.db.set_single_value("GST Settings", "e_invoice_from_pi_applicable_from", None)
        invoices = (opening_self_invoice, opening_sales_invoice, same_gstin_invoice)
        for invoice in invoices:
            frappe.db.set_value(
                invoice.doctype,
                invoice.name,
                {"is_out_of_scope_of_gst": 0, "out_of_scope_reason": "", "einvoice_status": ""},
            )
            frappe.db.set_value(f"{invoice.doctype} Item", invoice.items[0].name, "gst_treatment", "Taxable")

        # migrate runs the patches in patches.txt order; both status jobs come before the flag is set
        upgrade_patches = (
            "india_compliance.patches.v14.update_e_invoice_status",
            "india_compliance.patches.v16.set_e_invoice_from_pi_applicable_from",
            "india_compliance.patches.post_install.set_out_of_scope_of_gst",
        )
        # a renamed or removed patch must fail here, not skip quietly
        ordered_patches = [
            name for name in get_patches_from_app("india_compliance") if name in upgrade_patches
        ]
        self.assertEqual(ordered_patches, list(upgrade_patches))
        for patch_name in ordered_patches:
            frappe.get_attr(f"{patch_name}.execute")()

        for invoice in invoices:
            self.assertEqual(
                frappe.db.get_value(
                    invoice.doctype, invoice.name, ["is_out_of_scope_of_gst", "einvoice_status"]
                ),
                (1, ""),
            )

    @responses.activate
    def test_bulk_generation_for_purchase_invoice(self):
        test_data = self.e_invoice_test_data.rcm_domestic
        pi = create_purchase_invoice(**test_data.get("kwargs"))
        self._mock_e_invoice_response(data=test_data)
        self.addCleanup(frappe.flags.pop, "in_bulk_generation", None)

        # queue
        with patch("frappe.enqueue") as enqueue:
            enqueue_bulk_e_invoice_generation(json.dumps([pi.name]), doctype="Purchase Invoice")

        # run the job with what was queued
        job = enqueue.call_args
        frappe.get_attr(job.args[0])(docnames=job.kwargs["docnames"], doctype=job.kwargs["doctype"])
        self.assertEqual(frappe.db.get_value(pi.doctype, pi.name, "einvoice_status"), "Generated")

        self.assertRaisesRegex(
            frappe.ValidationError,
            re.compile(r"^(Delivery Note is not supported for e-Invoice actions)$"),
            enqueue_bulk_e_invoice_generation,
            json.dumps([pi.name]),
            doctype="Delivery Note",
        )

    @responses.activate
    def test_server_down_retries_purchase_invoice(self):
        test_data = self.e_invoice_test_data.rcm_domestic
        pi = create_purchase_invoice(**test_data.get("kwargs"))
        self.assertEqual(pi.einvoice_status, "Pending")
        frappe.db.set_single_value("GST Settings", "is_retry_einv_ewb_generation_pending", 0)

        with patch.object(EInvoiceAPI, "generate_irn", side_effect=GSPServerError):
            generate_e_invoice(doctype="Purchase Invoice", docname=pi.name)

        self.assertEqual(frappe.db.get_value(pi.doctype, pi.name, "einvoice_status"), "Auto-Retry")
        self.assertTrue(frappe.db.get_single_value("GST Settings", "is_retry_einv_ewb_generation_pending"))

        self._mock_e_invoice_response(data=test_data)
        retry_e_invoice_e_waybill_generation()
        self.assertEqual(frappe.db.get_value(pi.doctype, pi.name, "einvoice_status"), "Generated")

    @responses.activate
    def test_duplicate_irn_for_purchase_invoice(self):
        test_data = self.e_invoice_test_data.rcm_duplicate_irn
        pi = create_purchase_invoice(**self.e_invoice_test_data.rcm_domestic.get("kwargs"))

        get_by_irn = test_data.get("get_by_irn")
        responses.add(
            responses.GET,
            OLD_API_URL + "/test/ei/api/invoice/irn",
            body=json.dumps(get_by_irn.get("response_data")),
            match=[matchers.query_string_matcher(get_by_irn.get("request_data"))],
            status=200,
        )
        self._mock_e_invoice_response(data=test_data)

        generate_e_invoice(doctype="Purchase Invoice", docname=pi.name)
        self.assertEqual(
            frappe.db.get_value(pi.doctype, pi.name, "irn"),
            get_by_irn.get("response_data").get("result").get("Irn"),
        )


def update_dates_for_test_data(test_data):
    """Update test data for e-invoice and e-waybill"""
    today = format_date(frappe.utils.today(), "dd/mm/yyyy")
    current_datetime = now_datetime().strftime("%Y-%m-%d %H:%M:%S")
    valid_upto = add_to_date(getdate(), days=1).strftime("%Y-%m-%d %I:%M:%S %p")

    for value in test_data.values():
        if not (value.get("response_data") or value.get("request_data")):
            continue

        response_request = value.get("request_data") if isinstance(value.get("request_data"), dict) else {}
        response_result = value.get("response_data").get("result") if value.get("response_data") else {}

        # Handle Duplicate IRN test data
        if isinstance(response_result, list):
            response_result = response_result[0].get("Desc")

        for k in response_request:
            if k == "DocDtls":
                response_request[k]["Dt"] = today
            elif k == "ExpDtls":
                response_request[k]["ShipBDt"] = today

        for k in response_result:
            if k == "EwbDt":
                response_result[k] = current_datetime
            elif k == "EwbValidTill":
                response_result[k] = valid_upto
            elif k == "AckDt":
                response_result[k] = current_datetime
            elif k == "cancelDate":
                response_result[k] = now_datetime().strftime("%d/%m/%Y %I:%M:%S %p")
            elif k == "CancelDate":
                response_result[k] = current_datetime
