# Copyright (c) 2024, Resilient Tech and Contributors
# See license.txt

from unittest.mock import ANY, patch

import frappe
from erpnext.controllers.sales_and_purchase_return import make_return_doc
from frappe.tests import IntegrationTestCase, change_settings
from frappe.utils import add_days, add_months, flt, get_last_day, get_quarter_start, getdate

from india_compliance.gst_india.api_classes.taxpayer_returns import GSTR1API
from india_compliance.gst_india.doctype.gst_return_log.gst_return_log import (
    GSTReturnLog,
    get_gst_return_log,
    process_gstr_1_returns_info,
)
from india_compliance.gst_india.doctype.gst_settings.gst_settings import GSTSettings
from india_compliance.gst_india.doctype.gstin.gstin import get_gstr_1_filed_upto
from india_compliance.gst_india.doctype.gstr_1.gstr_1 import (
    GSTR1,
    get_journal_entries,
    make_journal_entry,
    mark_as_unfiled,
    perform_gstr1_action,
)
from india_compliance.gst_india.doctype.gstr_1.gstr_1_export import (
    GovExcel,
    _filter_data_by_sections,
    _get_excel_sheet_names,
    _get_gov_filename,
    _get_selected_sections,
)
from india_compliance.gst_india.utils import MONTHS, get_period
from india_compliance.gst_india.utils.exporter import ExcelExporter
from india_compliance.gst_india.utils.gstr_1 import (
    JSON_CATEGORY_EXCEL_CATEGORY_MAPPING,
    JsonKey,
    SheetName,
    SubCategory,
)
from india_compliance.gst_india.utils.tests import create_sales_invoice

# Every JsonKey value that maps to a sheet in JSON_CATEGORY_EXCEL_CATEGORY_MAPPING.
# sec_sum is excluded (no sheet mapping). Used for exhaustive template checks.
GOV_EXCEL_SECTIONS = frozenset(
    key.value for key in JsonKey if key.value in JSON_CATEGORY_EXCEL_CATEGORY_MAPPING
)


