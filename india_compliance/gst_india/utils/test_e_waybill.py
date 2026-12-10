import base64
import copy
import datetime
import json
import random
import re
from unittest.mock import MagicMock, patch

import frappe
import pytz
import responses
import time_machine
from erpnext.controllers.sales_and_purchase_return import make_return_doc
from frappe.tests import IntegrationTestCase, change_settings
from frappe.utils import add_to_date, flt, get_datetime, getdate, now_datetime, today
from frappe.utils.data import format_date
from frappe.www.printview import get_html_and_style
from responses import matchers

from india_compliance.gst_india.api_classes.base import BASE_URL
from india_compliance.gst_india.api_classes.nic.e_waybill import EWaybillAPI, StandardEWaybillAPI
from india_compliance.gst_india.constants import (
    SERVICE_HSN_PREFIX,
    SHIP_TO_GSTIN_APPLICABLE_DATE,
)
from india_compliance.gst_india.constants.e_waybill import SUB_SUPPLY_TYPES
from india_compliance.gst_india.doctype.e_waybill_log.e_waybill_log import fetch_latest_data
from india_compliance.gst_india.overrides.sales_invoice import is_e_waybill_applicable
from india_compliance.gst_india.overrides.test_asset_movement import (
    create_asset_movement,
    get_test_asset,
)
from india_compliance.gst_india.overrides.test_subcontracting_transaction import (
    create_subcontracting_data,
)
from india_compliance.gst_india.utils import (
    clear_portal_slow,
    clear_server_down,
    is_server_down,
    load_doc,
    mark_server_down,
    parse_datetime,
    run_or_report_failure,
)
from india_compliance.gst_india.utils.e_invoice import (
    auto_cancel_e_invoice_e_waybill,
    cancel_e_waybill_e_invoice,
    retry_e_invoice_e_waybill_generation,
)
from india_compliance.gst_india.utils.e_waybill import (
    EWaybillData,
    _generate_e_waybill,
    _generate_e_waybill_in_background,
    _get_e_waybill_threshold,
    auto_cancel_e_waybill_for_doc,
    cancel_e_waybill,
    enqueue_generate_e_waybill,
    fetch_e_waybill_data,
    generate_e_waybill,
    get_e_waybills_to_extend,
    get_source_destination_address,
    link_matching_e_waybill,
    mark_e_waybill_as_cancelled,
    mark_e_waybill_as_generated,
    schedule_ewaybill_for_extension,
    update_transaction,
    update_transporter,
    update_vehicle_info,
)
from india_compliance.gst_india.utils.tests import (
    SUBCONTRACTING_TEST_FINISHED_ITEM_TG,
    _append_taxes,
    append_item,
    create_purchase_invoice,
    create_sales_invoice,
    create_transaction,
    make_subcontracting_inward_delivery,
    make_subcontracting_inward_rm_return,
    make_subcontracting_stock_entry,
)

DATETIME_FORMAT = "%d/%m/%Y %I:%M:%S %p"
DATE_FORMAT = "dd/mm/yyyy"


