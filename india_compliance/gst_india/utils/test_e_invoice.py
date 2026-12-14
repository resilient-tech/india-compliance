import json
import re

import responses
import time_machine
from responses import matchers

import frappe
from frappe.tests.utils import FrappeTestCase, change_settings
from frappe.utils import add_to_date, get_datetime, getdate, now_datetime
from frappe.utils.data import format_date
from erpnext.controllers.sales_and_purchase_return import make_return_doc

from india_compliance.gst_india.api_classes.base import BASE_URL
from india_compliance.gst_india.constants import SHIP_TO_GSTIN_APPLICABLE_DATE
from india_compliance.gst_india.utils import load_doc
from india_compliance.gst_india.utils.e_invoice import (
    EInvoiceData,
    cancel_e_invoice,
    generate_e_invoice,
    mark_e_invoice_as_cancelled,
    validate_e_invoice_applicability,
    validate_if_e_invoice_can_be_cancelled,
)
from india_compliance.gst_india.utils.e_waybill import EWaybillData
from india_compliance.gst_india.utils.tests import append_item, create_sales_invoice


class TestEInvoice(FrappeTestCase):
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
                "apply_e_invoice_only_for_selected_companies": 0,
                "enable_retry_einv_ewb_generation": 1,
            },
        )
        cls.e_invoice_test_data = frappe._dict(
            frappe.get_file_json(
                frappe.get_app_path(
                    "india_compliance", "gst_india", "data", "test_e_invoice.json"
                )
            )
        )
        update_dates_for_test_data(cls.e_invoice_test_data)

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
        with time_machine.travel(
            get_datetime(SHIP_TO_GSTIN_APPLICABLE_DATE), tick=False
        ):
            self.assertNotIn("ShipDtls", EInvoiceData(si).get_data())

    @change_settings("GST Settings", {"enable_overseas_transactions": 1})
    def test_request_data_for_foreign_transactions(self):
        test_data = self.e_invoice_test_data.foreign_transaction
        si = create_sales_invoice(
            **test_data.get("kwargs"), qty=1000, do_not_submit=True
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

    def test_progressive_item_tax_amount(self):
        test_data = self.e_invoice_test_data.goods_item_with_ewaybill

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
        si.save()
        si.submit()

        e_invoice_data = EInvoiceData(si)
        e_invoice_data.set_item_list()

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
                    "CesRt": 0,
                    "CesAmt": 0,
                    "CesNonAdvlAmt": 0,
                    "TotItemVal": 8.52,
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
                    "CesRt": 0,
                    "CesAmt": 0,
                    "CesNonAdvlAmt": 0,
                    "TotItemVal": 8.5,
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

        frappe.db.set_single_value(
            "GST Settings", "e_invoice_applicable_from", "2021-01-01"
        )

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(e-Invoice can only be generated.*)$"),
            EInvoiceData(si).validate_transaction,
        )

    @responses.activate
    def test_generate_e_invoice_with_cancelled_shipping_gstin(self):
        """Test error handling for cancelled shipping GSTIN(error 3029)"""

        test_data = self.e_invoice_test_data.get("gstin_error_3029_cancelled")
        si = create_sales_invoice(
            **test_data.get("kwargs"),
            qty=1000,
            is_in_state=True,
        )

        error_response = test_data.get("error_response")

        responses.add(
            responses.POST,
            BASE_URL + "/test/ei/api/invoice",
            json=error_response,
            status=200,
        )

        sync_gstin_response = test_data.get("sync_gstin_response_inactive")

        responses.add(
            responses.GET,
            BASE_URL + "/test/ei/api/master/syncgstin",
            match=[matchers.query_param_matcher({"gstin": "29AAACI1195H2ZH"})],
            json=sync_gstin_response,
            status=200,
        )

        with self.assertRaises(frappe.exceptions.ValidationError) as cm:
            generate_e_invoice(si.name)

        self.assertIn(
            "GSTIN -29AAACI1195H2ZH is inactive or cancelled", str(cm.exception)
        )

    @responses.activate
    def test_generate_e_invoice_with_goods_item(self):
        """Generate test e-Invoice for goods item"""
        frappe.db.set_single_value(
            "GST Settings", {"auto_cancel_e_waybill": 0, "fetch_e_waybill_data": 0}
        )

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
            },
            frappe.get_doc("Sales Invoice", si.name),
        )

        self.assertDocumentEqual(
            {"name": test_data.get("response_data").get("result").get("Irn")},
            frappe.get_doc("e-Invoice Log", {"sales_invoice": si.name}),
        )
        self.assertDocumentEqual(
            {"name": test_data.get("response_data").get("result").get("EwbNo")},
            frappe.get_doc("e-Waybill Log", {"reference_name": si.name}),
        )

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
            frappe.get_doc("e-Invoice Log", {"sales_invoice": si.name}),
        )

        self.assertFalse(
            frappe.db.get_value("e-Waybill Log", {"reference_name": si.name}, "name")
        )

    @responses.activate
    def test_generate_e_invoice_with_nil_exempted_item(self):
        """Generate test e-Invoice for nil/exempted items Item"""

        test_data = self.e_invoice_test_data.get("nil_exempted_item")
        si = create_sales_invoice(
            **test_data.get("kwargs"), do_not_submit=True, is_in_state=True
        )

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
            frappe.get_doc("e-Invoice Log", {"sales_invoice": si.name}),
        )

        self.assertFalse(
            frappe.db.get_value("e-Waybill Log", {"reference_name": si.name}, "name")
        )

    @responses.activate
    def test_credit_note_e_invoice_with_goods_item(self):
        """Generate test e-Invoice for returned Sales Invoices"""
        test_data = self.e_invoice_test_data.get("return_invoice")

        si = create_sales_invoice(
            item_tax_template="GST 12% - _TIRC",
            rate=7.6,
            is_in_state=True,
            do_not_submit=True,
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
            frappe.get_doc("e-Invoice Log", {"sales_invoice": credit_note.name}),
        )

        self.assertFalse(
            frappe.db.get_value(
                "e-Waybill Log", {"reference_name": credit_note.name}, "name"
            )
        )

    @responses.activate
    def test_debit_note_e_invoice_with_goods_item(self):
        """Generate test e-Invoice for debit note with zero quantity"""
        test_data = self.e_invoice_test_data.get("debit_invoice")
        si = create_sales_invoice(
            customer_address=test_data.get("kwargs").get("customer_address"),
            shipping_address_name=test_data.get("kwargs").get("shipping_address_name"),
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
        self.assertDictEqual(
            test_data.get("request_data"), EInvoiceData(debit_note).get_data()
        )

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
            frappe.get_doc("e-Invoice Log", {"sales_invoice": debit_note.name}),
        )

        self.assertFalse(
            frappe.db.get_value(
                "e-Waybill Log", {"reference_name": debit_note.name}, "name"
            )
        )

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

        test_data.get("response_data").get("result").update(
            {"AckDt": str(now_datetime())}
        )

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
    def test_mark_e_invoice_as_cancelled(self):
        """Test for mark e-Invoice as cancelled"""
        frappe.db.set_single_value(
            "GST Settings", {"auto_cancel_e_waybill": 0, "fetch_e_waybill_data": 0}
        )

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

        values = frappe._dict(
            {"reason": "Others", "remark": "Manually deleted from GSTR-1"}
        )

        mark_e_invoice_as_cancelled("Sales Invoice", si.name, values)
        cancelled_doc = frappe.get_doc("Sales Invoice", si.name)

        self.assertDocumentEqual(
            {"einvoice_status": "Manually Cancelled", "irn": ""},
            cancelled_doc,
        )

        self.assertTrue(
            frappe.get_cached_value("e-Invoice Log", si.irn, "is_cancelled"), 1
        )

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
        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(
                r"^(e-Invoice is not applicable for invoice with only Nil-Rated/Exempted items*)$"
            ),
            validate_e_invoice_applicability,
            si,
        )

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

    @responses.activate
    def test_invoice_update_after_submit(self):
        frappe.db.set_single_value(
            "GST Settings", {"auto_cancel_e_waybill": 0, "fetch_e_waybill_data": 0}
        )

        test_data = self.e_invoice_test_data.get("goods_item_with_ewaybill")

        si = create_sales_invoice(**test_data.get("kwargs"), qty=1000, is_in_state=True)
        self._mock_e_invoice_response(data=test_data)
        generate_e_invoice(si.name)

        doc = load_doc("Sales Invoice", si.name, "submit")

        doc.group_same_items = True
        doc.save()

        self.assertEqual(
            json.loads(frappe.message_log[-1]).get("message"),
            "You have already generated e-Waybill/e-Invoice for this document."
            " This could result in mismatch of item details in e-Waybill/e-Invoice with print format.",
        )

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

        si = create_sales_invoice(rate=1400, is_in_state=True)
        self._mock_e_invoice_response(data=test_data_with_diff_value)

        # Assert if Invoice amount has changed
        self.assertRaisesRegex(
            frappe.ValidationError,
            re.compile(r"^(e-Invoice is already available against Invoice.*)$"),
            generate_e_invoice,
            si.name,
        )

    def _cancel_e_invoice(self, invoice_no):
        values = frappe._dict(
            {"reason": "Data Entry Mistake", "remark": "Data Entry Mistake"}
        )
        doc = load_doc("Sales Invoice", invoice_no, "cancel")

        # Prepared e_waybill cancel data
        cancel_e_waybill = self.e_invoice_test_data.get("cancel_e_waybill")
        cancel_e_waybill.get("response_data").get("result").update(
            {"ewayBillNo": doc.ewaybill}
        )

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

        cancel_e_invoice(doc.name, values=values)
        return frappe.get_doc("Sales Invoice", doc.name)

    def _mock_e_invoice_response(self, data, api="ei/api/invoice"):
        """Mock response for e-Invoice API"""
        url = BASE_URL + "/test/" + api

        responses.add(
            responses.POST,
<<<<<<< HEAD
            url,
            body=json.dumps(data.get("response_data")),
            match=[matchers.json_params_matcher(data.get("request_data"))],
=======
            BASE_URL + "/test/ewb/ewayapi/",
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
            BASE_URL + "/test/ewb/ewayapi/",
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
            re.compile(r"^(Transaction Name must be 16 characters or fewer, .* to generate an e-Invoice)$"),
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
            {"e_invoice_from_pi_applicable_from": "2021-01-01", "e_invoice_applicable_from": "2021-01-01"},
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

        gst_settings.e_invoice_from_pi_applicable_from = "2026-01-01"
        gst_settings.save()
        self.assertEqual(
            str(frappe.db.get_single_value("GST Settings", "e_invoice_from_pi_applicable_from")), "2026-01-01"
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
            BASE_URL + "/test/ei/api/invoice/irn",
            body=json.dumps(get_by_irn.get("response_data")),
            match=[matchers.query_string_matcher(get_by_irn.get("request_data"))],
>>>>>>> b7a1403 (feat(gst): allow marking transactions Out of Scope of GST (#4482))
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


def update_dates_for_test_data(test_data):
    """Update test data for e-invoice and e-waybill"""
    today = format_date(frappe.utils.today(), "dd/mm/yyyy")
    current_datetime = now_datetime().strftime("%Y-%m-%d %H:%M:%S")
    valid_upto = add_to_date(getdate(), days=1).strftime("%Y-%m-%d %I:%M:%S %p")

    for value in test_data.values():
        if not (value.get("response_data") or value.get("request_data")):
            continue

        response_request = (
            value.get("request_data")
            if isinstance(value.get("request_data"), dict)
            else {}
        )
        response_result = (
            value.get("response_data").get("result")
            if value.get("response_data")
            else {}
        )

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