class TestGSTR1(IntegrationTestCase):
    company = "_Test Indian Registered Company"
    company_gstin = "24AAQCA8719H1ZC"

    def setUp(self):
        for doctype in ("Sales Invoice", "Journal Entry"):
            frappe.db.delete(doctype, filters={"company": self.company})

        today = getdate()
        self.month_or_quarter = MONTHS[today.month - 1]
        self.year = str(today.year)

    def get_journal_entry_rows(self):
        je_details = get_journal_entries(self.month_or_quarter, self.year, self.company, "Monthly")
        return (je_details or {}).get("data") or []

    def create_reverse_charge_invoice(self, qty=2, rate=1000):
        return create_sales_invoice(
            customer="_Test Registered Customer",
            item_code="_Test Trading Goods 1",
            qty=qty,
            rate=rate,
            is_reverse_charge=1,
            is_in_state_rcm=1,
        )

    @change_settings("GST Settings", {"enable_reverse_charge_in_sales": 1})
    def test_partial_credit_note_nets_against_invoice(self):
        """An RCM invoice and a partial credit note land on the same account_head with opposite
        signs. The suggested JE must net them into a single debit-or-credit row, never both."""
        invoice = self.create_reverse_charge_invoice(qty=2, rate=1000)

        credit_note = make_return_doc("Sales Invoice", invoice.name)
        credit_note.items[0].qty = -1  # return half of it
        credit_note.save().submit()

        rows = self.get_journal_entry_rows()

        # 2000 taxable - 1000 returned = 1000 net @ 9%: the liability moves off the output
        # account and onto the reverse charge account, so one is debited and the other credited
        amounts = {
            row["account"]: (
                flt(row["debit_in_account_currency"]),
                flt(row["credit_in_account_currency"]),
            )
            for row in rows
        }
        self.assertEqual(amounts["Output Tax CGST - _TIRC"], (90.0, 0.0))
        self.assertEqual(amounts["Output Tax CGST RCM - _TIRC"], (0.0, 90.0))

        journal_entry = make_journal_entry(
            self.company,
            self.company_gstin,
            self.month_or_quarter,
            self.year,
            rows,
            frappe._dict(posting_date=getdate(), auto_submit=1),
        )
        self.assertTrue(journal_entry)
        self.assertEqual(frappe.db.get_value("Journal Entry", journal_entry, "docstatus"), 1)

    @change_settings("GST Settings", {"enable_reverse_charge_in_sales": 1})
    def test_fully_reversed_invoice_suggests_nothing(self):
        """A credit note that fully reverses the invoice nets to zero — there is no liability to
        adjust, and a 0/0 row would be rejected by Journal Entry."""
        invoice = self.create_reverse_charge_invoice()

        credit_note = make_return_doc("Sales Invoice", invoice.name)
        credit_note.save().submit()

        rows = self.get_journal_entry_rows()
        self.assertEqual(rows, [])

    @change_settings("GST Settings", {"enable_gstr_1_api": 0})
    def test_recompute_replaces_stored_books(self):
        invoice = create_sales_invoice(customer="_Test Registered Customer")

        gstr1 = frappe.get_doc("GSTR-1")
        gstr1.update(
            {
                "company": self.company,
                "company_gstin": self.company_gstin,
                "month_or_quarter": self.month_or_quarter,
                "year": self.year,
                "filing_preference": "Monthly",
            }
        )
        log_name = f"GSTR1-{get_period(self.month_or_quarter, self.year)}-{self.company_gstin}"
        books_file_filters = {
            "attached_to_doctype": "GST Return Log",
            "attached_to_name": log_name,
            "attached_to_field": "books",
        }

        gstr1.generate_gstr1()
        generated_file = frappe.db.get_value("File", books_file_filters)
        self.assertTrue(generated_file)

        gstr1.recompute_books()

        self.assertFalse(frappe.db.exists("File", generated_file))
        self.assertTrue(frappe.db.exists("File", books_file_filters))

        books = frappe.get_doc("GST Return Log", log_name).get_json_for("books")
        self.assertIn(invoice.name, frappe.as_json(books))

    @change_settings("GST Settings", {"compare_unfiled_data": 1})
    @patch.object(GSTSettings, "is_gstr1_api_enabled", return_value=True)
    @patch(
        "india_compliance.gst_india.utils.gstin_info.get_gstr_1_return_status",
        return_value="Not Filed",
    )
    @patch("india_compliance.gst_india.utils.gstr_1.gstr_1_download.GSTR1API")
    @patch("india_compliance.gst_india.doctype.gstr_1.gstr_1.TaxpayerBaseAPI.validate_auth_token")
    @patch("india_compliance.gst_india.doctype.gstr_1.gstr_1.TaxpayerBaseAPI.__init__", return_value=None)
    def test_login_only_when_portal_data_is_downloaded(self, _init, login, portal, _status, _enabled):
        portal.return_value.get_gstr_1_data.return_value = frappe._dict(
            isnil="N", error_type=None, token=None
        )
        gstr1 = frappe.get_doc("GSTR-1")
        gstr1.update(
            {
                "company": self.company,
                "company_gstin": self.company_gstin,
                "month_or_quarter": self.month_or_quarter,
                "year": self.year,
                "filing_preference": "Monthly",
            }
        )

        def generate_after_new_invoice(posting_date=None):
            login.reset_mock()
            portal.reset_mock()
            invoice = create_sales_invoice(
                customer="_Test Registered Customer",
                posting_date=posting_date or getdate(),
                set_posting_time=1,
            )
            gstr1.recompute_books()

            period = get_period(gstr1.month_or_quarter, gstr1.year)
            log = frappe.get_doc("GST Return Log", f"GSTR1-{period}-{self.company_gstin}")
            self.assertIn(invoice.name, frappe.as_json(log.get_json_for("books")))
            return log

        # first time
        log = generate_after_new_invoice()
        login.assert_called_once()
        portal.assert_called()
        self.assertTrue(log.unfiled)

        # saved data is compared again
        log = generate_after_new_invoice()
        login.assert_not_called()
        portal.assert_not_called()
        self.assertTrue(log.get_json_for("reconcile"))

        # uploaded is not filed yet
        log.db_set("filing_status", "Uploaded")
        log = generate_after_new_invoice()
        login.assert_not_called()
        portal.assert_not_called()

        # sync
        gstr1.sync_with_gstn("unfiled")
        login.assert_called_once()
        portal.assert_called()

        # status decides what is downloaded
        log.db_set("filing_status", None)
        log = generate_after_new_invoice()
        login.assert_called_once()

        # filed on the portal, only draft data saved
        log.db_set("filing_status", "Filed")
        log = generate_after_new_invoice()
        login.assert_called_once()
        self.assertTrue(log.filed)

        log = generate_after_new_invoice()
        login.assert_not_called()
        portal.assert_not_called()
        self.assertEqual(log.filing_status, "Filed")

        # compare is off
        log.remove_json_for("filed")
        log.db_set("filing_status", "Not Filed")
        with change_settings("GST Settings", {"compare_unfiled_data": 0}):
            log = generate_after_new_invoice()
        login.assert_not_called()
        portal.assert_not_called()
        self.assertFalse(log.unfiled)

        # quarter's last month reads the filed data of the first two
        quarter_end = add_days(get_quarter_start(getdate()), -1)
        gstr1.update(
            {
                "month_or_quarter": MONTHS[quarter_end.month - 1],
                "year": str(quarter_end.year),
                "filing_preference": "Quarterly",
            }
        )
        generate_after_new_invoice(quarter_end)
        login.assert_called_once()

        generate_after_new_invoice(quarter_end)
        login.assert_not_called()
        portal.assert_not_called()

        # first month reads no earlier month
        gstr1.month_or_quarter = MONTHS[quarter_end.month - 3]
        generate_after_new_invoice(get_quarter_start(quarter_end))
        login.assert_not_called()
        portal.assert_not_called()
        gstr1.month_or_quarter = MONTHS[quarter_end.month - 1]

        first_month = f"{quarter_end.month - 2:02d}{quarter_end.year}"
        first_month_log = frappe.get_doc("GST Return Log", f"GSTR1-{first_month}-{self.company_gstin}")

        # blank preference is fetched from the portal
        first_month_log.db_set("filing_preference", None)
        with patch(
            "india_compliance.gst_india.doctype.gst_return_log.generate_gstr_1.get_and_update_filing_preference",
            return_value="Quarterly",
        ):
            generate_after_new_invoice(quarter_end)
        login.assert_called_once()

        first_month_log.reload()
        first_month_log.db_set("filing_preference", "Quarterly")
        first_month_log.db_set("filing_status", "Filed")
        generate_after_new_invoice(quarter_end)
        login.assert_called_once()
        self.assertTrue(first_month_log.reload().filed)

        # logs older than the field have no filing preference
        first_month_log.db_set("filing_preference", None)
        generate_after_new_invoice(quarter_end)
        login.assert_not_called()
        portal.assert_not_called()

        # no log for an earlier month
        first_month_log.delete()
        generate_after_new_invoice(quarter_end)
        login.assert_called_once()

    @change_settings("GST Settings", {"enable_gstr_1_api": 0})
    def test_quarter_end_return_leaves_out_only_filed_invoices(self):
        """Invoices filed in the first two months are not reported again, all others are."""
        quarter_end = add_days(get_quarter_start(getdate()), -1)
        quarter_start = get_quarter_start(quarter_end)
        year = quarter_end.year
        b2b = SubCategory.B2B_REGULAR.value
        first, second, last = (
            get_gst_return_log(
                f"GSTR1-{quarter_end.month - months_before:02d}{year}-{self.company_gstin}",
                company=self.company,
                filing_preference="Quarterly",
            )
            for months_before in (2, 1, 0)
        )

        def get_books(log):
            gstr1 = frappe.get_doc("GSTR-1")
            gstr1.update(
                {
                    "company": self.company,
                    "company_gstin": self.company_gstin,
                    "month_or_quarter": MONTHS[int(log.return_period[:2]) - 1],
                    "year": str(year),
                    "filing_preference": "Quarterly",
                }
            )
            gstr1.recompute_books()
            return log.reload().get_json_for("books")

        def create_invoice(posting_date):
            return create_sales_invoice(
                customer="_Test Registered Customer",
                is_in_state=1,
                posting_date=posting_date,
                set_posting_time=1,
            ).name

        # file the first two months
        filed = [create_invoice(quarter_start), create_invoice(add_months(quarter_start, 1))]
        for log in (first, second):
            log.db_set("filing_status", "Filed")
            log.update_json_for("filed", get_books(log))

        missed = create_invoice(add_days(quarter_start, 1))
        new = create_invoice(quarter_end)

        books = get_books(last)
        self.assertCountEqual(books[b2b], [missed, new])
        self.assertCountEqual(
            [row["document_number"] for row in books["already_included_docs_for_quarterly"]], filed
        )

        # nothing filed earlier
        for log in (first, second):
            log.update_json_for("filed", {b2b: {}})
        self.assertCountEqual(get_books(last)[b2b], [*filed, missed, new])

    @patch(
        "india_compliance.gst_india.doctype.gstr_1.gstr_1.get_gstr_1_return_status",
        return_value="Not Filed",
    )
    def test_mark_as_filed_before_portal_lists_the_return(self, _):
        """The portal lists a filed GSTR-1 up to a day late, and Mark as Filed refused until then."""
        gstr1 = frappe.get_doc("GSTR-1")
        gstr1.update(
            {
                "company": self.company,
                "company_gstin": self.company_gstin,
                "month_or_quarter": self.month_or_quarter,
                "year": self.year,
            }
        )
        log = get_gst_return_log(
            f"GSTR1-{get_period(self.month_or_quarter, self.year)}-{self.company_gstin}",
            filing_status="Not Filed",
        )
        previous_month_end = get_last_day(add_months(getdate(), -1))
        process_gstr_1_returns_info(
            self.company,
            self.company_gstin,
            [
                {
                    "return_type": "GSTR1",
                    "return_period": previous_month_end.strftime("%m%Y"),
                    "status": "Filed",
                    "arn": "AA2401260000002",
                    "filed_on": getdate().isoformat(),
                }
            ],
        )

        with patch.object(GSTR1, "generate_gstr1") as generate_gstr1:
            self.assertEqual(gstr1.mark_as_filed(), {"is_listed_on_portal": False})
            self.assertEqual(log.reload().filing_status, "Not Filed")
            self.assertEqual(get_gstr_1_filed_upto(self.company_gstin), previous_month_end)
            generate_gstr1.assert_not_called()

            gstr1.mark_as_filed(force=True)
            self.assertEqual(log.reload().filing_status, "Filed")
            self.assertEqual(get_gstr_1_filed_upto(self.company_gstin), get_last_day(getdate()))
            generate_gstr1.assert_called_once()

        # opening the return asks the portal again until the sync adds the ARN, even from cache
        with (
            patch("india_compliance.gst_india.doctype.gstr_1.gstr_1.can_fetch_gstin_info", return_value=True),
            patch("india_compliance.gst_india.doctype.gstr_1.gstr_1.update_gstr_returns_info") as lookup,
            patch.object(GSTReturnLog, "has_all_files", return_value=True),
            patch.object(GSTReturnLog, "get_gstr1_data", return_value={"status": "Filed"}),
        ):
            self.assertEqual(gstr1.generate_gstr1(), {"status": "Filed"})
            lookup.assert_called_once()

            log.db_set("acknowledgement_number", "AA2401260000001")
            gstr1.generate_gstr1()
            lookup.assert_called_once()

        # a filing the portal confirmed (ARN) cannot be undone; one marked by hand can
        filters = {
            "company_gstin": self.company_gstin,
            "month_or_quarter": self.month_or_quarter,
            "year": self.year,
        }
        self.assertRaises(frappe.ValidationError, mark_as_unfiled, filters, force=False)
        self.assertEqual(log.reload().filing_status, "Filed")

        # undo drops the data compared against the filed return, so the next upload starts fresh
        log.db_set("acknowledgement_number", None)
        log.update_json_for("filed", {"b2b": []})
        log.update_json_for("unfiled", {"b2b": []})
        log.db_set("is_latest_data", 1)

        mark_as_unfiled(filters, force=False)
        log.reload()
        self.assertDocumentEqual(
            {"filing_status": "Not Filed", "is_latest_data": 0, "filed": None, "unfiled": None}, log
        )
        self.assertEqual(get_gstr_1_filed_upto(self.company_gstin), previous_month_end)

        # a month with no log yet is still recorded as Filed, so it can be undone
        next_month_end = get_last_day(add_months(getdate(), 1))
        gstr1.update({"month_or_quarter": MONTHS[next_month_end.month - 1], "year": str(next_month_end.year)})
        with patch.object(GSTR1, "generate_gstr1"):
            gstr1.mark_as_filed(force=True)

        next_log = f"GSTR1-{next_month_end.strftime('%m%Y')}-{self.company_gstin}"
        self.assertEqual(frappe.db.get_value("GST Return Log", next_log, "filing_status"), "Filed")
        self.assertEqual(get_gstr_1_filed_upto(self.company_gstin), next_month_end)

        # undo looks only before its own month, by GSTIN: a later month marked Filed before this fix
        # (lock left behind) and an earlier month logged under another company
        frappe.db.set_value("GSTIN", self.company_gstin, "gstr_1_filed_upto", get_last_day(getdate()))
        frappe.db.set_value(
            "GST Return Log",
            f"GSTR1-{previous_month_end.strftime('%m%Y')}-{self.company_gstin}",
            "company",
            "_Test Company",
        )
        log.db_set("filing_status", "Filed")

        mark_as_unfiled(filters, force=False)
        self.assertEqual(get_gstr_1_filed_upto(self.company_gstin), previous_month_end)

    def test_gstr1_actions(self):
        period = get_period(self.month_or_quarter, self.year)
        get_gst_return_log(f"GSTR1-{period}-{self.company_gstin}", company=self.company)

        def perform(action, **kwargs):
            return perform_gstr1_action(
                action=action,
                month_or_quarter=self.month_or_quarter,
                year=self.year,
                company_gstin=self.company_gstin,
                cmd="perform_gstr1_action",
                **kwargs,
            )

        # page actions, with the arguments the page sends
        for action, kwargs in {
            "reset_gstr1": {"is_nil_return": "false", "force": "false"},
            "proceed_to_file_gstr1": {"is_nil_return": "false", "force": "false"},
            "file_gstr1": {"pan": "AAAAA0000A", "otp": "000000", "force": "false"},
            "get_amendment_data": {},
        }.items():
            with (
                self.subTest(action=action),
                patch.object(GSTReturnLog, action, autospec=True, return_value=None) as method,
            ):
                perform(action, **kwargs)
                method.assert_called_once_with(ANY, **kwargs)

        # upload
        books = {"b2b": []}
        with (
            patch(
                "india_compliance.gst_india.doctype.gstr_1.gstr_1_export.get_gstr_1_json",
                return_value={"data": books},
            ) as get_json,
            patch.object(GSTReturnLog, "upload_gstr1", autospec=True, return_value=None) as upload,
        ):
            perform("upload_gstr1", force="false")
            self.assertTrue(get_json.call_args.kwargs["delete_missing"])
            upload.assert_called_once_with(ANY, force="false", json_data=books)

        # unknown action
        for action in ("submit_gstr1", "get_return_status"):
            with self.subTest(action=action):
                self.assertRaisesRegex(frappe.ValidationError, "Invalid GSTR-1 action", perform, action)


