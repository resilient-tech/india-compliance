# Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt
import re

import frappe
from frappe.tests import IntegrationTestCase, change_settings
from frappe.utils.data import getdate

from india_compliance.gst_india.doctype.gst_settings.gst_settings import (
    RETRY_E_INVOICE_E_WAYBILL_JOB,
)

IGNORE_TEST_RECORD_DEPENDENCIES = ["Company", "Account", "UOM"]


class TestGSTSettings(IntegrationTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()

    @change_settings("GST Settings", {"enable_api": 1})
    def test_api_key_enabled(self):
        doc = frappe.get_doc("GST Settings")
        doc.save()

    def test_retry_scheduled_job_follows_setting(self):
        job = frappe.db.get_value("Scheduled Job Type", {"method": RETRY_E_INVOICE_E_WAYBILL_JOB})
        self.assertTrue(job, f"Scheduled Job Type is missing for {RETRY_E_INVOICE_E_WAYBILL_JOB}")

        with change_settings("GST Settings", {"enable_retry_einv_ewb_generation": 0}):
            with change_settings("GST Settings", {"enable_retry_einv_ewb_generation": 1}):
                self.assertEqual(frappe.db.get_value("Scheduled Job Type", job, "stopped"), 0)

            self.assertEqual(frappe.db.get_value("Scheduled Job Type", job, "stopped"), 1)

    def test_validate_duplicate_account(self):
        doc = frappe.get_doc("GST Settings")
        doc.append(
            "gst_accounts",
            {
                "company": "_Test Indian Registered Company",
                "account_type": "Input",
                "cgst_account": "Input Tax CGST - _TIRC",
                "sgst_account": "Input Tax SGST - _TIRC",
                "igst_account": "Input Tax IGST - _TIRC",
            },
        )
        self.assertRaisesRegex(
            frappe.ValidationError,
            re.compile(r"^(Row #\d+: Account .* appears multiple times)"),
            doc.save,
        )
        # Validate Duplicate Account Types for each Company

    def test_validate_duplicate_account_type_for_each_company(self):
        doc = frappe.get_doc("GST Settings")
        for row in doc.gst_accounts:
            if (
                row.company == "_Test Indian Registered Company"
                and row.account_type == "Purchase Reverse Charge"
            ):
                row.account_type = "Output"
                self.assertRaisesRegex(
                    frappe.ValidationError,
                    re.compile(r"^(Row #\d+: Account Type .* appears multiple times for .*)"),
                    doc.save,
                )
                break

    def test_validate_account_company(self):
        accounts = {
            "account_type": "Output Refund",
            "cgst_account": "Output Tax CGST Refund - _TIUC",
            "sgst_account": "Output Tax SGST Refund - _TIUC",
            "igst_account": "Output Tax IGST Refund - _TIUC",
        }
        doc = frappe.get_doc("GST Settings")
        doc.append("gst_accounts", {"company": "_Test Indian Registered Company", **accounts})
        with self.assertRaisesRegex(
            frappe.ValidationError,
            re.compile(r"^The following accounts do not belong to the company on their row:"),
        ) as error:
            doc.save()

        # every wrong account is listed, not only the first, with the company it belongs to
        for fieldname in ("cgst_account", "sgst_account", "igst_account"):
            self.assertIn(accounts[fieldname], str(error.exception))
        self.assertIn("_Test Indian Unregistered Company", str(error.exception))

        doc = frappe.get_doc("GST Settings")
        row = doc.append("gst_accounts", {"company": "_Test Indian Unregistered Company", **accounts})
        doc.save()

        doc.remove(row)
        doc.save()

    @change_settings(
        "GST Settings",
        {"enable_e_invoice": 1, "apply_e_invoice_only_for_selected_companies": 0},
    )
    def test_validate_e_invoice_applicability_date(self):
        doc = frappe.get_doc("GST Settings")
        doc.enable_e_invoice = 1
        doc.e_invoice_applicable_from = ""
        doc.apply_e_invoice_only_for_selected_companies = 0
        doc.flags.ignore_mandatory = True

        self.assertRaisesRegex(
            frappe.ValidationError,
            re.compile(r"^(.*is mandatory for enabling e-Invoice)"),
            doc.save,
        )

        doc = frappe.get_doc("GST Settings")
        doc.e_invoice_applicable_from = getdate("2020-01-01")

        self.assertRaisesRegex(
            frappe.ValidationError,
            re.compile(r"^(.*date cannot be before.*)"),
            doc.save,
        )

        doc = frappe.get_doc("GST Settings")
        doc.apply_e_invoice_only_for_selected_companies = 1
        company = {
            "company": "_Test Indian Registered Company",
            "applicable_from": getdate("01-04-2024"),
        }
        doc.append("e_invoice_applicable_companies", company)
        doc.save()

    @change_settings("GST Settings", {"enable_api": 1})
    def test_validate_credentials(self):
        doc = frappe.get_doc("GST Settings")
        doc.append(
            "credentials",
            {
                "company": "_Test Indian Registered Company",
                "service": "e-Waybill / e-Invoice",
                "gstin": "24AAQCA8719H1ZC",
                "username": "testing1",
            },
        )
        self.assertRaisesRegex(
            frappe.MandatoryError,
            re.compile(r"^(Row #\d+: Password is required when setting a GST Credential" " for.*)"),
            doc.save,
        )

        doc = frappe.get_doc("GST Settings")
        doc.append(
            "credentials",
            {
                "company": "_Test Indian Registered Company",
                "service": "Returns",
                "gstin": "24AAQCA8719H1ZC",
                "username": "testing2",
            },
        )
        doc.save()

        doc = frappe.get_doc("GST Settings")
        doc.append(
            "credentials",
            {
                "company": "_Test Indian Registered Company",
                "service": "e-Waybill / e-Invoice",
                "gstin": "24AAQCA8719H1ZC",
                "username": "testing2",
                "password": "TestPass@123",
            },
        )
        doc.save()

    @change_settings(
        "GST Settings",
        {"enable_api": 1, "enable_e_waybill": 1, "sandbox_mode": 0},
    )
    def test_no_credentials_warning_on_unrelated_update(self):
        frappe.clear_messages()

        doc = frappe.get_doc("GST Settings")
        doc.archive_party_info_days = 10 if doc.archive_party_info_days != 10 else 7
        doc.save()

        for message in frappe.message_log:
            message_text = (
                message.get("message")
                if isinstance(message, dict)
                else frappe.parse_json(message).get("message")
            )
            self.assertNotIn("Please set credentials for e-Waybill / e-Invoice", message_text)

    def test_validate_enable_api(self):
        doc = frappe.get_doc("GST Settings")
        doc.enable_api = 1
        frappe.conf.ic_api_secret = None
        self.assertRaisesRegex(
            frappe.ValidationError,
            re.compile(r"^(Please counfigure your India Compliance Account to" " enable API features)"),
            doc.validate_enable_api,
        )

    @change_settings("GST Settings", {"enable_e_invoice": 1})
    def test_validate_e_invoice_applicable_companies_without_applicable_from(self):
        doc = frappe.get_doc("GST Settings")
        doc.append(
            "e_invoice_applicable_companies",
            {"company": "_Test Indian Registered Company"},
        )
        self.assertRaisesRegex(
            frappe.ValidationError,
            re.compile(r"^(Row #\d+:.* is mandatory for enabling e-Invoice)"),
            doc.validate_e_invoice_applicable_companies,
        )

    @change_settings("GST Settings", {"enable_e_invoice": 1})
    def test_validate_company_in_e_invoice_applicable_company(self):
        doc = frappe.get_doc("GST Settings")
        doc.apply_e_invoice_only_for_selected_companies = 1
        doc.e_invoice_applicable_companies = []
        self.assertRaisesRegex(
            frappe.ValidationError,
            re.compile(r"^(You must select at least one company to which e-Invoice is Applicable)"),
            doc.validate_e_invoice_applicable_companies,
        )

    @change_settings("GST Settings", {"enable_e_invoice": 1})
    def test_validate_e_invoice_applicable_companies_with_applicable_from(self):
        doc = frappe.get_doc("GST Settings")
        doc.append(
            "e_invoice_applicable_companies",
            {
                "company": "_Test Indian Registered Company",
                "applicable_from": "01-01-2024",
            },
        )
        doc.append(
            "e_invoice_applicable_companies",
            {
                "company": "_Test Indian Registered Company",
                "applicable_from": "01-01-2024",
            },
        )
        self.assertRaisesRegex(
            frappe.ValidationError,
            re.compile(r"^(Row #\d+:.* appears multiple times)"),
            doc.validate_e_invoice_applicable_companies,
        )

    def test_naming_series_use_tfy_for_fiscal_year(self):
        """DN/SI/PI naming series use .TFY. (fiscal year) options (#4715)."""
        from india_compliance.gst_india.setup import create_property_setters
        from india_compliance.gst_india.setup.property_setters import update_naming_series_to_tfy

        create_property_setters(include_defaults=True)

        expected = {
            "Delivery Note": "DN-.TFY.-",
            "Sales Invoice": "SINV-.TFY.-",
            "Purchase Invoice": "PINV-.TFY.-",
            # Purchase Receipt stays on .YY. for now (see #4715)
            "Purchase Receipt": "PR-.YY.-",
        }
        for doctype, option in expected.items():
            with self.subTest(doctype=doctype):
                options = frappe.db.get_value(
                    "Property Setter",
                    {
                        "doc_type": doctype,
                        "field_name": "naming_series",
                        "property": "options",
                    },
                    "value",
                )
                self.assertIn(option, options or "")

        # the migrate-time updater rewrites stored .YY. options, keeping custom series
        frappe.db.set_value(
            "Property Setter",
            {"doc_type": "Sales Invoice", "field_name": "naming_series", "property": "options"},
            "SINV-.YY.-\nCUSTOM-.YYYY.-",
        )
        update_naming_series_to_tfy()

        options = frappe.db.get_value(
            "Property Setter",
            {"doc_type": "Sales Invoice", "field_name": "naming_series", "property": "options"},
            "value",
        )
        self.assertIn("SINV-.TFY.-", options)
        self.assertIn("CUSTOM-.YYYY.-", options)
        self.assertNotIn("SINV-.YY.-", options)

    @change_settings("GST Settings", {"enable_e_invoice": 1})
    def test_validate_applicable_from_in_e_invoice(self):
        doc = frappe.get_doc("GST Settings")
        doc.append(
            "e_invoice_applicable_companies",
            {
                "company": "_Test Indian Registered Company",
                "applicable_from": "01-01-2020",
            },
        )
        self.assertRaisesRegex(
            frappe.ValidationError,
            re.compile(r"^(Row #\d+:.*date cannot be before.*)"),
            doc.validate_e_invoice_applicable_companies,
        )