class TestEWaybill(IntegrationTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        create_subcontracting_data()

        frappe.db.set_single_value(
            "GST Settings",
            {
                "enable_api": 1,
                "enable_e_invoice": 0,
                "auto_generate_e_invoice": 0,
                "enable_e_waybill": 1,
                "fetch_e_waybill_data": 0,
                "auto_generate_e_waybill": 0,
                "attach_e_waybill_print": 0,
                "enable_retry_einv_ewb_generation": 1,
                "is_retry_einv_ewb_generation_pending": 0,
            },
        )

        cls.e_waybill_test_data = frappe._dict(
            frappe.get_file_json(
                frappe.get_app_path("india_compliance", "gst_india", "data", "test_e_waybill.json")
            )
        )

        update_dates_for_test_data(cls.e_waybill_test_data)

    def setUp(self):
        super().setUp()
        # a flag left by one test shouldn't reroute or fail fast the next
        clear_server_down("e-Invoice", "e-Waybill")
        clear_portal_slow()

    def test_get_data(self):
        si = self.create_sales_invoice_for("goods_item_with_ewaybill")
        e_waybill_data = EWaybillData(si).get_data()
        test_data = self.e_waybill_test_data.goods_item_with_ewaybill.get("request_data")

        for key, value in e_waybill_data.items():
            self.assertEqual(test_data.get(key), value, f"Mismatch for key '{key}'")

        # shipToGSTIN / shipToTradeName must be absent for Regular (type 1)
        # transactions — only sent when the Ship-To party differs from Bill-To
        self.assertEqual(e_waybill_data.get("transactionType"), 1)
        self.assertNotIn("shipToGSTIN", e_waybill_data)
        self.assertNotIn("shipToTradeName", e_waybill_data)

    @change_settings("GST Settings", {"fetch_e_waybill_data": 1})
    @responses.activate
    def test_generate_e_waybill(self):
        """Test whitelisted method `generate_e_waybill`"""
        si = self.create_sales_invoice_for("goods_item_with_ewaybill")
        test_data = copy.deepcopy(self.e_waybill_test_data.goods_item_with_ewaybill)
        test_data["response_data"]["result"]["alert"] = ", Distance between these two pincodes is 12, "
        self._generate_e_waybill(si.name, test_data=test_data)

        self.assertDocumentEqual(
            {
                "name": self.e_waybill_test_data.goods_item_with_ewaybill.get("response_data")
                .get("result")
                .get("ewayBillNo")
            },
            frappe.get_doc("e-Waybill Log", {"reference_name": si.name}),
        )
        self.assertEqual(frappe.db.get_value("Sales Invoice", si.name, "distance"), 12)

    @responses.activate
    def test_update_vehicle_info(self):
        """Test whitelisted function `update_vehicle_info`"""
        si = self.create_sales_invoice_for("goods_item_with_ewaybill")
        self._generate_e_waybill(si.name)

        # get test data from test json and update date accordingly
        vehicle_data = self.e_waybill_test_data.get("update_vehicle_info")

        # Mock API response of VEHEWB to update vehicle info
        self._mock_e_waybill_response(
            data=vehicle_data.get("response_data"),
            match_list=[
                matchers.query_string_matcher(vehicle_data.get("params")),
                matchers.json_params_matcher(vehicle_data.get("request_data")),
            ],
        )

        update_vehicle_info(
            doctype="Sales Invoice",
            docname=si.name,
            values=frappe._dict(vehicle_data.get("values")),
        )

        expected_info = [
            "Vehicle Info has been updated by <strong>Administrator</strong>",
            '<table class="table table-bordered">',
            "<thead>",
            "<th>Field</th>",
            "<th>From</th>",
            "<th>To</th>",
            "</thead>",
            "<tbody>",
            "<td><strong>Vehicle No</strong></td>",
            "<td>GJ07DL9009</td>",
            "<td>GJ07DL9001</td>",
            "<td><strong>LR Date</strong></td>",
            f"<td>{today()}</td>",
            "<td>&lt;empty&gt;</td>",
            "<td><strong>Place of Change</strong></td>",
            "<td>-</td>",
            "<td>Test City</td>",
            "<td><strong>State</strong></td>",
            "<td>Gujarat</td>",
            "</tbody>",
            "</table>",
        ]

        # assertions
        self.assertDocumentEqual(
            {"name": vehicle_data.get("request_data").get("ewbNo")},
            frappe.get_doc("e-Waybill Log", {"reference_name": si.name}),
        )

        comment_doc = frappe.get_doc(
            "Comment",
            {"reference_name": vehicle_data.get("request_data").get("ewbNo")},
        )

        # Test that all expected strings are present in the comment content
        for expected_string in expected_info:
            self.assertIn(expected_string, comment_doc.content)

    @responses.activate
    def test_update_transporter(self):
        """Test whitelisted method `update_transporter`"""
        si = self.create_sales_invoice_for("goods_item_with_ewaybill")
        self._generate_e_waybill(si.name)

        # get test data from test json and update date accordingly
        transporter_data = self.e_waybill_test_data.get("update_transporter")

        # Mock response for UPDATETRANSPORTER
        self._mock_e_waybill_response(
            data=transporter_data.get("response_data"),
            match_list=[
                matchers.query_string_matcher(transporter_data.get("params")),
                matchers.json_params_matcher(transporter_data.get("request_data")),
            ],
        )

        update_transporter(
            doctype="Sales Invoice",
            docname=si.name,
            values=transporter_data.get("values"),
        )

        # assertions
        self.assertDocumentEqual(
            {"name": transporter_data.get("request_data").get("ewbNo")},
            frappe.get_doc("e-Waybill Log", {"reference_name": si.name}),
        )

        self.assertDocumentEqual(
            {
                "reference_doctype": "e-Waybill Log",
                "reference_name": transporter_data.get("request_data").get("ewbNo"),
                "content": (
                    "Transporter Info has been updated by <strong>Administrator</strong>. "
                    "Transporter ID changed from <strong>&lt;empty&gt;</strong> to <strong>05AAACG2140A1ZL</strong>."
                ),
            },
            frappe.get_doc(
                "Comment",
                {"reference_name": transporter_data.get("request_data").get("ewbNo")},
            ),
        )

        version = frappe.get_last_doc("Version", {"ref_doctype": "Sales Invoice", "docname": si.name})
        changed = {field: new for field, _old, new in version.get_data()["changed"]}
        self.assertEqual(changed.get("gst_transporter_id"), "05AAACG2140A1ZL")

    def test_enqueue_generate_e_waybill_queues_generation(self):
        """Manual generation saves dialog values, then queues deferred generation (#4845).

        Persisted dialog fields must not cross the handoff: replaying them in a
        queued job could rewrite the doc after another queued request generated.
        Only transient supply attributes are passed, and they are None here.
        """
        module = "india_compliance.gst_india.utils.e_waybill"
        with (
            patch(f"{module}.load_doc") as load_doc,
            patch(f"{module}.update_transaction") as update_transaction,
            patch(f"{module}.commit"),
            patch(f"{module}.run_after_response_or_enqueue") as enqueue,
        ):
            enqueue_generate_e_waybill(
                doctype="Sales Invoice",
                docname="SI-TEST",
                values='{"vehicle_no": "GJ01AA1234"}',
            )

        load_doc.assert_called_once_with("Sales Invoice", "SI-TEST", "submit")
        update_transaction.assert_called_once()
        enqueue.assert_called_once()
        args, kwargs = enqueue.call_args
        self.assertIs(args[0], _generate_e_waybill_in_background)
        self.assertEqual(kwargs["doctype"], "Sales Invoice")
        self.assertEqual(kwargs["docname"], "SI-TEST")
        self.assertNotIn("values", kwargs)
        self.assertIsNone(kwargs["sub_supply_type"])
        self.assertIsNone(kwargs["sub_supply_desc"])

    def test_enqueue_generate_e_waybill_passes_transient_supply_attributes(self):
        """Delivery Note supply selection crosses as transients, not raw values (#4845)."""
        from india_compliance.gst_india.constants.e_waybill import SUB_SUPPLY_TYPES

        module = "india_compliance.gst_india.utils.e_waybill"
        with (
            patch(f"{module}.load_doc"),
            patch(f"{module}.update_transaction"),
            patch(f"{module}.commit"),
            patch(f"{module}.run_after_response_or_enqueue") as enqueue,
        ):
            enqueue_generate_e_waybill(
                doctype="Delivery Note",
                docname="DN-TEST",
                values='{"sub_supply_type": "Others", "sub_supply_desc": "Job work"}',
            )

        kwargs = enqueue.call_args.kwargs
        self.assertEqual(kwargs["sub_supply_type"], SUB_SUPPLY_TYPES["Others"])
        self.assertEqual(kwargs["sub_supply_desc"], "Job work")
        self.assertNotIn("values", kwargs)

    def test_enqueue_generate_e_waybill_without_values_skips_update(self):
        module = "india_compliance.gst_india.utils.e_waybill"
        with (
            patch(f"{module}.load_doc"),
            patch(f"{module}.update_transaction") as update_transaction,
            patch(f"{module}.run_after_response_or_enqueue") as enqueue,
        ):
            enqueue_generate_e_waybill(doctype="Sales Invoice", docname="SI-TEST")

        update_transaction.assert_not_called()
        enqueue.assert_called_once()
        kwargs = enqueue.call_args.kwargs
        self.assertIsNone(kwargs["sub_supply_type"])
        self.assertIsNone(kwargs["sub_supply_desc"])

    def test_generate_e_waybill_in_background_applies_transients(self):
        """The deferred job applies transient supply attrs and always throws (#4845)."""
        module = "india_compliance.gst_india.utils.e_waybill"
        doc = MagicMock()
        with (
            patch(f"{module}.load_doc", return_value=doc) as load_doc,
            patch(f"{module}._generate_e_waybill") as generate,
        ):
            _generate_e_waybill_in_background(
                doctype="Delivery Note",
                docname="DN-TEST",
                sub_supply_type="Others",
                sub_supply_desc="Job work",
            )

        load_doc.assert_called_once_with("Delivery Note", "DN-TEST", "submit")
        self.assertEqual(doc._sub_supply_type, "Others")
        self.assertEqual(doc._sub_supply_desc, "Job work")
        generate.assert_called_once_with(doc, throw=True)

    @responses.activate
    def test_generate_e_waybill_in_background_generates_from_saved_doc(self):
        """End to end: deferred generation uses the saved doc and portal mocks (#4845)."""
        si = self.create_sales_invoice_for("goods_item_with_ewaybill")
        test_data = self.e_waybill_test_data.goods_item_with_ewaybill

        self._mock_e_waybill_response(
            data=test_data.get("response_data"),
            match_list=[
                matchers.query_string_matcher(test_data.get("params")),
                matchers.json_params_matcher(test_data.get("request_data")),
            ],
        )
        get_e_waybill_test_data = self.e_waybill_test_data.get("get_e_waybill")
        self._mock_e_waybill_response(
            data=get_e_waybill_test_data.get("response_data"),
            match_list=[
                matchers.query_string_matcher(get_e_waybill_test_data.get("request_data")),
            ],
            method="GET",
            api="getewaybill",
        )

        # as the enqueue request does: persist dialog values, then hand off
        update_transaction(si, frappe._dict(test_data.get("values")))
        _generate_e_waybill_in_background(doctype="Sales Invoice", docname=si.name)

        self.assertDocumentEqual(
            {
                "name": test_data.get("response_data").get("result").get("ewayBillNo"),
            },
            frappe.get_doc("e-Waybill Log", {"reference_name": si.name}),
        )

    def test_enqueue_generate_e_waybill_handoff_reaches_worker(self):
        """The deferred action captured at enqueue applies the DN supply selection
        to the worker's freshly loaded doc (#5421)."""
        module = "india_compliance.gst_india.utils.e_waybill"
        captured = {}

        def fake_enqueue(action, doc, failure_message, **kwargs):
            captured.update(action=action, kwargs=kwargs)

        worker_doc = MagicMock()
        with (
            patch(f"{module}.load_doc", side_effect=[MagicMock(), worker_doc]),
            patch(f"{module}.update_transaction"),
            patch(f"{module}.commit"),
            patch(f"{module}.run_after_response_or_enqueue", side_effect=fake_enqueue),
            patch(f"{module}._generate_e_waybill") as generate,
        ):
            enqueue_generate_e_waybill(
                doctype="Delivery Note",
                docname="DN-TEST",
                values=(
                    '{"vehicle_no": "GJ01AA1234", "sub_supply_type": "Job Work",'
                    ' "sub_supply_desc": "Machining"}'
                ),
            )
            captured["action"](**captured["kwargs"])

        self.assertEqual(worker_doc._sub_supply_type, SUB_SUPPLY_TYPES["Job Work"])
        self.assertEqual(worker_doc._sub_supply_desc, "Machining")
        generate.assert_called_once_with(worker_doc, throw=True)

    @responses.activate
    def test_enqueue_generate_e_waybill_dn_handoff_end_to_end(self):
        """Dialog → enqueue → deferred worker → portal: the DN supply type from
        the dialog values reaches generation, or the request matcher fails (#5421)."""
        module = "india_compliance.gst_india.utils.e_waybill"
        dn = self._create_delivery_note("dn_with_same_gstin")
        test_data = copy.deepcopy(self.e_waybill_test_data.get("dn_with_same_gstin"))

        self._mock_e_waybill_response(
            data=test_data.get("response_data"),
            match_list=[
                matchers.query_string_matcher(test_data.get("params")),
                matchers.json_params_matcher(test_data.get("request_data")),
            ],
        )
        get_e_waybill_test_data = self.e_waybill_test_data.get("get_e_waybill")
        self._mock_e_waybill_response(
            data=get_e_waybill_test_data.get("response_data"),
            match_list=[
                matchers.query_string_matcher(get_e_waybill_test_data.get("request_data")),
            ],
            method="GET",
            api="getewaybill",
        )

        captured = {}

        def fake_enqueue(action, doc, failure_message, **kwargs):
            captured.update(action=action, kwargs=kwargs)

        with patch(f"{module}.run_after_response_or_enqueue", side_effect=fake_enqueue):
            enqueue_generate_e_waybill(
                doctype="Delivery Note",
                docname=dn.name,
                values=frappe.as_json(test_data.get("values")),
            )
            # run the deferred action the way the worker would
            captured["action"](**captured["kwargs"])

        self.assertDocumentEqual(
            {
                "name": test_data.get("response_data").get("result").get("ewayBillNo"),
            },
            frappe.get_doc("e-Waybill Log", {"reference_name": dn.name}),
        )

    def test_enqueue_generate_e_waybill_failure_is_reported(self):
        """A validation failure in the deferred job is logged and alerted via
        run_or_report_failure, not swallowed (#5421)."""
        module = "india_compliance.gst_india.utils.e_waybill"

        def fake_enqueue(action, doc, failure_message, **kwargs):
            run_or_report_failure(action, doc.doctype, doc.name, failure_message, **kwargs)

        request_doc = MagicMock(doctype="Sales Invoice", name="SI-TEST")
        with (
            patch(f"{module}.load_doc", side_effect=[request_doc, MagicMock()]),
            patch(f"{module}.run_after_response_or_enqueue", side_effect=fake_enqueue),
            patch(
                f"{module}._generate_e_waybill",
                side_effect=frappe.ValidationError("bad vehicle"),
            ),
            patch("india_compliance.gst_india.utils.notify_user") as notify_user,
            patch.object(frappe, "log_error") as log_error,
            patch.object(frappe, "get_doc", return_value=MagicMock()),
        ):
            enqueue_generate_e_waybill(doctype="Sales Invoice", docname="SI-TEST")

        log_error.assert_called_once()
        self.assertEqual(log_error.call_args.kwargs["title"], "e-Waybill generation failed")
        notify_user.assert_called_once()
        self.assertEqual(notify_user.call_args.kwargs["indicator"], "red")

    @change_settings("GST Settings", {"fetch_e_waybill_data": 1})
    @responses.activate
    def test_fetch_e_waybill_data(self):
        """Test e-Waybill Print and Attach Functions"""
        si = self.create_sales_invoice_for("goods_item_with_ewaybill")
        self._generate_e_waybill(si.name)

        fetch_e_waybill_data(doctype="Sales Invoice", docname=si.name, attach=False)

        si.reload()
        cancelled_e_waybill = si.ewaybill
        mark_e_waybill_as_cancelled(
            si.doctype,
            si.name,
            values={
                "reason": "Data Entry Mistake",
                "remark": "Manually Cancelled",
                "cancelled_on": str(now_datetime()),
            },
        )
        mark_e_waybill_as_generated(
            si.doctype,
            si.name,
            values={
                "ewaybill": "351002721234",
                "e_waybill_date": str(now_datetime()),
                "valid_upto": str(add_to_date(now_datetime(), days=1)),
            },
        )

        api_calls_before = len(responses.calls)
        fetch_latest_data(cancelled_e_waybill)
        self.assertEqual(len(responses.calls), api_calls_before + 1)
        self.assertIn(f"ewbNo={cancelled_e_waybill}", responses.calls[-1].request.url)

        si.reload()
        frappe.delete_doc("e-Waybill Log", si.ewaybill)

        for attach in (False, True):
            with self.assertRaisesRegex(
                frappe.ValidationError, f"e-Waybill Log {si.ewaybill} not found"
            ) as cm:
                fetch_e_waybill_data(doctype="Sales Invoice", docname=si.name, attach=attach)

            self.assertNotIsInstance(cm.exception, frappe.DoesNotExistError)

    @responses.activate
    def test_credit_note_e_waybill(self):
        si = create_sales_invoice(
            vehicle_no="GJ05DL9009",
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

        self._generate_e_waybill(si.name, test_data=self.e_waybill_test_data.goods_with_taxes)

        credit_note = make_return_doc("Sales Invoice", si.name)
        credit_note.vehicle_no = "GJ05DL9009"
        credit_note.save()
        credit_note.submit()

        # Assert if request data given in Json
        self.assertDictEqual(
            self.e_waybill_test_data.credit_note.get("request_data"),
            EWaybillData(credit_note).get_data(),
        )

    @responses.activate
    def test_cancel_e_waybill(self):
        """Test whitelisted method `cancel_e_waybill`"""
        si = self.create_sales_invoice_for("goods_item_with_ewaybill")
        self._generate_e_waybill(si.name)

        # test data to mock cancel e_waybill response
        e_waybill_cancel_data = self.e_waybill_test_data.get("cancel_e_waybill")

        # Mock response for CANEWB
        self._mock_e_waybill_response(
            data=e_waybill_cancel_data.get("response_data"),
            match_list=[
                matchers.query_string_matcher(e_waybill_cancel_data.get("params")),
                matchers.json_params_matcher(e_waybill_cancel_data.get("request_data")),
            ],
        )

        cancel_e_waybill(
            doctype=si.doctype,
            docname=si.name,
            values=e_waybill_cancel_data.get("values"),
        )

        # assertions
        self.assertTrue(
            frappe.get_doc(
                "e-Waybill Log",
                {"reference_name": si.name, "is_cancelled": 1},
            )
        )

    def test_mark_e_waybill_as_generated(self):
        """Dates entered by the user should be stored as-is (system timezone, no day-first parsing)"""
        si = self.create_sales_invoice_for("goods_item_with_ewaybill")

        # day and month both <= 12 to catch incorrect day-first parsing
        e_waybill_date = get_datetime("2026-06-05 13:17:16")
        valid_upto = get_datetime("2026-06-07 13:17:16")

        mark_e_waybill_as_generated(
            si.doctype,
            si.name,
            values={
                "ewaybill": "351002721232",
                "e_waybill_date": str(e_waybill_date),
                "valid_upto": str(valid_upto),
            },
        )

        e_waybill_log = frappe.get_doc("e-Waybill Log", "351002721232")
        self.assertEqual(e_waybill_log.created_on, e_waybill_date)
        self.assertEqual(e_waybill_log.valid_upto, valid_upto)
        self.assertEqual(
            frappe.db.get_value("Sales Invoice", si.name, "e_waybill_status"),
            "Manually Generated",
        )

        si = self.create_sales_invoice_for("goods_item_with_ewaybill")
        values = {"e_waybill_date": str(e_waybill_date), "valid_upto": str(valid_upto)}

        self.assertRaisesRegex(
            frappe.ValidationError,
            "should be 12 or 14 digits long",
            mark_e_waybill_as_generated,
            si.doctype,
            si.name,
            values={**values, "ewaybill": "3510027212341"},
        )

        mark_e_waybill_as_generated(si.doctype, si.name, values={**values, "ewaybill": "3510 0272 1234 12"})
        self.assertEqual(frappe.db.get_value("Sales Invoice", si.name, "ewaybill"), "35100272123412")

    def test_mark_e_waybill_as_cancelled(self):
        """Cancel date entered by the user should be stored as-is"""
        si = self.create_sales_invoice_for("goods_item_with_ewaybill")

        e_waybill_date = get_datetime("2026-06-05 13:17:16")
        cancelled_on = get_datetime("2026-06-05 11:00:00")

        mark_e_waybill_as_generated(
            si.doctype,
            si.name,
            values={
                "ewaybill": "351002721233",
                "e_waybill_date": str(e_waybill_date),
                "valid_upto": str(get_datetime("2026-06-07 13:17:16")),
            },
        )

        mark_e_waybill_as_cancelled(
            si.doctype,
            si.name,
            values={
                "reason": "Data Entry Mistake",
                "remark": "Manually Cancelled",
                "cancelled_on": str(cancelled_on),
            },
        )

        e_waybill_log = frappe.get_doc("e-Waybill Log", "351002721233")
        self.assertEqual(e_waybill_log.is_cancelled, 1)
        self.assertEqual(e_waybill_log.cancelled_on, cancelled_on)

        self.assertRaisesRegex(
            frappe.ValidationError,
            "has no e-Waybill",
            fetch_e_waybill_data,
            doctype=si.doctype,
            docname=si.name,
        )

    @responses.activate
    def test_get_e_waybill_cancel_data(self):
        """Check if e-waybill cancel data is generated correctly"""
        si = self.create_sales_invoice_for("goods_item_with_ewaybill")
        self._generate_e_waybill(si.name)

        doc = load_doc("Sales Invoice", si.name, "cancel")

        # Validate if e-waybill can be cancelled
        doc.get_onload().get("e_waybill_info", {})["created_on"] = add_to_date(
            get_datetime(),
            days=-3,
            as_datetime=True,
        )

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(e-Waybill can be cancelled only within 24.*)$"),
            EWaybillData(doc).validate_if_ewaybill_can_be_cancelled,
        )

        # assert if get_cancel_data dict equals to request data given in test records
        doc.get_onload().get("e_waybill_info", {}).update(
            {
                "created_on": get_datetime(),
            }
        )

        e_waybill_cancel_data = self.e_waybill_test_data.get("cancel_e_waybill")

        self.assertDictEqual(
            e_waybill_cancel_data.get("request_data"),
            EWaybillData(doc).get_data_for_cancellation(frappe._dict(e_waybill_cancel_data.get("values"))),
        )

    @change_settings(
        "GST Settings",
        {
            "auto_cancel_e_waybill": 1,
            "reason_for_e_waybill_cancellation": "Data Entry Mistake",
        },
    )
    @responses.activate
    def test_auto_cancel_e_waybill_on_si_cancel(self):
        """Test that e-waybill is automatically cancelled when document is cancelled and auto_cancel_e_waybill is enabled"""
        si = self.create_sales_invoice_for("goods_item_with_ewaybill")
        self._generate_e_waybill(si.name)

        ewaybill_log = frappe.get_doc("e-Waybill Log", {"reference_name": si.name})
        self.assertFalse(ewaybill_log.is_cancelled)

        e_waybill_cancel_data = self.e_waybill_test_data.get("cancel_e_waybill")

        self._mock_e_waybill_response(
            data=e_waybill_cancel_data.get("response_data"),
            match_list=[
                matchers.query_string_matcher(e_waybill_cancel_data.get("params")),
                matchers.json_params_matcher(
                    {
                        "ewbNo": e_waybill_cancel_data.get("request_data").get("ewbNo"),
                        "cancelRsnCode": "3",  # Data Entry Mistake
                        "cancelRmrk": "Data Entry Mistake",
                    }
                ),
            ],
        )

        si.reload()
        # run the deferred portal cancel here, so its writes are visible below
        si.cancel()
        auto_cancel_e_invoice_e_waybill(si.name)

        ewaybill_log.reload()
        self.assertTrue(ewaybill_log.is_cancelled)
        self.assertEqual(ewaybill_log.cancel_reason_code, "3")  # Data Entry Mistake
        self.assertEqual(ewaybill_log.cancel_remark, "Data Entry Mistake")

        si.reload()
        self.assertEqual(si.ewaybill, "")
        self.assertEqual(si.e_waybill_status, "Cancelled")

    @change_settings(
        "GST Settings",
        {
            "auto_cancel_e_waybill": 1,
            "reason_for_e_waybill_cancellation": "Data Entry Mistake",
        },
    )
    @responses.activate
    def test_portal_cancel_is_deferred_to_after_commit(self):
        """portal cancel waits for the SI cancel to commit, never runs inside before_cancel."""
        si = self.create_sales_invoice_for("goods_item_with_ewaybill")
        self._generate_e_waybill(si.name)
        si = load_doc("Sales Invoice", si.name, "cancel")

        e_waybill_cancel_data = self.e_waybill_test_data.get("cancel_e_waybill")
        self._mock_e_waybill_response(
            data=e_waybill_cancel_data.get("response_data"),
            match_list=[matchers.query_string_matcher(e_waybill_cancel_data.get("params"))],
        )

        api_calls_before = len(responses.calls)

        with patch.object(frappe.local, "is_ajax", True, create=True):  # from the desk
            cancel_e_waybill_e_invoice(si)

            # nothing cancelled on the portal synchronously
            self.assertEqual(len(responses.calls), api_calls_before)

            # runs once the cancel commits (commit_after_response is inline in tests)
            frappe.db.after_commit.run()

        si.reload()
        self.assertEqual(si.ewaybill, "")
        self.assertEqual(si.e_waybill_status, "Cancelled")
        self.assertFalse(frappe.flags.in_after_response)

    @change_settings(
        "GST Settings",
        {
            "auto_cancel_e_waybill": 1,
            "reason_for_e_waybill_cancellation": "Data Entry Mistake",
        },
    )
    @responses.activate
    def test_portal_cancel_is_enqueued_outside_the_desk(self):
        """not an ajax request (REST, worker): the portal cancel goes to the queue, after commit."""
        si = self.create_sales_invoice_for("goods_item_with_ewaybill")
        self._generate_e_waybill(si.name)
        si = load_doc("Sales Invoice", si.name, "cancel")

        with patch("frappe.enqueue") as mock_enqueue:
            cancel_e_waybill_e_invoice(si)

        mock_enqueue.assert_called_once()
        self.assertEqual(mock_enqueue.call_args.args[0], run_or_report_failure)
        self.assertEqual(mock_enqueue.call_args.kwargs["action"], auto_cancel_e_invoice_e_waybill)
        self.assertTrue(mock_enqueue.call_args.kwargs["enqueue_after_commit"])

    @change_settings("GST Settings", {"auto_cancel_e_waybill": 0})
    @responses.activate
    def test_no_auto_cancel_when_setting_disabled(self):
        """Test that e-waybill is NOT automatically cancelled when auto_cancel_e_waybill is disabled"""
        si = self.create_sales_invoice_for("goods_item_with_ewaybill")
        self._generate_e_waybill(si.name)

        ewaybill_log = frappe.get_doc("e-Waybill Log", {"reference_name": si.name})
        self.assertFalse(ewaybill_log.is_cancelled)

        si.reload()
        si.cancel()

        ewaybill_log.reload()
        self.assertFalse(ewaybill_log.is_cancelled)

        si.reload()
        self.assertNotEqual(si.ewaybill, "")

    def _cancel_and_run_portal_cancel(self, doc):
        """portal cancel is deferred: run it inline, so its writes are visible to the assertions"""
        doc.cancel()
        auto_cancel_e_waybill_for_doc(doc.doctype, doc.name)

    @change_settings(
        "GST Settings",
        {
            "auto_cancel_e_waybill": 1,
            "reason_for_e_waybill_cancellation": "Data Entry Mistake",
            "enable_e_waybill_from_dn": 1,
        },
    )
    @responses.activate
    def test_auto_cancel_e_waybill_on_dn_cancel(self):
        """Test that e-waybill is automatically cancelled when delivery note is cancelled and auto_cancel_e_waybill is enabled"""
        dn = self._create_delivery_note("dn_with_different_gstin")
        dn_test_data = self.e_waybill_test_data.get("dn_with_different_gstin")

        self._generate_e_waybill(dn.name, "Delivery Note", dn_test_data)

        ewaybill_log = frappe.get_doc("e-Waybill Log", {"reference_name": dn.name})
        self.assertFalse(ewaybill_log.is_cancelled)

        e_waybill_cancel_data = self.e_waybill_test_data.get("cancel_e_waybill")

        actual_ewaybill_no = ewaybill_log.name

        cancel_response_data = copy.deepcopy(e_waybill_cancel_data.get("response_data"))
        cancel_response_data["result"]["ewayBillNo"] = actual_ewaybill_no

        self._mock_e_waybill_response(
            data=cancel_response_data,
            match_list=[
                matchers.query_string_matcher(e_waybill_cancel_data.get("params")),
                matchers.json_params_matcher(
                    {
                        "ewbNo": actual_ewaybill_no,
                        "cancelRsnCode": "3",  # Data Entry Mistake
                        "cancelRmrk": "Data Entry Mistake",
                    }
                ),
            ],
        )

        dn.reload()
        dn.cancel()

        amended = frappe.copy_doc(dn)
        amended.update({"amended_from": dn.name, "docstatus": 0})
        amended.insert()
        self.assertIsNone(amended.ewaybill)

        auto_cancel_e_waybill_for_doc(dn.doctype, dn.name)

        ewaybill_log.reload()
        self.assertTrue(ewaybill_log.is_cancelled)
        self.assertEqual(ewaybill_log.cancel_reason_code, "3")  # Data Entry Mistake
        self.assertEqual(ewaybill_log.cancel_remark, "Data Entry Mistake")

        dn.reload()
        self.assertEqual(dn.ewaybill, "")

    @change_settings(
        "GST Settings",
        {
            "auto_cancel_e_waybill": 1,
            "reason_for_e_waybill_cancellation": "Data Entry Mistake",
            "enable_e_waybill_from_pr": 1,
        },
    )
    @responses.activate
    def test_auto_cancel_e_waybill_on_pr_cancel(self):
        """Test that e-waybill is automatically cancelled when purchase receipt is cancelled and auto_cancel_e_waybill is enabled"""
        # Use PI registered supplier data as PR shares same buying address mapping
        pr_test_data = self.e_waybill_test_data.get("pi_data_for_registered_supplier")

        pr = self._create_purchase_receipt("pi_data_for_registered_supplier")

        # Generate e-waybill for Purchase Receipt using PI data (structure matches PR)
        self._generate_e_waybill(pr.name, "Purchase Receipt", pr_test_data)

        ewaybill_log = frappe.get_doc("e-Waybill Log", {"reference_name": pr.name})
        self.assertFalse(ewaybill_log.is_cancelled)

        e_waybill_cancel_data = self.e_waybill_test_data.get("cancel_e_waybill")

        actual_ewaybill_no = ewaybill_log.name

        cancel_response_data = copy.deepcopy(e_waybill_cancel_data.get("response_data"))
        cancel_response_data["result"]["ewayBillNo"] = actual_ewaybill_no

        self._mock_e_waybill_response(
            data=cancel_response_data,
            match_list=[
                matchers.query_string_matcher(e_waybill_cancel_data.get("params")),
                matchers.json_params_matcher(
                    {
                        "ewbNo": actual_ewaybill_no,
                        "cancelRsnCode": "3",  # Data Entry Mistake
                        "cancelRmrk": "Data Entry Mistake",
                    }
                ),
            ],
        )

        pr.reload()
        self._cancel_and_run_portal_cancel(pr)

        ewaybill_log.reload()
        self.assertTrue(ewaybill_log.is_cancelled)
        self.assertEqual(ewaybill_log.cancel_reason_code, "3")  # Data Entry Mistake
        self.assertEqual(ewaybill_log.cancel_remark, "Data Entry Mistake")

        pr.reload()
        self.assertEqual(pr.ewaybill, "")

    @change_settings(
        "GST Settings",
        {
            "auto_cancel_e_waybill": 1,
            "reason_for_e_waybill_cancellation": "Data Entry Mistake",
            "enable_e_waybill_from_pi": 1,
        },
    )
    @responses.activate
    def test_auto_cancel_e_waybill_on_pi_cancel(self):
        """Test that e-waybill is automatically cancelled when purchase invoice is cancelled and auto_cancel_e_waybill is enabled"""
        purchase_invoice_data = self.e_waybill_test_data.get("pi_data_for_registered_supplier")

        pi = create_purchase_invoice(**purchase_invoice_data.get("kwargs"), do_not_submit=True)

        pi.bill_no = "1234"
        pi.submit()

        self._generate_e_waybill(pi.name, "Purchase Invoice", purchase_invoice_data)

        ewaybill_log = frappe.get_doc("e-Waybill Log", {"reference_name": pi.name})
        self.assertFalse(ewaybill_log.is_cancelled)

        e_waybill_cancel_data = self.e_waybill_test_data.get("cancel_e_waybill")

        actual_ewaybill_no = ewaybill_log.name

        cancel_response_data = copy.deepcopy(e_waybill_cancel_data.get("response_data"))
        cancel_response_data["result"]["ewayBillNo"] = actual_ewaybill_no

        self._mock_e_waybill_response(
            data=cancel_response_data,
            match_list=[
                matchers.query_string_matcher(e_waybill_cancel_data.get("params")),
                matchers.json_params_matcher(
                    {
                        "ewbNo": actual_ewaybill_no,
                        "cancelRsnCode": "3",  # Data Entry Mistake
                        "cancelRmrk": "Data Entry Mistake",
                    }
                ),
            ],
        )

        pi.reload()
        self._cancel_and_run_portal_cancel(pi)

        ewaybill_log.reload()
        self.assertTrue(ewaybill_log.is_cancelled)
        self.assertEqual(ewaybill_log.cancel_reason_code, "3")  # Data Entry Mistake
        self.assertEqual(ewaybill_log.cancel_remark, "Data Entry Mistake")

        pi.reload()
        self.assertEqual(pi.ewaybill, "")

    @change_settings(
        "GST Settings",
        {
            "auto_cancel_e_waybill": 1,
            "reason_for_e_waybill_cancellation": "Data Entry Mistake",
            "enable_e_waybill_for_sc": 1,
        },
    )
    @responses.activate
    def test_auto_cancel_e_waybill_on_se_cancel(self):
        """Test that e-waybill is automatically cancelled when stock entry is cancelled and auto_cancel_e_waybill is enabled"""
        se = self._create_stock_entry("stock_entry")
        se_test_data = self.e_waybill_test_data.get("stock_entry")

        self._generate_e_waybill(se.name, "Stock Entry", se_test_data)

        ewaybill_log = frappe.get_doc("e-Waybill Log", {"reference_name": se.name})
        self.assertFalse(ewaybill_log.is_cancelled)

        e_waybill_cancel_data = self.e_waybill_test_data.get("cancel_e_waybill")

        actual_ewaybill_no = ewaybill_log.name

        cancel_response_data = copy.deepcopy(e_waybill_cancel_data.get("response_data"))
        cancel_response_data["result"]["ewayBillNo"] = actual_ewaybill_no

        self._mock_e_waybill_response(
            data=cancel_response_data,
            match_list=[
                matchers.query_string_matcher(e_waybill_cancel_data.get("params")),
                matchers.json_params_matcher(
                    {
                        "ewbNo": actual_ewaybill_no,
                        "cancelRsnCode": "3",  # Data Entry Mistake
                        "cancelRmrk": "Data Entry Mistake",
                    }
                ),
            ],
        )

        se.reload()
        self._cancel_and_run_portal_cancel(se)

        ewaybill_log.reload()
        self.assertTrue(ewaybill_log.is_cancelled)
        self.assertEqual(ewaybill_log.cancel_reason_code, "3")  # Data Entry Mistake
        self.assertEqual(ewaybill_log.cancel_remark, "Data Entry Mistake")

        se.reload()
        self.assertEqual(se.ewaybill, "")

    @change_settings("GST Settings", {"enable_e_waybill_from_asset_movement": 1})
    @responses.activate
    def test_e_waybill_for_asset_movement(self):
        """Test to generate e-waybill for Asset Movement"""
        am_data = self.e_waybill_test_data.get("asset_movement")

        asset_movement = self._create_asset_movement("asset_movement")

        self._generate_e_waybill(asset_movement.name, "Asset Movement", am_data)

        self.assertDocumentEqual(
            {"name": am_data.get("response_data").get("result").get("ewayBillNo")},
            frappe.get_doc("e-Waybill Log", {"reference_name": asset_movement.name}),
        )

        asset_movement = load_doc("Asset Movement", asset_movement.name, "submit")

        e_waybill_info = asset_movement.get("__onload").e_waybill_info

        self.assertEqual(
            e_waybill_info.valid_upto,
            parse_datetime(
                am_data.get("response_data").get("result").get("validUpto"),
                day_first=True,
            ),
        )

    @change_settings(
        "GST Settings",
        {
            "auto_cancel_e_waybill": 1,
            "reason_for_e_waybill_cancellation": "Data Entry Mistake",
            "enable_e_waybill_from_asset_movement": 1,
        },
    )
    @responses.activate
    def test_auto_cancel_e_waybill_on_asset_movement_cancel(self):
        """Test that e-waybill is automatically cancelled when asset movement is cancelled and auto_cancel_e_waybill is enabled"""
        asset_movement = self._create_asset_movement("asset_movement")
        am_test_data = self.e_waybill_test_data.get("asset_movement")

        self._generate_e_waybill(asset_movement.name, "Asset Movement", am_test_data)

        ewaybill_log = frappe.get_doc("e-Waybill Log", {"reference_name": asset_movement.name})
        self.assertFalse(ewaybill_log.is_cancelled)

        e_waybill_cancel_data = self.e_waybill_test_data.get("cancel_e_waybill")

        actual_ewaybill_no = ewaybill_log.name

        cancel_response_data = copy.deepcopy(e_waybill_cancel_data.get("response_data"))
        cancel_response_data["result"]["ewayBillNo"] = actual_ewaybill_no

        self._mock_e_waybill_response(
            data=cancel_response_data,
            match_list=[
                matchers.query_string_matcher(e_waybill_cancel_data.get("params")),
                matchers.json_params_matcher(
                    {
                        "ewbNo": actual_ewaybill_no,
                        "cancelRsnCode": "3",  # Data Entry Mistake
                        "cancelRmrk": "Data Entry Mistake",
                    }
                ),
            ],
        )

        asset_movement.reload()
        self._cancel_and_run_portal_cancel(asset_movement)

        ewaybill_log.reload()
        self.assertTrue(ewaybill_log.is_cancelled)
        self.assertEqual(ewaybill_log.cancel_reason_code, "3")  # Data Entry Mistake
        self.assertEqual(ewaybill_log.cancel_remark, "Data Entry Mistake")

        asset_movement.reload()
        self.assertEqual(asset_movement.ewaybill, "")

    def test_get_source_destination_address_for_stock_entry(self):
        """Test get_source_destination_address function with Stock Entry doctype"""

        # Create a Stock Entry for testing
        se = self._create_stock_entry("stock_entry")

        # Test source address
        source_address = get_source_destination_address(
            doctype="Stock Entry", docname=se.name, address_type="source_address"
        )

        # Verify that the function returns an Address document
        self.assertEqual(source_address.doctype, "Address")
        self.assertIsNotNone(source_address.name)

        # Test destination address
        destination_address = get_source_destination_address(
            doctype="Stock Entry", docname=se.name, address_type="destination_address"
        )

        # Verify that the function returns an Address document
        self.assertEqual(destination_address.doctype, "Address")
        self.assertIsNotNone(destination_address.name)

    def test_get_all_item_details(self):
        """Tests:
        - validate length of GST/HSN Code in items
        - check if item details are generated correctly
        """
        si = create_sales_invoice(do_not_submit=True)
        item_code = si.items[0].item_code

        hsn_codes = frappe.get_file_json(
            frappe.get_app_path("india_compliance", "gst_india", "data", "hsn_codes.json")
        )
        _bulk_insert_hsn_wise_items(hsn_codes)

        for i in range(0, 1000):
            hsn_code = random.choice(hsn_codes).get("hsn_code")
            if hsn_code == "61149090":
                continue

            append_item(
                si,
                frappe._dict(
                    item_code=item_code,
                    item_name=f"Test Item {i}",
                    rate=100,
                    gst_hsn_code=hsn_code,
                ),
            )

        si.save()

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(e-Waybill can only be .* HSN/SAC Codes)$"),
            EWaybillData(si).get_all_item_details,
        )

        # Assert get_all_item_details
        si.items = si.items[:1]
        si.save()

        self.assertListEqual(
            [
                {
                    "item_no": 1,
                    "qty": 1.0,
                    "taxable_amount": 0,
                    "non_taxable_amount": 100.0,
                    "hsn_code": "61149090",
                    "item_name": "Test Trading Goods 1",
                    "uom": "NOS",
                    "cgst_amount": 0,
                    "cgst_rate": 0,
                    "sgst_amount": 0,
                    "sgst_rate": 0,
                    "igst_amount": 0,
                    "igst_rate": 0,
                    "cess_amount": 0,
                    "cess_rate": 0,
                    "cess_non_advol_amount": 0,
                    "cess_non_advol_rate": 0,
                    "tax_rate": 0.0,
                    "total_value": 100.0,
                    "gst_treatment": "Nil-Rated",
                }
            ],
            EWaybillData(si).get_all_item_details(),
        )

        for _ in range(0, 250):
            append_item(si)

        _append_taxes(si, ("CGST", "SGST"))
        si.save()

        self.assertListEqual(
            list(EWaybillData(si).get_all_item_details()),
            [
                {
                    "hsn_code": "61149090",
                    "uom": "NOS",
                    "item_name": "",
                    "cgst_rate": 9.0,
                    "sgst_rate": 9.0,
                    "igst_rate": 0,
                    "cess_rate": 0,
                    "cess_non_advol_rate": 0,
                    "item_no": 1,
                    "qty": 251.0,
                    "taxable_amount": 25100.0,
                    "non_taxable_amount": 0,
                }
            ],
        )

    @responses.activate
    def test_validate_transaction(self):
        """Test validation if ewaybill is already generated for the transaction"""
        e_waybill_data = self.e_waybill_test_data.goods_item_with_ewaybill

        si = self.create_sales_invoice_for("goods_item_with_ewaybill")
        self._generate_e_waybill(si.name)
        si.ewaybill = e_waybill_data.get("response_data").get("result").get("ewayBillNo")

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(e-Waybill already generated.*)$"),
            EWaybillData(si).validate_transaction,
        )

    def test_validate_applicability(self):
        """
        Validates:
        - Required fields
        - Atleast one item with HSN for goods is required
        - Basic transporter details must be present
        - Transaction with Non GST Item is not allowed
        """

        args = self.e_waybill_test_data.get("goods_item_with_ewaybill").get("kwargs")
        args.update({"customer_address": "", "item_code": "_Test Service Item"})
        si = create_sales_invoice(**args, do_not_submit=True)

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(.*is required to generate e-Waybill)$"),
            EWaybillData(si).validate_applicability,
        )

        si.customer_address = "_Test Registered Customer-Billing"
        si.company_address = "Test Address - 1"

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(e-Waybill cannot be generated because all items have.*)$"),
            EWaybillData(si).validate_applicability,
        )

        append_item(
            si,
            frappe._dict({"item_code": "_Test Trading Goods 1", "gst_hsn_code": "61149090"}),
        )
        si.update({"gst_transporter_id": "", "mode_of_transport": ""})

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(Either GST Transporter ID or Mode.*)$"),
            EWaybillData(si).validate_applicability,
        )

        si.update({"gst_transporter_id": "05AAACG2140A1ZL", "mode_of_transport": "Road"})

        si.items[0].gst_treatment = "Taxable"
        si.update(
            {
                "company_gstin": "05AAACG2115R1ZN",
                "billing_address_gstin": "05AAACG2115R1ZN",
            }
        )
        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(.*party GSTIN is same as company GSTIN.*)$"),
            EWaybillData(si).validate_applicability,
        )

    @responses.activate
    def test_validate_if_e_waybill_is_set(self):
        """Test validation if e-waybill not found"""
        si = self.create_sales_invoice_for("goods_item_with_ewaybill")
        self._generate_e_waybill(si.name)

        # validate if ewaybill is set
        si.ewaybill = ""

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(No e-Waybill found for this document)$"),
            EWaybillData(si).validate_if_e_waybill_is_set,
        )

    @responses.activate
    def test_check_e_waybill_validity(self):
        """Test validity before updating the e-waybill"""
        si = self.create_sales_invoice_for("goods_item_with_ewaybill")
        self._generate_e_waybill(si.name)

        doc = load_doc("Sales Invoice", si.name, "submit")
        doc.get_onload().get("e_waybill_info", {})["valid_upto"] = add_to_date(
            get_datetime(),
            days=-2,
            as_datetime=True,
        )

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(e-Waybill cannot be modified after its.*)$"),
            EWaybillData(doc).check_e_waybill_validity,
        )

    @responses.activate
    def test_get_update_vehicle_data(self):
        """Test if vehicle data is generated correctly"""
        si = self.create_sales_invoice_for("goods_item_with_ewaybill")
        self._generate_e_waybill(si.name)

        doc = load_doc("Sales Invoice", si.name, "submit")
        vehicle_info = self.e_waybill_test_data.get("update_vehicle_info")

        doc.vehicle_no = vehicle_info.get("values").get("vehicle_no")

        self.assertDictEqual(
            vehicle_info.get("request_data"),
            EWaybillData(doc).get_update_vehicle_data(frappe._dict(vehicle_info.get("values"))),
        )

    @responses.activate
    def test_get_update_transporter_data(self):
        """Test if transporter data is generated correctly"""
        si = self.create_sales_invoice_for("goods_item_with_ewaybill")
        self._generate_e_waybill(si.name)

        doc = load_doc("Sales Invoice", si.name, "submit")
        transporter_data = self.e_waybill_test_data.get("update_transporter")

        self.assertDictEqual(
            transporter_data.get("request_data"),
            EWaybillData(doc).get_update_transporter_data(frappe._dict(transporter_data.get("values"))),
        )

    @responses.activate
    def test_get_extend_validity_data(self):
        """Test if extend e-waybill validity data is generated correctly"""
        si = self.create_sales_invoice_for("goods_item_with_ewaybill")
        self._generate_e_waybill(si.name)
        doc = load_doc("Sales Invoice", si.name, "submit")

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(e-Waybill can be extended between.*)$"),
            EWaybillData(doc).validate_if_e_waybill_can_be_extend,
        )

        add_to_date(
            get_datetime(),
            hours=8,
            as_datetime=True,
        )

        extend_validity_data = self.e_waybill_test_data.get("extend_validity")
        values = frappe._dict(extend_validity_data.get("values"))

        values.remaining_distance = None

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(Distance is mandatory to extend .*)$"),
            EWaybillData(doc).validate_remaining_distance,
            values,
        )

        values.remaining_distance = 15

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(Remaining distance should be less than or equal to actual .*)$"),
            EWaybillData(doc).validate_remaining_distance,
            values,
        )

        values.remaining_distance = 5
        values.consignment_status = "In Transit"

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(Transit Type is should be one of.*)$"),
            EWaybillData(doc).validate_transit_type,
            values,
        )

        values.consignment_status = "In Movement"

        with time_machine.travel(get_datetime(), tick=False) as traveller:
            traveller.shift(datetime.timedelta(hours=18))

            self.assertDictEqual(
                extend_validity_data.get("request_data"),
                EWaybillData(doc).get_extend_validity_data(values),
            )

    @responses.activate
    def test_schedule_e_waybill_for_extension(self):
        si = self.create_sales_invoice_for("goods_item_with_ewaybill")
        self._generate_e_waybill(si.name)
        doc = load_doc("Sales Invoice", si.name, "submit")

        valid_upto = frappe.db.get_value("e-Waybill Log", doc.ewaybill, "valid_upto")
        scheduled_time = add_to_date(valid_upto, hours=1)

        extend_validity_data = self.e_waybill_test_data.get("extend_validity")
        values = frappe._dict(extend_validity_data.get("values"))

        schedule_ewaybill_for_extension(
            doctype="Sales Invoice",
            docname=si.name,
            values=values,
            scheduled_time=scheduled_time,
        )

        extension_scheduled = frappe.db.get_value("e-Waybill Log", doc.ewaybill, "extension_scheduled")
        self.assertEqual(
            extension_scheduled,
            1,
            "e-waybill should be scheduled for extension",
        )

        with time_machine.travel(scheduled_time.replace().astimezone(pytz.utc), tick=False):
            e_waybills_to_extend = get_e_waybills_to_extend()

            self.assertTrue(
                any(doc.ewaybill == ewaybill.get("e_waybill_number") for ewaybill in e_waybills_to_extend),
                "e-Waybill not found in list of scheduled e-Waybills",
            )

    def test_validate_doctype_for_e_waybill(self):
        """Validate if doctype is supported for e-waybill"""
        purchase_order = create_transaction(doctype="Purchase Order")

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"""^(Purchase Order is not supported for e-Waybill actions)$"""),
            EWaybillData,
            purchase_order,
        )

    @responses.activate
    def test_invoice_update_after_submit(self):
        si = self.create_sales_invoice_for("goods_item_with_ewaybill")
        self._generate_e_waybill(si.name)
        doc = load_doc("Sales Invoice", si.name, "submit")

        doc.group_same_items = True
        doc.save()

        self.assertEqual(
            frappe.parse_json(frappe.message_log[-1]).get("message"),
            "You have already generated e-Waybill/e-Invoice for this document."
            " This could result in mismatch of item details in e-Waybill/e-Invoice with print format.",
        )

    @change_settings("GST Settings", {"enable_e_waybill_from_dn": 1})
    @responses.activate
    def test_e_waybill_for_dn_with_different_gstin(self):
        """Test to generate e-waybill for Delivery Note with different GSTIN"""
        dn_with_different_gstin_data = self.e_waybill_test_data.get("dn_with_different_gstin")
        different_gstin_dn = self._create_delivery_note("dn_with_different_gstin")

        self._generate_e_waybill(different_gstin_dn.name, "Delivery Note", dn_with_different_gstin_data)

        self.assertDocumentEqual(
            {"name": dn_with_different_gstin_data.get("response_data").get("result").get("ewayBillNo")},
            frappe.get_doc("e-Waybill Log", {"reference_name": different_gstin_dn.name}),
        )

        #  Return Note
        is_return_dn_with_different_gstin_data = self.e_waybill_test_data.get(
            "is_return_dn_with_different_gstin"
        )

        return_note = make_return_doc("Delivery Note", different_gstin_dn.name).submit()

        self._generate_e_waybill(return_note.name, "Delivery Note", is_return_dn_with_different_gstin_data)

        self.assertDocumentEqual(
            {
                "name": is_return_dn_with_different_gstin_data.get("response_data")
                .get("result")
                .get("ewayBillNo")
            },
            frappe.get_doc("e-Waybill Log", {"reference_name": return_note.name}),
        )

    @change_settings("GST Settings", {"enable_e_waybill_from_dn": 1})
    @responses.activate
    def test_e_waybill_for_dn_with_same_gstin(self):
        """Test to generate e-waybill for Delivery Note with Same GSTIN"""
        dn_with_same_gstin_data = self.e_waybill_test_data.get("dn_with_same_gstin")
        same_gstin_dn = self._create_delivery_note("dn_with_same_gstin")

        self._generate_e_waybill(same_gstin_dn.name, "Delivery Note", dn_with_same_gstin_data)

        self.assertDocumentEqual(
            {"name": dn_with_same_gstin_data.get("response_data").get("result").get("ewayBillNo")},
            frappe.get_doc("e-Waybill Log", {"reference_name": same_gstin_dn.name}),
        )

        # Return Note
        return_note = make_return_doc("Delivery Note", same_gstin_dn.name)
        return_note.submit()

        is_return_dn_with_same_gstin_data = self.e_waybill_test_data.get("is_return_dn_with_same_gstin")

        self._generate_e_waybill(return_note.name, "Delivery Note", is_return_dn_with_same_gstin_data)

        self.assertDocumentEqual(
            {"name": is_return_dn_with_same_gstin_data.get("response_data").get("result").get("ewayBillNo")},
            frappe.get_doc("e-Waybill Log", {"reference_name": return_note.name}),
        )

    @change_settings("GST Settings", {"enable_e_waybill_from_pi": 1})
    @responses.activate
    def test_e_waybill_for_pi_with_unregistered_supplier(self):
        purchase_invoice_data = self.e_waybill_test_data.get("pi_data_for_unregistered_supplier")
        purchase_invoice = create_purchase_invoice(**purchase_invoice_data.get("kwargs"))

        self._generate_e_waybill(purchase_invoice.name, "Purchase Invoice", purchase_invoice_data)

        self.assertDocumentEqual(
            {"name": purchase_invoice_data.get("response_data").get("result").get("ewayBillNo")},
            frappe.get_doc("e-Waybill Log", {"reference_name": purchase_invoice.name}),
        )

    @change_settings("GST Settings", {"enable_e_waybill_from_pi": 1})
    @responses.activate
    def test_e_waybill_for_registered_purchase(self):
        purchase_invoice_data = self.e_waybill_test_data.get("pi_data_for_registered_supplier")

        purchase_invoice = create_purchase_invoice(**purchase_invoice_data.get("kwargs"), do_not_submit=True)

        purchase_invoice.bill_no = ""

        # Bill No Validation
        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(Bill No is mandatory.*)$"),
            EWaybillData(purchase_invoice).validate_bill_no_for_purchase,
        )

        purchase_invoice.bill_no = "1234"
        purchase_invoice.submit()

        #  Test get_data
        e_waybill_data = EWaybillData(purchase_invoice).get_data()
        test_data = purchase_invoice_data.get("request_data")
        for key, value in e_waybill_data.items():
            self.assertEqual(test_data.get(key), value, f"Mismatch for key '{key}'")

        self._generate_e_waybill(purchase_invoice.name, "Purchase Invoice", purchase_invoice_data)

        # Return Note
        return_note = make_return_doc("Purchase Invoice", purchase_invoice.name)
        return_note.distance = 10
        return_note.vehicle_no = "GJ05DL9009"
        return_note.submit()

        return_pi_data = self.e_waybill_test_data.get("purchase_return_for_registered_supplier")

        self._generate_e_waybill(return_note.name, "Purchase Invoice", return_pi_data)

        self.assertDocumentEqual(
            {"name": return_pi_data.get("response_data").get("result").get("ewayBillNo")},
            frappe.get_doc("e-Waybill Log", {"reference_name": return_note.name}),
        )

    @responses.activate
    def test_gst_error_retry_enabled(self):
        """Test to check if e-waybill status is set to Auto Retry on GST Server Error when Retry e-Invoice / e-Waybill Generation is enabled"""
        si = self.create_sales_invoice_for("goods_item_with_ewaybill")
        self._generate_e_waybill(si.name, test_data=self.e_waybill_test_data.gsp_gst_down_error)

        si = load_doc("Sales Invoice", si.name, "submit")

        self.assertEqual(si.e_waybill_status, "Auto-Retry")
        self.assertEqual(
            frappe.get_cached_value("GST Settings", "GST Settings", "is_retry_einv_ewb_generation_pending"),
            1,
        )
        # next requests fail fast, till the retry run probes again
        self.assertTrue(is_server_down("e-Waybill"))

        retry_ewb_test_date = self.e_waybill_test_data.goods_item_with_ewaybill

        self._mock_e_waybill_response(
            data=retry_ewb_test_date.get("response_data"),
            match_list=[
                matchers.query_string_matcher(retry_ewb_test_date.get("params")),
                matchers.json_params_matcher(retry_ewb_test_date.get("request_data")),
            ],
            replace=True,
        )

        retry_e_invoice_e_waybill_generation()
        si = load_doc("Sales Invoice", si.name, "submit")

        self.assertFalse(is_server_down("e-Waybill"))
        self.assertEqual(si.e_waybill_status, "Generated")
        self.assertEqual(
            si.ewaybill,
            str(retry_ewb_test_date.get("response_data").get("result").get("ewayBillNo")),
        )

    @change_settings("GST Settings", {"enable_retry_einv_ewb_generation": 0})
    @responses.activate
    def test_gst_error_retry_disabled(self):
        """Test to check if e-waybill status is set to Auto Retry on GST Server Error when Retry e-Invoice / e-Waybill Generation is disabled"""
        si = self.create_sales_invoice_for("goods_item_with_ewaybill")
        self._generate_e_waybill(si.name, test_data=self.e_waybill_test_data.gsp_gst_down_error)

        si = load_doc("Sales Invoice", si.name, "submit")

        self.assertEqual(si.e_waybill_status, "Failed")
        self.assertEqual(
            frappe.get_cached_value("GST Settings", "GST Settings", "is_retry_einv_ewb_generation_pending"),
            0,
        )

    @responses.activate
    def test_print_e_waybill(self):
        """
        Fetch latest e-waybill data and generate html and style for e-waybill print
        """
        si = self.create_sales_invoice_for("goods_item_with_ewaybill")
        self._generate_e_waybill(si.name)
        e_waybill_log = frappe.get_doc("e-Waybill Log", {"reference_name": si.name})
        data = frappe.as_json(e_waybill_log)
        get_html_and_style(data)

        e_waybill_log.data = None
        e_waybill_log.is_latest_data = 0
        data = frappe.as_json(e_waybill_log)
        get_html_and_style(data)

    @responses.activate
    def test_e_waybill_for_non_taxable_items(self):
        """
        Test to generate e-waybill for non taxable items
        """
        si = self.create_sales_invoice_for("non_taxable_goods_item")
        test_data = self.e_waybill_test_data.non_taxable_goods_item
        self._generate_e_waybill(si.name, test_data=test_data)

        self.assertDocumentEqual(
            {"name": test_data.get("response_data").get("result").get("ewayBillNo")},
            frappe.get_doc("e-Waybill Log", {"reference_name": si.name}),
        )

    @responses.activate
    @change_settings("GST Settings", {"use_fallback_for_nic": 1, "enable_e_invoice": 1})
    def test_generate_e_waybill_with_irn_with_cancelled_gstin_error_3029_enriched(self):
        """Test error handling for cancelled GSTIN in e-waybill generation with Irn - Enriched API(error 3029)"""

        test_data = self.e_waybill_test_data.get("ewaybill_gstin_error_3029")
        si = create_sales_invoice(
            **test_data.get("kwargs"),
            qty=1000,
            transporter="_Test Common Supplier",
            distance=10,
            mode_of_transport="Road",
            irn="12345678901234567",
        )

        error_response = test_data.get("error_response_enriched")

        responses.add(
            responses.POST,
            BASE_URL + "/test/ei/api/ewaybill",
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
            doc = load_doc("Sales Invoice", si.name, "submit")
            _generate_e_waybill(doc)

        self.assertIn("GSTIN -29AAACI1195H2ZH is inactive or cancelled", str(cm.exception))

    @responses.activate
    @change_settings("GST Settings", {"use_fallback_for_nic": 1, "enable_e_invoice": 1})
    def test_generate_e_waybill_with_irn_ignores_e_waybill_outage(self):
        """e-Waybill with Irn goes to the e-Invoice portal, so an e-Waybill outage shouldn't stop it"""

        test_data = self.e_waybill_test_data.get("ewaybill_gstin_error_3029")
        si = create_sales_invoice(
            **test_data.get("kwargs"),
            qty=1000,
            transporter="_Test Common Supplier",
            distance=10,
            mode_of_transport="Road",
            irn="12345678901234567",
        )

        responses.add(
            responses.POST,
            BASE_URL + "/test/ei/api/ewaybill",
            json=test_data.get("error_response_enriched"),
            status=200,
        )

        responses.add(
            responses.GET,
            BASE_URL + "/test/ei/api/master/syncgstin",
            match=[matchers.query_param_matcher({"gstin": "29AAACI1195H2ZH"})],
            json=test_data.get("sync_gstin_response_inactive"),
            status=200,
        )

        mark_server_down("e-Waybill")

        # error is from the portal, so the request was sent
        with self.assertRaises(frappe.exceptions.ValidationError) as cm:
            _generate_e_waybill(load_doc("Sales Invoice", si.name, "submit"))

        self.assertIn("GSTIN -29AAACI1195H2ZH is inactive or cancelled", str(cm.exception))

    @responses.activate
    @change_settings(
        "GST Settings",
        {"use_fallback_for_nic": 0, "sandbox_mode": 0, "enable_e_invoice": 1},
    )
    def test_generate_e_waybill_with_cancelled_gstin_error_3029_standard(self):
        """Test error handling for cancelled GSTIN in e-waybill generation with Irn - Standard API(error 3029)"""

        test_data = self.e_waybill_test_data.get("ewaybill_gstin_error_3029")
        si = create_sales_invoice(
            **test_data.get("kwargs"),
            qty=1000,
            transporter="_Test Common Supplier",
            distance=10,
            mode_of_transport="Road",
            irn="12345678901234567",
        )

        error_response = test_data.get("error_response_standard")

        responses.add(
            responses.POST,
            BASE_URL + "/standard/ei/api/ewaybill",
            json=error_response,
            status=200,
        )

        sync_gstin_response = test_data.get("sync_gstin_response_inactive")

        responses.add(
            responses.GET,
            BASE_URL + "/standard/ei/api/master/syncgstin",
            match=[matchers.query_param_matcher({"gstin": "29AAACI1195H2ZH"})],
            json=sync_gstin_response,
            status=200,
        )

        frappe.flags.bypass_auth = True
        try:
            with self.assertRaises(frappe.exceptions.ValidationError) as cm:
                doc = load_doc("Sales Invoice", si.name, "submit")
                _generate_e_waybill(doc)
        finally:
            frappe.flags.bypass_auth = False

        self.assertIn("GSTIN -29AAACI1195H2ZH is inactive or cancelled", str(cm.exception))

    @responses.activate
    @change_settings("GST Settings", {"sandbox_mode": 1})
    def test_e_waybill_overseas_customer_with_domestic_shipping(self):
        """Test e-waybill for overseas customer with domestic shipping address.

        When an overseas customer has goods shipped within India the toStateCode should be set based on
        the place of supply, not as 96-Other Countries.
        """
        test_data = self.e_waybill_test_data.get("overseas_customer_domestic_shipping")
        si = self.create_sales_invoice_for("overseas_customer_domestic_shipping")

        e_waybill_data = EWaybillData(si).get_data()

        self.assertEqual(
            e_waybill_data.get("toStateCode"),
            24,
            "toStateCode should be set from place of supply (shipping address state)",
        )

        self.assertEqual(e_waybill_data.get("transactionType"), 2)
        self.assertEqual(e_waybill_data.get("shipToGSTIN"), "02AMBPG7773M002")
        self.assertEqual(e_waybill_data.get("shipToTradeName"), "Test Foreign Customer-1")

        expected_request_data = test_data.get("request_data")
        for key, value in e_waybill_data.items():
            self.assertEqual(expected_request_data.get(key), value, f"Mismatch for key '{key}'")

    @change_settings("GST Settings", {"sandbox_mode": 1})
    def test_e_waybill_ship_to_gstin_urp_for_unregistered_consignee(self):
        """
        shipToGSTIN must be 'URP' when the Ship-To consignee is unregistered.
        """
        si = create_sales_invoice(
            vehicle_no="GJ07DL9009",
            company_address="_Test Indian Registered Company-Billing",
            customer="_Test Registered Customer",
            customer_address="_Test Registered Customer-Billing",
            shipping_address_name="_Test Unregistered Consignee-Shipping",
            is_in_state=1,
            distance=10,
            transporter="_Test Common Supplier",
            mode_of_transport="Road",
            do_not_submit=True,
        )
        si.gst_transporter_id = ""
        si.submit()

        e_waybill_data = EWaybillData(si).get_data()

        self.assertEqual(e_waybill_data.get("transactionType"), 2)
        self.assertNotEqual(e_waybill_data.get("toGstin"), "URP")
        self.assertEqual(e_waybill_data.get("shipToGSTIN"), "URP")
        self.assertTrue(e_waybill_data.get("shipToTradeName"))

    @change_settings("GST Settings", {"sandbox_mode": 1})
    def test_e_waybill_ship_to_gstin_for_transaction_type_4(self):
        # ship to GSTIN is mandatory in transaction type 4.
        si = create_sales_invoice(
            vehicle_no="GJ07DL9009",
            company_address="_Test Indian Registered Company-Billing",
            dispatch_address_name="_Test Indian Registered Company-Shipping",
            customer="_Test Registered Customer",
            customer_address="_Test Registered Customer-Billing",
            shipping_address_name="_Test Unregistered Consignee-Shipping",
            is_in_state=1,
            distance=10,
            transporter="_Test Common Supplier",
            mode_of_transport="Road",
            do_not_submit=True,
        )
        si.gst_transporter_id = ""
        si.submit()

        e_waybill_data = EWaybillData(si).get_data()

        self.assertEqual(e_waybill_data.get("transactionType"), 4)
        self.assertTrue(e_waybill_data.get("shipToGSTIN"))
        self.assertTrue(e_waybill_data.get("shipToTradeName"))

    @change_settings("GST Settings", {"sandbox_mode": 1})
    def test_e_waybill_for_same_bill_to_and_ship_to_gstin(self):
        """
        Two addresses of the same party is a Regular transaction, since NIC rejects
        an e-Waybill where Ship To GSTIN equals Bill To GSTIN. ERROR CODE: 618
        """
        si = create_sales_invoice(
            vehicle_no="GJ07DL9009",
            company_address="_Test Indian Registered Company-Billing",
            customer="_Test Registered Customer",
            customer_address="_Test Registered Customer-Billing",
            # different address, same GSTIN as the billing address
            shipping_address_name="_Test Registered Customer Warehouse-Shipping",
            is_in_state=1,
            distance=10,
            transporter="_Test Common Supplier",
            mode_of_transport="Road",
            do_not_submit=True,
        )
        si.gst_transporter_id = ""
        si.submit()

        e_waybill_data = EWaybillData(si).get_data()

        self.assertEqual(e_waybill_data.get("transactionType"), 1)
        self.assertNotIn("shipToGSTIN", e_waybill_data)
        self.assertNotIn("shipToTradeName", e_waybill_data)

        # goods still move to the shipping address
        self.assertEqual(e_waybill_data.get("toAddr1"), "Test Address - Customer Warehouse")

    @change_settings("GST Settings", {"sandbox_mode": 1})
    def test_e_waybill_for_same_bill_to_and_ship_to_gstin_with_dispatch_from(self):
        """Same party for Bill To and Ship To, with a different Dispatch From."""
        si = create_sales_invoice(
            vehicle_no="GJ07DL9009",
            company_address="_Test Indian Registered Company-Billing",
            dispatch_address_name="_Test Indian Registered Company-Shipping",
            customer="_Test Registered Customer",
            customer_address="_Test Registered Customer-Billing",
            # different address, same GSTIN as the billing address
            shipping_address_name="_Test Registered Customer Warehouse-Shipping",
            is_in_state=1,
            distance=10,
            transporter="_Test Common Supplier",
            mode_of_transport="Road",
            do_not_submit=True,
        )
        si.gst_transporter_id = ""
        si.submit()

        e_waybill_data = EWaybillData(si).get_data()

        self.assertEqual(e_waybill_data.get("transactionType"), 3)
        self.assertNotIn("shipToGSTIN", e_waybill_data)
        self.assertNotIn("shipToTradeName", e_waybill_data)

    @change_settings("GST Settings", {"sandbox_mode": 1})
    def test_e_waybill_ship_to_gstin_for_unregistered_bill_to_and_ship_to(self):
        """
        "URP" denotes a missing GSTIN rather than an identity, so an unregistered
        consignee remains distinct from an unregistered buyer.
        """
        si = create_sales_invoice(
            vehicle_no="GJ07DL9009",
            company_address="_Test Indian Registered Company-Billing",
            customer="_Test Unregistered Customer-1",
            customer_address="_Test Unregistered Customer-1-Billing",
            shipping_address_name="_Test Unregistered Customer-1 Consignee-Shipping",
            is_in_state=1,
            distance=10,
            transporter="_Test Common Supplier",
            mode_of_transport="Road",
            do_not_submit=True,
        )
        si.gst_transporter_id = ""
        si.submit()

        e_waybill_data = EWaybillData(si).get_data()

        self.assertEqual(e_waybill_data.get("toGstin"), "URP")
        self.assertEqual(e_waybill_data.get("transactionType"), 2)
        self.assertEqual(e_waybill_data.get("toAddr1"), "Test Address - Unregistered Customer Consignee")
        self.assertEqual(e_waybill_data.get("shipToGSTIN"), "URP")
        self.assertEqual(e_waybill_data.get("shipToTradeName"), "_Test Unregistered Customer-1")

    @change_settings("GST Settings", {"sandbox_mode": 0})
    def test_ship_to_gstin_gated_by_rollout_date(self):
        day_before_rollout = get_datetime(add_to_date(SHIP_TO_GSTIN_APPLICABLE_DATE, days=-1))
        rollout_date = get_datetime(SHIP_TO_GSTIN_APPLICABLE_DATE)

        # created outside the travel, as only the payload depends on the rollout date
        si = self.create_sales_invoice_for("overseas_customer_domestic_shipping")  # type 2

        # before rollout -> omitted from payload and offline JSON
        with time_machine.travel(day_before_rollout, tick=True):
            data = EWaybillData(si).get_data()
            self.assertEqual(data.get("transactionType"), 2)
            self.assertNotIn("shipToGSTIN", data)
            self.assertNotIn("shipToTradeName", data)

            json_data = EWaybillData(si, for_json=True).get_data()
            self.assertNotIn("shipToGSTIN", json_data)
            self.assertNotIn("shipToTradeName", json_data)

        # on/after rollout -> sent
        with time_machine.travel(rollout_date, tick=False):
            data = EWaybillData(si).get_data()
            self.assertEqual(data.get("transactionType"), 2)
            self.assertTrue(data.get("shipToGSTIN"))
            self.assertTrue(data.get("shipToTradeName"))

            json_data = EWaybillData(si, for_json=True).get_data()
            self.assertTrue(json_data.get("shipToGSTIN"))
            self.assertTrue(json_data.get("shipToTradeName"))

    @change_settings("GST Settings", {"sandbox_mode": 0})
    def test_same_bill_to_and_ship_to_gstin_gated_by_rollout_date(self):
        """Two addresses of the same party stay a Bill To - Ship To transaction until
        Ship To GSTIN is sent, as 618 isn't reachable before that."""
        day_before_rollout = get_datetime(add_to_date(SHIP_TO_GSTIN_APPLICABLE_DATE, days=-1))
        rollout_date = get_datetime(SHIP_TO_GSTIN_APPLICABLE_DATE)

        # created outside the travel, as only the payload depends on the rollout date
        si = create_sales_invoice(
            vehicle_no="GJ07DL9009",
            company_address="_Test Indian Registered Company-Billing",
            customer="_Test Registered Customer",
            customer_address="_Test Registered Customer-Billing",
            shipping_address_name="_Test Registered Customer Warehouse-Shipping",
            is_in_state=1,
            distance=10,
            transporter="_Test Common Supplier",
            mode_of_transport="Road",
            do_not_submit=True,
        )
        si.gst_transporter_id = ""
        si.submit()

        with time_machine.travel(day_before_rollout, tick=True):
            self.assertEqual(EWaybillData(si).get_data().get("transactionType"), 2)

        # on/after rollout -> degrades to Regular. ERROR CODE: 618
        with time_machine.travel(rollout_date, tick=False):
            data = EWaybillData(si).get_data()
            self.assertEqual(data.get("transactionType"), 1)
            self.assertNotIn("shipToGSTIN", data)

            # goods still move to the shipping address
            self.assertEqual(data.get("toAddr1"), "Test Address - Customer Warehouse")

    def test_e_waybill_for_inter_state_sales_return(self):
        """Test e-waybill generation for inter-state sales return.

        For return documents (is_return=1) with inter-state transport,
        the toStateCode should come from bill_to's state number.
        """
        si = create_sales_invoice(
            vehicle_no="GJ07DL9009",
            company_address="_Test Indian Registered Company-Billing",
            customer="_Test Registered Customer",
            customer_address="_Test Registered Customer-Billing-3",
            is_out_state=1,
        )

        credit_note = make_return_doc("Sales Invoice", si.name)
        credit_note.vehicle_no = "GJ07DL9009"
        credit_note.save()
        credit_note.submit()

        e_waybill_data = EWaybillData(credit_note).get_data()

        # For inter-state return, toStateCode should be company's state (bill_to after swap)
        self.assertEqual(
            e_waybill_data.get("toStateCode"),
            24,
            "For inter-state returns, toStateCode should be from bill_to.state_number",
        )

        self.assertEqual(e_waybill_data.get("supplyType"), "I")
        self.assertEqual(e_waybill_data.get("subSupplyType"), 7)

    @change_settings("GST Settings", {"enable_overseas_transactions": 1})
    def test_e_waybill_for_sez_outward_invoice(self):
        si = create_sales_invoice(
            vehicle_no="GJ07DL9009",
            company_address="_Test Indian Registered Company-Billing",
            customer_address="_Test Registered Customer-Billing-1",
            is_out_state=1,
            is_export_with_gst=1,
        )

        e_waybill_data = EWaybillData(si).get_data()

        self.assertEqual(e_waybill_data.get("toStateCode"), 96)
        self.assertEqual(e_waybill_data.get("fromStateCode"), 24)

    @change_settings("GST Settings", {"enable_overseas_transactions": 1})
    def test_e_waybill_for_sez_sales_return(self):
        si = create_sales_invoice(
            vehicle_no="GJ07DL9009",
            company_address="_Test Indian Registered Company-Billing",
            customer_address="_Test Registered Customer-Billing-1",
            is_out_state=1,
            is_export_with_gst=1,
        )

        credit_note = make_return_doc("Sales Invoice", si.name)
        credit_note.vehicle_no = "GJ07DL9009"
        credit_note.save()
        credit_note.submit()

        e_waybill_data = EWaybillData(credit_note).get_data()

        self.assertEqual(e_waybill_data.get("fromStateCode"), 96)
        self.assertEqual(e_waybill_data.get("toStateCode"), 24)

    @change_settings(
        "GST Settings",
        {"enable_e_waybill_for_sc": 1, "enable_overseas_transactions": 1},
    )
    def test_e_waybill_for_sez_stock_entry(self):
        se = make_subcontracting_stock_entry(
            bill_from_address="_Test Indian Registered Company-Billing",
            bill_to_address="_Test Registered Customer-Billing-1",
            vehicle_no="GJ07DL9009",
            base_grand_total=100,
        )

        # reload to trigger onload which sets company_gstin, supplier_gstin
        se = load_doc("Stock Entry", se.name, "submit")

        e_waybill_data = EWaybillData(se).get_data()

        self.assertEqual(e_waybill_data.get("toStateCode"), 96)
        self.assertEqual(e_waybill_data.get("fromStateCode"), 24)
        self.assertEqual(e_waybill_data.get("actToStateCode"), 24)

    @change_settings(
        "GST Settings",
        {"enable_e_waybill_from_pi": 1, "enable_overseas_transactions": 1},
    )
    def test_e_waybill_for_sez_purchase_invoice(self):
        pi = create_purchase_invoice(
            vehicle_no="GJ07DL9009",
            supplier_address="_Test Registered Supplier-Billing-2",
            billing_address="_Test Indian Registered Company-Billing",
            is_out_state=1,
        )

        e_waybill_data = EWaybillData(pi).get_data()

        # bill_from = supplier (SEZ), bill_to = company
        self.assertEqual(e_waybill_data.get("fromStateCode"), 96)
        self.assertEqual(e_waybill_data.get("toStateCode"), 24)
        self.assertEqual(e_waybill_data.get("actFromStateCode"), 24)

    @change_settings(
        "GST Settings",
        {"enable_e_waybill_from_pi": 1, "enable_overseas_transactions": 1},
    )
    def test_e_waybill_for_sez_purchase_return(self):
        pi = create_purchase_invoice(
            vehicle_no="GJ07DL9009",
            supplier_address="_Test Registered Supplier-Billing-2",
            billing_address="_Test Indian Registered Company-Billing",
            is_out_state=1,
        )

        debit_note = make_return_doc("Purchase Invoice", pi.name)
        debit_note.vehicle_no = "GJ07DL9009"
        debit_note.save()
        debit_note.submit()

        e_waybill_data = EWaybillData(debit_note).get_data()

        # return swaps from/to: bill_from = company, bill_to = supplier (SEZ)
        self.assertEqual(e_waybill_data.get("fromStateCode"), 24)
        self.assertEqual(e_waybill_data.get("toStateCode"), 96)
        self.assertEqual(e_waybill_data.get("actToStateCode"), 24)

    # helper functions
    def _generate_e_waybill(self, docname=None, doctype="Sales Invoice", test_data=None):
        """
        Mocks response for generate_e_waybill and get_e_waybill.
        Calls generate_e_waybill function.

        Args:
            doctype (str, optional): Defaults to "Sales Invoice".
            docname (str, optional): Defaults to None.
            test_data (dict, optional): Defaults to None.
        """

        if not test_data:
            test_data = self.e_waybill_test_data.goods_item_with_ewaybill

        # Mock POST response for generate_e_waybill
        self._mock_e_waybill_response(
            data=test_data.get("response_data"),
            match_list=[
                matchers.query_string_matcher(test_data.get("params")),
                matchers.json_params_matcher(test_data.get("request_data")),
            ],
        )

        # Mock GET response for get_e_waybill
        get_e_waybill_test_data = self.e_waybill_test_data.get("get_e_waybill")

        self._mock_e_waybill_response(
            data=get_e_waybill_test_data.get("response_data"),
            match_list=[
                matchers.query_string_matcher(get_e_waybill_test_data.get("request_data")),
            ],
            method="GET",
            api="getewaybill",
        )

        values = frappe._dict(test_data.get("values")) if test_data.get("values") else None

        generate_e_waybill(doctype=doctype, docname=docname, values=values)

    def _mock_e_waybill_response(self, data, match_list, method="POST", api=None, replace=False):
        """
        Mock e-waybill response for given data and match_list

        Args:
            data (dict): Expected Response data
            match_list (list): List of matchers. Response will be mocked only if all matchers are satisfied.
                eg, [
                    matchers.query_string_matcher(params),
                    matchers.json_params_matcher(request_data),
                ]

            method (str, optional): HTTP method. Defaults to "POST".
            api (str, optional): API name. Defaults to None.
            replace (bool, optional): Replace existing mock response. Defaults to False.

        """
        base_api = "/test/ewb/ewayapi/"
        api = base_api if not api else f"{base_api}{api}"
        url = BASE_URL + api

        response_method = responses.GET if method == "GET" else responses.POST
        # responses.add or responses.replace
        getattr(responses, "replace" if replace else "add")(
            response_method,
            url,
            json=data,
            match=match_list,
            status=200,
        )

    def create_sales_invoice_for(self, test_case):
        """Generate Sales Invoice to test e-Waybill functionalities"""
        # update kwargs to process invoice
        invoice_args = self.e_waybill_test_data.get(test_case).get("kwargs")
        invoice_args.update(
            {
                # used this supplier to match the mocked response without `transporterId`
                "transporter": "_Test Transporter Without GST ID",
                "distance": 10,
                "mode_of_transport": "Road",
            }
        )

        # set date and time in mocked response data according to the api response
        update_dates_for_test_data(self.e_waybill_test_data)

        si = create_sales_invoice(**invoice_args, do_not_submit=True)
        si.submit()

        return si

    def _create_delivery_note(self, test_case):
        """Generate Delivery Note to test e-Waybill functionalities"""
        doc_args = self.e_waybill_test_data.get(test_case).get("kwargs")
        doc_args.update({"doctype": "Delivery Note"})

        delivery_note = create_transaction(**doc_args)
        return delivery_note

    def _create_stock_entry(self, test_case):
        """Generate Stock Entry to test e-Waybill functionalities"""
        doc_args = frappe._dict(self.e_waybill_test_data.get(test_case).get("kwargs"))
        if doc_args.get("purpose") == "Send to Subcontractor":
            return make_subcontracting_stock_entry(
                fg_item=SUBCONTRACTING_TEST_FINISHED_ITEM_TG,
                **doc_args,
            )

        doc_args["doctype"] = "Stock Entry"
        return create_transaction(**doc_args)

    def _create_asset_movement(self, test_case):
        """Generate Asset Movement to test e-Waybill functionalities"""
        doc_args = self.e_waybill_test_data.get(test_case).get("kwargs")

        # Assets are auto-named, so the fixture can only be resolved at runtime
        doc = create_asset_movement(asset=get_test_asset(), do_not_save=True, **doc_args)
        _append_taxes(doc, ["CGST", "SGST"], rate=9)
        doc.insert()
        doc.submit()

        return doc

    def _create_purchase_receipt(self, test_case):
        """Generate Purchase Receipt to test e-Waybill functionalities"""
        doc_args = self.e_waybill_test_data.get(test_case).get("kwargs")
        doc_args.update({"doctype": "Purchase Receipt"})

        purchase_receipt = create_transaction(**doc_args)
        return purchase_receipt

    @change_settings("GST Settings", {"enable_e_waybill_for_sc": 1})
    @responses.activate
    def test_e_waybill_for_stock_entry(self):
        """Test to generate e-waybill for Stock Entry"""
        se_data = self.e_waybill_test_data.get("stock_entry")

        stock_entry = self._create_stock_entry("stock_entry")

        self._generate_e_waybill(stock_entry.name, "Stock Entry", se_data)

        self.assertDocumentEqual(
            {"name": se_data.get("response_data").get("result").get("ewayBillNo")},
            frappe.get_doc("e-Waybill Log", {"reference_name": stock_entry.name}),
        )

        stock_entry = load_doc("Stock Entry", stock_entry.name, "submit")

        e_waybill_info = stock_entry.get("__onload").e_waybill_info

        self.assertEqual(
            e_waybill_info.valid_upto,
            parse_datetime(
                se_data.get("response_data").get("result").get("validUpto"),
                day_first=True,
            ),
        )

    @change_settings("GST Settings", {"enable_e_waybill_for_sc": 1})
    @responses.activate
    def test_e_waybill_for_stock_entry_same_gstin(self):
        """Test to generate e-waybill for Stock Entry with same gstin"""
        se_data = self.e_waybill_test_data.get("stock_entry_with_same_gstin")

        stock_entry = self._create_stock_entry("stock_entry_with_same_gstin")

        self._generate_e_waybill(stock_entry.name, "Stock Entry", se_data)

        self.assertDocumentEqual(
            {"name": se_data.get("response_data").get("result").get("ewayBillNo")},
            frappe.get_doc("e-Waybill Log", {"reference_name": stock_entry.name}),
        )

        stock_entry = load_doc("Stock Entry", stock_entry.name, "submit")

        e_waybill_info = stock_entry.get("__onload").e_waybill_info

        self.assertEqual(
            e_waybill_info.valid_upto,
            parse_datetime(
                se_data.get("response_data").get("result").get("validUpto"),
                day_first=True,
            ),
        )


def update_dates_for_test_data(test_data):
    """Update dates in test data"""

    today_date = format_date(today(), DATE_FORMAT)
    current_datetime = now_datetime().strftime(DATETIME_FORMAT)
    next_day_datetime = add_to_date(get_datetime(), days=1).strftime(DATETIME_FORMAT)

    # Iterate over dict like { 'goods_item_with_ewaybill' : {...}}
    for key, value in test_data.items():
        if not value.get("response_data") and not value.get("request_data"):
            continue

        response_request = value.get("request_data")
        response_result = value.get("response_data", {}).get("result", {})

        for k in response_result.keys():
            if k == "ewayBillDate":
                response_result.update({k: current_datetime})
            if k == "validUpto":
                response_result.update({k: next_day_datetime})
            if k == "transUpdateDate":
                response_result.update({k: current_datetime})
            if k == "vehUpdateDate":
                response_result.update({k: current_datetime})
            if k == "cancelDate":
                response_result.update({k: current_datetime})
            if k == "docDate":
                response_result.update({k: today_date})
            if k == "updatedDate":
                response_result.update({k: current_datetime})

        if "docDate" in response_request:
            response_request.update({"docDate": today_date})

        if key == "get_e_waybill":
            for v in response_result.get("VehiclListDetails"):
                v.update({"enteredDate": current_datetime})


def _bulk_insert_hsn_wise_items(hsn_codes):
    frappe.db.bulk_insert(
        "Item",
        [
            "name",
            "item_code",
            "item_name",
            "creation",
            "modified",
            "owner",
            "modified_by",
            "gst_hsn_code",
            "description",
            "item_group",
            "stock_uom",
        ],
        [
            [
                code["hsn_code"],
                code["hsn_code"],
                "Test Item " + str(idx),
                get_datetime(),
                get_datetime(),
                frappe.session.user,
                frappe.session.user,
                code["hsn_code"],
                code["description"],
                ("Services" if code["hsn_code"][:2] == SERVICE_HSN_PREFIX else "Products"),
                "Nos",
            ]
            for idx, code in enumerate(hsn_codes, 13000)
        ],
        ignore_duplicates=True,
        chunk_size=251,
    )


def with_intrastate_config(config_rows):
    """Decorator to set intrastate e-Waybill threshold config on the cached GST Settings.

    Modifies the cached doc in-place before the test and restores it after.

    Usage::

        @with_intrastate_config(
            [
                {"state": "Gujarat", "intrastate_applicable": 1, "intrastate_threshold": 100000},
            ]
        )
        def test_something(self): ...
    """
    from functools import wraps

    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            gst_settings = frappe.get_cached_doc("GST Settings")
            original_rows = list(gst_settings.get("e_waybill_threshold_for_intrastate") or [])

            gst_settings.set("e_waybill_threshold_for_intrastate", [])
            for row in config_rows:
                gst_settings.append("e_waybill_threshold_for_intrastate", row)

            try:
                return func(*args, **kwargs)
            finally:
                gst_settings.set("e_waybill_threshold_for_intrastate", original_rows)

        return wrapper

    return decorator


class TestEWaybillThreshold(IntegrationTestCase):
    """Tests for state-wise e-Waybill threshold configuration (PR #3968)"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        frappe.db.set_single_value(
            "GST Settings",
            {
                "enable_e_waybill": 1,
                "e_waybill_threshold": 50000,
            },
        )

    @with_intrastate_config(
        [
            {
                "state": "Gujarat",
                "intrastate_applicable": 1,
                "intrastate_threshold": 100000,
            }
        ]
    )
    def test_inter_state_supply_returns_default_threshold(self):
        """Inter-state supply should always return the default e_waybill_threshold."""
        si = create_sales_invoice(
            is_out_state=True,
            rate=100,
            customer="_Test Registered Customer",
            customer_address="_Test Registered Customer-Billing-3",
            company_address="_Test Indian Registered Company-Billing",
            do_not_submit=True,
        )

        gst_settings = frappe.get_cached_doc("GST Settings")
        threshold = _get_e_waybill_threshold(si, gst_settings)
        self.assertEqual(threshold, gst_settings.e_waybill_threshold)

    @with_intrastate_config([])
    def test_intra_state_no_state_config_returns_default_threshold(self):
        """Intra-state supply with no state config should fall back to default threshold."""
        si = create_sales_invoice(
            is_in_state=True,
            rate=100,
            company_address="_Test Indian Registered Company-Billing",
            do_not_submit=True,
        )

        gst_settings = frappe.get_cached_doc("GST Settings")
        threshold = _get_e_waybill_threshold(si, gst_settings)
        self.assertEqual(threshold, gst_settings.e_waybill_threshold)

    @with_intrastate_config(
        [
            {
                "state": "Gujarat",
                "intrastate_applicable": 1,
                "intrastate_threshold": 100000,
            }
        ]
    )
    def test_intra_state_with_custom_threshold(self):
        """Intra-state supply with state config should return configured threshold."""
        si = create_sales_invoice(
            is_in_state=True,
            rate=100,
            company_address="_Test Indian Registered Company-Billing",
            do_not_submit=True,
        )

        threshold = _get_e_waybill_threshold(si)
        self.assertEqual(threshold, 100000)

    @with_intrastate_config(
        [
            {
                "state": "Gujarat",
                "intrastate_applicable": 0,
                "intrastate_threshold": 50000,
            }
        ]
    )
    def test_intra_state_not_applicable_returns_none(self):
        """Intra-state supply where intrastate_applicable is False should return None."""
        si = create_sales_invoice(
            is_in_state=True,
            rate=100,
            company_address="_Test Indian Registered Company-Billing",
            do_not_submit=True,
        )

        threshold = _get_e_waybill_threshold(si)
        self.assertIsNone(threshold)

    @with_intrastate_config(
        [
            {
                "state": "Gujarat",
                "intrastate_applicable": 1,
                "intrastate_threshold": 50000,
            }
        ]
    )
    def test_is_e_waybill_applicable_intra_state_threshold_met(self):
        """Intra-state with threshold met and state config present should be applicable."""
        si = create_sales_invoice(
            is_in_state=True,
            rate=100000,
            company_address="_Test Indian Registered Company-Billing",
        )

        self.assertTrue(is_e_waybill_applicable(si))

    @with_intrastate_config(
        [
            {
                "state": "Gujarat",
                "intrastate_applicable": 1,
                "intrastate_threshold": 50000,
            }
        ]
    )
    def test_is_e_waybill_applicable_intra_state_threshold_not_met(self):
        """Intra-state with threshold NOT met should not be applicable."""
        si = create_sales_invoice(
            is_in_state=True,
            rate=100,
            company_address="_Test Indian Registered Company-Billing",
        )

        self.assertFalse(is_e_waybill_applicable(si))

    @with_intrastate_config(
        [
            {
                "state": "Gujarat",
                "intrastate_applicable": 0,
                "intrastate_threshold": 50000,
            }
        ]
    )
    def test_is_e_waybill_not_applicable_intra_state_disabled(self):
        """Intra-state with intrastate_applicable=False should not be applicable."""
        si = create_sales_invoice(
            is_in_state=True,
            rate=100000,
            company_address="_Test Indian Registered Company-Billing",
        )

        self.assertFalse(is_e_waybill_applicable(si))

    @with_intrastate_config([])
    def test_is_e_waybill_applicable_inter_state_threshold_met(self):
        """Inter-state with threshold met should use default threshold and be applicable."""
        si = create_sales_invoice(
            is_out_state=True,
            rate=100000,
            customer="_Test Registered Customer",
            customer_address="_Test Registered Customer-Billing-3",
            company_address="_Test Indian Registered Company-Billing",
        )

        self.assertTrue(is_e_waybill_applicable(si))


class TestSubcontractingInwardEWaybill(IntegrationTestCase):
    """e-Waybill data for Subcontracting Delivery and Return Raw Material to Customer.

    Both are outward movements (company to customer) on a Delivery Challan with
    sub supply type "Others" plus a description, and the taxable value includes
    the customer-provided material value.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        frappe.db.set_single_value(
            "GST Settings",
            {"enable_api": 1, "enable_e_waybill": 1, "enable_e_waybill_for_sc": 1},
        )

    def setUp(self):
        super().setUp()
        clear_server_down("e-Invoice", "e-Waybill")

    @staticmethod
    def _set_transport_details(stock_entry, sub_supply_desc):
        update_transaction(
            stock_entry,
            frappe._dict(
                {
                    "transporter": None,
                    "gst_transporter_id": None,
                    "vehicle_no": "GJ07DL9009",
                    "distance": 10,
                    "lr_no": None,
                    "lr_date": None,
                    "mode_of_transport": "Road",
                    "gst_vehicle_type": "Regular",
                    "sub_supply_type": "Others",
                    "sub_supply_desc": sub_supply_desc,
                }
            ),
        )
        stock_entry.reload()
        # onload populates the virtual company_gstin / supplier_gstin fields the
        # e-Waybill data builder reads (mirrors the form-load context).
        stock_entry.run_method("onload")

    def _assert_outward_to_customer(self, data, sub_supply_desc, stock_entry):
        # Outward Delivery Challan with sub supply type "Others" + description.
        self.assertEqual(data["supplyType"], "O")
        self.assertEqual(data["subSupplyType"], SUB_SUPPLY_TYPES["Others"])
        self.assertEqual(data["subSupplyDesc"], sub_supply_desc)
        self.assertEqual(data["docType"], "CHL")
        # Two distinct parties (job worker -> principal). The company -> customer
        # address direction with real GSTINs is asserted in
        # test_subcontracting_transaction; sandbox mode here rewrites GSTINs by
        # position, so only their distinctness is meaningful.
        self.assertTrue(data["fromGstin"])
        self.assertTrue(data["toGstin"])
        self.assertNotEqual(data["fromGstin"], data["toGstin"])
        # Trade names are not rewritten in sandbox: consignor is the company
        # (job worker), consignee is the customer (principal).
        customer_name = frappe.db.get_value(
            "Subcontracting Inward Order", stock_entry.subcontracting_inward_order, "customer_name"
        )
        self.assertEqual(data["fromTrdName"], stock_entry.company)
        self.assertEqual(data["toTrdName"], customer_name)

    def test_e_waybill_data_for_subcontracting_delivery(self):
        delivery = make_subcontracting_inward_delivery()
        self._set_transport_details(delivery, "Job Work Delivery")

        data = EWaybillData(delivery).get_data()

        self._assert_outward_to_customer(data, "Job Work Delivery", delivery)

        # Taxable value carries the customer-provided material value, so the
        # e-Waybill total exceeds the bare Stock Entry amount.
        ewb_taxable = sum(flt(item["taxableAmount"]) for item in data["itemList"])
        se_amount = sum(flt(item.amount) for item in delivery.items)
        self.assertGreater(ewb_taxable, se_amount)
        self.assertEqual(
            ewb_taxable,
            sum(flt(item.taxable_value) for item in delivery.items),
        )

    def test_e_waybill_data_for_return_raw_material(self):
        rm_return = make_subcontracting_inward_rm_return()
        self._set_transport_details(rm_return, "Return Raw Material")

        data = EWaybillData(rm_return).get_data()

        self._assert_outward_to_customer(data, "Return Raw Material", rm_return)

        # e-Waybill value equals the customer's declared material value.
        ewb_taxable = sum(flt(item["taxableAmount"]) for item in data["itemList"])
        self.assertEqual(
            ewb_taxable,
            sum(flt(item.taxable_value) for item in rm_return.items),
        )


class TestEWaybillLookup(IntegrationTestCase):
    """link_matching_e_waybill: pick this doc's live e-Waybill out of a day's list"""

    def lookup(self, portal_rows, docname="SINV-TEST", doctype="Sales Invoice", **fields):
        doc = frappe._dict(doctype=doctype, name=docname, **fields)

        with (
            patch.object(EWaybillAPI, "create") as create,
            patch(
                "india_compliance.gst_india.utils.e_waybill.log_and_process_e_waybill_generation"
            ) as log_generation,
        ):
            create.return_value.get_e_waybills_by_date.return_value = portal_rows
            linked = link_matching_e_waybill(doc, "2026-01-05")
            date_sent = create.return_value.get_e_waybills_by_date.call_args.args[0]

        return linked, log_generation, date_sent

    def test_links_the_row_for_this_doc(self):
        linked, log_generation, date_sent = self.lookup(
            [
                {
                    "docNo": "OTHER-DOC",
                    "status": "ACT",
                    "ewbNo": 999,
                    "ewbDate": "05/01/2026",
                    "docDate": "05/01/2026",
                },
                {
                    "docNo": "SINV-TEST",
                    "status": "ACT",
                    "ewbNo": 123,
                    "ewbDate": "05/01/2026",
                    "docDate": "05/01/2026",
                },
            ]
        )

        self.assertTrue(linked)
        self.assertEqual(date_sent, "05/01/2026")  # the portal wants dd/mm/yyyy

        result = log_generation.call_args.args[1]
        self.assertEqual(result["ewayBillNo"], 123)
        self.assertEqual(result["ewayBillDate"], "05/01/2026")

    def test_ignores_a_cancelled_e_waybill(self):
        linked, log_generation, _ = self.lookup(
            [
                {
                    "docNo": "SINV-TEST",
                    "status": "CNL",
                    "ewbNo": 123,
                    "ewbDate": "05/01/2026",
                    "docDate": "05/01/2026",
                }
            ]
        )

        self.assertFalse(linked)
        log_generation.assert_not_called()

    def test_ignores_another_docs_e_waybill(self):
        linked, log_generation, _ = self.lookup(
            [
                {
                    "docNo": "OTHER-DOC",
                    "status": "ACT",
                    "ewbNo": 999,
                    "ewbDate": "05/01/2026",
                    "docDate": "05/01/2026",
                }
            ]
        )

        self.assertFalse(linked)
        log_generation.assert_not_called()

    def test_nothing_on_the_portal_that_day(self):
        linked, log_generation, _ = self.lookup([])

        self.assertFalse(linked)
        log_generation.assert_not_called()

    def test_purchase_invoice_matches_on_bill_no(self):
        # a purchase goes out under the supplier's bill no
        linked, log_generation, _ = self.lookup(
            [{"docNo": "SUP/778", "status": "ACT", "ewbNo": 123, "ewbDate": "05/01/2026"}],
            docname="PINV-TEST",
            doctype="Purchase Invoice",
            bill_no="SUP/778",
        )

        self.assertTrue(linked)
        self.assertEqual(log_generation.call_args.args[1]["ewayBillNo"], 123)

    def test_purchase_return_matches_on_our_name(self):
        # a return goes out under our name
        linked, _, _ = self.lookup(
            [{"docNo": "PINV-RET", "status": "ACT", "ewbNo": 456, "ewbDate": "05/01/2026"}],
            docname="PINV-RET",
            doctype="Purchase Invoice",
            bill_no="SUP/778",
            is_return=1,
        )

        self.assertTrue(linked)

    def test_empty_day_is_an_empty_list(self):
        # portal errors on a day with none, callers should just see []
        with patch.object(EWaybillAPI, "__init__", return_value=None):
            api = EWaybillAPI()

        def portal_says(message):
            return lambda *args, **kwargs: api.process_response(frappe._dict(success=False, message=message))

        rows = [{"docNo": "SINV-TEST", "status": "ACT"}]
        with patch.object(api, "get", return_value=rows):
            self.assertEqual(api.get_e_waybills_by_date("05/01/2026"), rows)

        frappe.clear_messages()
        with patch.object(api, "get", side_effect=portal_says("No record found")):
            self.assertEqual(api.get_e_waybills_by_date("05/01/2026"), [])

        self.assertFalse(frappe.get_message_log())

        with patch.object(api, "get", side_effect=portal_says("Invalid date format")):
            self.assertRaises(frappe.ValidationError, api.get_e_waybills_by_date, "05/01/2026")

    def test_empty_day_on_standard_api(self):
        # standard api sends code 418 instead of the message
        with patch.object(StandardEWaybillAPI, "__init__", return_value=None):
            api = StandardEWaybillAPI()

        def portal_says(code):
            error = base64.b64encode(json.dumps({"errorCodes": code}).encode()).decode()
            return lambda *args, **kwargs: api.process_response(frappe._dict(status=0, error=error))

        with patch.object(api, "get", side_effect=portal_says("418")):
            self.assertEqual(api.get_e_waybills_by_date("05/01/2026"), [])

        with patch.object(api, "get", side_effect=portal_says("105")):
            self.assertRaises(frappe.ValidationError, api.get_e_waybills_by_date, "05/01/2026")


class TestEWaybill604Recovery(IntegrationTestCase):
    """604 means the portal already made it, most likely a generate that timed out"""

    MODULE = "india_compliance.gst_india.utils.e_waybill"

    def generate(self, linked=False, throw=True, posting_date="2026-01-05"):
        """run _generate_e_waybill against a portal that answers 604"""
        doc = frappe._dict(doctype="Sales Invoice", name="SINV-TEST", ewaybill="", posting_date=posting_date)
        portal = MagicMock()
        portal.generate_e_waybill.return_value = frappe._dict(
            error_code="604", error_message="E-way bill(s) are already generated"
        )

        with (
            patch(f"{self.MODULE}.EWaybillData"),
            patch.object(EWaybillAPI, "create", return_value=portal),
            patch(f"{self.MODULE}.link_matching_e_waybill", return_value=linked) as link,
            patch(f"{self.MODULE}.notify_user") as notify,
            patch(f"{self.MODULE}.rollback_and_set_ewaybill_status") as set_failed,
            patch("frappe.log_error") as log_error,
        ):
            raised = None
            try:
                _generate_e_waybill(doc, throw=throw)
            except frappe.ValidationError as e:
                raised = e

            return frappe._dict(
                link=link, notify=notify, set_failed=set_failed, log_error=log_error, raised=raised
            )

    def test_linked_e_waybill_is_reported_as_success(self):
        run = self.generate(linked=True)

        self.assertIsNone(run.raised)
        run.set_failed.assert_not_called()
        run.log_error.assert_not_called()
        self.assertIn("already generated", run.notify.call_args.args[0])
        self.assertEqual(run.notify.call_args.kwargs["indicator"], "green")

    def test_searches_the_doc_date_and_today(self):
        # a delayed retry may run on a later day than the generate that timed out
        run = self.generate(linked=False)

        searched = {call.args[1] for call in run.link.call_args_list}
        self.assertIn(getdate("2026-01-05"), searched)
        self.assertIn(getdate(), searched)

    def test_no_match_is_logged_and_raised(self):
        run = self.generate(linked=False)

        self.assertIn("already generated", str(run.raised))
        run.set_failed.assert_called_once()

        # deferred, so the log survives the rollback on the failure path
        self.assertTrue(run.log_error.call_args.kwargs["defer_insert"])
        self.assertEqual(run.log_error.call_args.kwargs["reference_name"], "SINV-TEST")

    def test_no_match_is_swallowed_on_the_auto_retry_path(self):
        run = self.generate(linked=False, throw=False)

        self.assertIsNone(run.raised)
        # still logged, so an orphan at the portal is never silent
        run.log_error.assert_called_once()