class TestGSTR1APIErrorHandling(IntegrationTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        cls.api = GSTR1API.__new__(GSTR1API)
        cls.api.company_gstin = "01AABCE2207R1Z5"

    def test_no_invoices_found_is_ignored(self):
        # SUPECO section with no data returns RETWEB_04 with status_cd 0
        response = frappe._dict(
            {
                "error": {
                    "error_cd": "RETWEB_04",
                    "message": "No invoices found!!",
                },
                "status_cd": 0,
            }
        )

        self.api.handle_error_response(response)
        self.assertEqual(response.error_type, "no_docs_found")

    def test_unknown_error_code_raises(self):
        response = frappe._dict(
            {
                "error": {
                    "error_cd": "RETWEB_99",
                    "message": "Some other error",
                },
                "status_cd": 0,
            }
        )

        self.assertRaises(frappe.ValidationError, self.api.handle_error_response, response)


class TestGSTR1Export(IntegrationTestCase):
    GSTIN = "29AABCU9603R1ZM"
    PERIOD = "032024"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.gov_data = {
            "b2b": [{"invoice": "INV-001"}],
            "cdnr": [{"note": "CN-001"}],
            "b2cs": [{"supply": "S-001"}],
        }

    def test_returns_all_sections_when_section_is_none(self):
        result = _filter_data_by_sections(self.gov_data, None)
        self.assertEqual(result, self.gov_data)

    def test_returns_matching_section(self):
        result = _filter_data_by_sections(self.gov_data, ["b2b"])
        self.assertEqual(result, {"b2b": [{"invoice": "INV-001"}]})

    def test_returns_multiple_matching_sections(self):
        result = _filter_data_by_sections(self.gov_data, ["b2b", "cdnr"])
        self.assertEqual(
            result,
            {
                "b2b": [{"invoice": "INV-001"}],
                "cdnr": [{"note": "CN-001"}],
            },
        )

    def test_returns_empty_for_unknown_section(self):
        result = _filter_data_by_sections(self.gov_data, ["nonexistent"])
        self.assertEqual(result, {})

    def test_non_hsn_section_returns_single_key(self):
        self.assertEqual(_get_selected_sections("b2b", is_hsn_bifurcated=False), ["b2b"])

    def test_hsn_pre_bifurcation_returns_single_hsn_key(self):
        self.assertEqual(_get_selected_sections(JsonKey.HSN.value, is_hsn_bifurcated=False), ["hsn"])

    def test_hsn_post_bifurcation_returns_split_keys(self):
        self.assertEqual(
            _get_selected_sections(JsonKey.HSN.value, is_hsn_bifurcated=True),
            ["hsn_b2b", "hsn_b2c"],
        )

    def test_unknown_section_is_returned_as_is(self):
        self.assertEqual(_get_selected_sections("nonexistent", is_hsn_bifurcated=False), ["nonexistent"])

    def test_non_hsn_section_returns_single_sheet(self):
        self.assertEqual(
            _get_excel_sheet_names(_get_selected_sections("b2b", is_hsn_bifurcated=False)),
            [SheetName.B2B.value],
        )

    def test_hsn_pre_bifurcation_returns_single_sheet(self):
        self.assertEqual(
            _get_excel_sheet_names(_get_selected_sections(JsonKey.HSN.value, is_hsn_bifurcated=False)),
            [SheetName.HSN.value],
        )

    def test_hsn_post_bifurcation_returns_both_split_sheets(self):
        self.assertEqual(
            _get_excel_sheet_names(_get_selected_sections(JsonKey.HSN.value, is_hsn_bifurcated=True)),
            [SheetName.HSN_B2B.value, SheetName.HSN_B2C.value],
        )

    def test_supeco_resolves_to_eco_sheet(self):
        self.assertEqual(
            _get_excel_sheet_names(_get_selected_sections(JsonKey.SUPECOM.value, is_hsn_bifurcated=False)),
            [SheetName.SUPECOM.value],
        )

    def test_unknown_section_returns_empty_list(self):
        self.assertEqual(
            _get_excel_sheet_names(_get_selected_sections("nonexistent", is_hsn_bifurcated=False)), []
        )

    def test_filename_no_sections(self):
        self.assertEqual(_get_gov_filename(self.GSTIN, self.PERIOD), f"GSTR-1-Gov-{self.GSTIN}-{self.PERIOD}")

    def test_filename_no_sections_explicit_none(self):
        self.assertEqual(
            _get_gov_filename(self.GSTIN, self.PERIOD, None), f"GSTR-1-Gov-{self.GSTIN}-{self.PERIOD}"
        )

    def test_filename_single_section(self):
        self.assertEqual(
            _get_gov_filename(self.GSTIN, self.PERIOD, ["b2b"]), f"GSTR-1-Gov-{self.GSTIN}-{self.PERIOD}-b2b"
        )

    def test_filename_multiple_sections(self):
        self.assertEqual(
            _get_gov_filename(self.GSTIN, self.PERIOD, ["b2b", "cdnr"]),
            f"GSTR-1-Gov-{self.GSTIN}-{self.PERIOD}-multi-section",
        )

    def _filter_sheets(self, template_version, sections):
        """Helper: load template, apply section filtering, return remaining sheet names."""
        is_hsn_bifurcated = template_version == "V2.1"
        if isinstance(sections, str):
            sections = [sections]
        selected = []
        for section in sections:
            selected.extend(_get_selected_sections(section, is_hsn_bifurcated))
        sheet_names = _get_excel_sheet_names(selected)
        excel = ExcelExporter(GovExcel.TEMPLATE_EXCEL_FILE[template_version])
        GovExcel()._filter_selected_section_sheets(excel, sheet_names)
        return set(excel.wb.sheetnames)

    def test_v20_b2b_keeps_only_b2b_and_master(self):
        result = self._filter_sheets("V2.0", "b2b")
        self.assertEqual(result, {SheetName.MASTER.value, SheetName.B2B.value})

    def test_v20_hsn_keeps_single_hsn_sheet(self):
        result = self._filter_sheets("V2.0", "hsn")
        self.assertEqual(result, {SheetName.MASTER.value, SheetName.HSN.value})

    def test_v21_hsn_keeps_both_bifurcated_sheets(self):
        result = self._filter_sheets("V2.1", "hsn")
        self.assertEqual(
            result,
            {
                SheetName.MASTER.value,
                SheetName.HSN_B2B.value,
                SheetName.HSN_B2C.value,
            },
        )

    def test_v21_supeco_keeps_eco_sheet(self):
        result = self._filter_sheets("V2.1", "supeco")
        self.assertEqual(result, {SheetName.MASTER.value, SheetName.SUPECOM.value})

    def test_multi_section_keeps_all_selected_sheets(self):
        result = self._filter_sheets("V2.1", ["b2b", "cdnr"])
        self.assertEqual(
            result,
            {SheetName.MASTER.value, SheetName.B2B.value, SheetName.CDNR.value},
        )

    def test_multi_section_with_hsn_bifurcation(self):
        result = self._filter_sheets("V2.1", ["b2b", "hsn"])
        self.assertEqual(
            result,
            {
                SheetName.MASTER.value,
                SheetName.B2B.value,
                SheetName.HSN_B2B.value,
                SheetName.HSN_B2C.value,
            },
        )

    def test_every_section_on_both_templates_keeps_master(self):
        for template_version in ("V2.0", "V2.1"):
            for section in GOV_EXCEL_SECTIONS:
                with self.subTest(template=template_version, section=section):
                    result = self._filter_sheets(template_version, section)
                    self.assertIn(
                        SheetName.MASTER.value,
                        result,
                    )
                    self.assertGreater(len(result), 1)

    def test_every_offered_section_can_render_headers(self):
        gov = GovExcel()
        for section in GOV_EXCEL_SECTIONS:
            # Expand to the actual data keys build_excel iterates (HSN → b2b/b2c).
            for is_bifurcated in (False, True):
                for key in _get_selected_sections(section, is_hsn_bifurcated=is_bifurcated):
                    with self.subTest(section=section, key=key, bifurcated=is_bifurcated):
                        headers = gov.get_category_headers(key)
                        self.assertTrue(headers)
