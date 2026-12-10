from datetime import date, datetime, timedelta
from unittest.mock import Mock, patch

import frappe
from frappe import parse_json, read_file
from frappe.tests import IntegrationTestCase
from frappe.utils import get_datetime

from india_compliance.gst_india.api_classes.taxpayer_base import FilesAPI
from india_compliance.gst_india.api_classes.taxpayer_returns import ReturnsAPI
from india_compliance.gst_india.doctype.gst_return_log.gst_return_log import (
    get_raw_return_data,
    store_raw_return_data,
)
from india_compliance.gst_india.utils import get_data_file_path
from india_compliance.gst_india.utils.gstr_2 import (
    GSTRCategory,
    ReturnType,
    download_gstr_2a,
    save_gstr_2a,
)
from india_compliance.gst_india.utils.gstr_utils import _download_queued_request


class TestGSTRMixin:
    def get_doc(self, category, **filters):
        docname = frappe.get_value(
            self.doctype,
            {"company_gstin": self.gstin, "classification": category.value, **filters},
        )
        self.assertIsNotNone(docname)
        return frappe.get_doc(self.doctype, docname)

    def assertImportLog(self, category=None):
        if category:
            return_type = ReturnType.GSTR2A
        else:
            return_type = ReturnType.GSTR2B

        filters = {"gstin": self.gstin, "return_type": return_type}
        if category:
            filters["classification"] = category.value

        docname, last_updated_on = frappe.get_value(self.log_doctype, filters, ["name", "last_updated_on"])
        self.assertIsNotNone(docname)
        self.assertAlmostEqual(last_updated_on, get_datetime(), delta=timedelta(minutes=2))


class TestGSTR2a(TestGSTRMixin, IntegrationTestCase):
    # Tests as per version 2.1 of GSTR2A Dt: 14-10-2020
    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        cls.gstin = "01AABCE2207R1Z5"
        cls.return_period = "032020"
        cls.doctype = "GST Inward Supply"
        cls.log_doctype = "GSTR Import Log"
        cls.test_data = parse_json(read_file(get_data_file_path("test_gstr_2a.json")))

        save_gstr_2a(
            cls.gstin,
            cls.return_period,
            cls.test_data.copy(),
        )

    @patch("india_compliance.gst_india.utils.gstr_2.save_gstr")
    @patch("india_compliance.gst_india.utils.gstr_2.GSTR2aAPI")
    def test_download_gstr_2a(self, mock_gstr_2a_api, mock_save_gstr):
        def mock_get_data(action, return_period):
            if action in ["B2B", "B2BA", "CDN", "CDNA", "ECOM", "ECOMA", "TDS", "TCS"]:
                return frappe._dict({action.lower(): self.test_data[action.lower()]})
            else:
                return frappe._dict(error_type="no_docs_found")

        def mock_save_gstr_func(gstin, return_type, return_period, json_data, skip=()):
            self.assertEqual(gstin, self.gstin)
            self.assertEqual(return_period, self.return_period)
            self.assertTrue("cdnr" in json_data)
            self.assertTrue("cdnra" in json_data)
            self.assertTrue("isd" not in json_data)
            self.assertListEqual(json_data.cdnr, self.test_data.cdn)
            for category in ("ecom", "ecoma", "tds", "tcs"):
                self.assertTrue(category in json_data)
                self.assertListEqual(json_data[category], self.test_data[category])

        mock_gstr_2a_api.return_value = Mock()
        mock_gstr_2a_api.return_value.get_data.side_effect = mock_get_data
        mock_save_gstr.side_effect = mock_save_gstr_func
        download_gstr_2a(self.gstin, (self.return_period,))

    def test_raw_stored_before_rename(self):
        raw = get_raw_return_data(self.gstin, ReturnType.GSTR2A.value, self.return_period)
        self.assertIn("cdn", raw)
        self.assertNotIn("cdnr", raw)
        self.assertListEqual(raw["cdn"], self.test_data.cdn)

    def test_gstr2a_b2b(self):
        doc = self.get_doc(GSTRCategory.B2B)
        self.assertImportLog(GSTRCategory.B2B)
        self.assertDocumentEqual(
            {
                "bill_date": date(2016, 11, 24),
                "bill_no": "S008400",
                "doc_type": "Invoice",
                "supplier_gstin": "01AABCE2207R1Z5",
                "supply_type": "Regular",
                "place_of_supply": "06-Haryana",
                "items": [
                    {
                        "item_number": 1,
                        "taxable_value": 400,
                        "rate": 5.00,
                        "igst": 0,
                        "cgst": 200,
                        "sgst": 200,
                        "cess": 0,
                    },
                ],
                "document_value": 729248.16,
                "diffprcnt": "1",
                "other_return_period": "122018",
                "amendment_type": "Receiver GSTIN Amended",
                "sup_return_period": "112019",
                "gstr_1_filled": 1,
                "gstr_3b_filled": 1,
                "gstr_1_filing_date": date(2019, 11, 18),
                "registration_cancel_date": date(2019, 8, 27),
                "is_downloaded_from_2a": 1,
                "is_supplier_return_filed": 1,
            },
            doc,
        )

    def test_gstr2a_b2ba(self):
        doc = self.get_doc(GSTRCategory.B2BA)
        self.assertImportLog(GSTRCategory.B2BA)
        self.assertDocumentEqual(
            {
                "bill_date": date(2016, 11, 24),
                "bill_no": "S008400",
                "doc_type": "Invoice",
                "supplier_gstin": "01AABCE2207R1Z5",
                "supply_type": "Regular",
                "place_of_supply": "06-Haryana",
                "items": [
                    {
                        "item_number": 1,
                        "taxable_value": 6210.99,
                        "rate": 1.00,
                        "igst": 0,
                        "cgst": 614.44,
                        "sgst": 5.68,
                        "cess": 621.09,
                    },
                    {
                        "item_number": 2,
                        "taxable_value": 1000.05,
                        "rate": 2.00,
                        "igst": 0,
                        "cgst": 887.44,
                        "sgst": 5.68,
                        "cess": 50.12,
                    },
                ],
                "document_value": 729248.16,
                "diffprcnt": "0.65",
                "other_return_period": "122018",
                "amendment_type": "Receiver GSTIN Amended",
                "original_bill_no": "S008400",
                "original_bill_date": date(2016, 11, 24),
                "is_amended": 1,
                "sup_return_period": "042018",
                "gstr_1_filled": 1,
                "gstr_3b_filled": 1,
                "gstr_1_filing_date": date(2020, 5, 12),
                "registration_cancel_date": date(2019, 8, 27),
                "is_downloaded_from_2a": 1,
                "is_supplier_return_filed": 1,
            },
            doc,
        )

    def test_gstr2a_cdn(self):
        doc = self.get_doc(GSTRCategory.CDNR)
        self.assertImportLog(GSTRCategory.CDNR)
        self.assertDocumentEqual(
            {
                "bill_date": date(2018, 9, 23),
                "bill_no": "533515",
                "doc_type": "Credit Note",
                "supplier_gstin": "01AAAAP1208Q1ZS",
                "supply_type": "Regular",
                "place_of_supply": "06-Haryana",
                "items": [
                    {
                        "item_number": 1,
                        "taxable_value": 6210.99,
                        "rate": 10.1,
                        "igst": 0,
                        "cgst": 614.44,
                        "sgst": 5.68,
                        "cess": 621.09,
                    }
                ],
                "document_value": 729248.16,
                "diffprcnt": "0.65",
                "other_return_period": "122018",
                "amendment_type": "Receiver GSTIN Amended",
                "sup_return_period": "042018",
                "gstr_1_filled": 1,
                "gstr_3b_filled": 1,
                "gstr_1_filing_date": date(2020, 5, 12),
                "registration_cancel_date": date(2019, 8, 27),
                "irn_source": "e-Invoice",
                "irn_number": ("897ADG56RTY78956HYUG90BNHHIJK453GFTD99845672FDHHHSHGFH4567FG56TR"),
                "irn_gen_date": date(2019, 12, 24),
                "is_downloaded_from_2a": 1,
                "is_supplier_return_filed": 1,
            },
            doc,
        )

    def test_gstr2a_cdna(self):
        doc = self.get_doc(GSTRCategory.CDNRA)
        self.assertImportLog(GSTRCategory.CDNRA)
        self.assertDocumentEqual(
            {
                "bill_date": date(2018, 9, 23),
                "bill_no": "533515",
                "doc_type": "Credit Note",
                "supplier_gstin": "01AAAAP1208Q1ZS",
                "supply_type": "Regular",
                "place_of_supply": "01-Jammu and Kashmir",
                "items": [
                    {
                        "item_number": 1,
                        "taxable_value": 400,
                        "igst": 0,
                        "cgst": 200,
                        "sgst": 200,
                        "cess": 0,
                    }
                ],
                "document_value": 729248.16,
                "diffprcnt": "1",
                "other_return_period": "122018",
                "amendment_type": "Receiver GSTIN Amended",
                "original_bill_no": "533515",
                "original_bill_date": date(2016, 9, 23),
                "original_doc_type": "Credit Note",
                "sup_return_period": "112019",
                "gstr_1_filled": 1,
                "gstr_3b_filled": 1,
                "gstr_1_filing_date": date(2019, 11, 18),
                "registration_cancel_date": date(2019, 8, 27),
                "is_downloaded_from_2a": 1,
                "is_supplier_return_filed": 1,
            },
            doc,
        )

    def test_bill_number_identifies_an_invoice_within_its_financial_year(self):
        self.addCleanup(frappe.db.delete, self.doctype, {"company_gstin": self.gstin, "bill_no": "FY-NO-1"})

        def download(period, bill_date):
            supplier = {
                "ctin": "01AAAAP1208Q1ZS",
                "flprdr1": datetime.strptime(period, "%m%Y").strftime("%b-%y"),
                "inv": [
                    {
                        "inum": "FY-NO-1",
                        "idt": bill_date,
                        "val": 118,
                        "itms": [{"num": 1, "itm_det": {"rt": 18, "txval": 100, "camt": 9, "samt": 9}}],
                    }
                ],
            }
            save_gstr_2a(
                self.gstin, period, frappe._dict({"gstin": self.gstin, "fp": period, "b2b": [supplier]})
            )
            return frappe.get_all(
                self.doctype,
                filters={"company_gstin": self.gstin, "bill_no": "FY-NO-1"},
                fields=["name", "bill_date"],
                order_by="bill_date",
            )

        (original,) = download("092020", "05-09-2020")
        (corrected,) = download("092020", "07-09-2020")

        self.assertEqual(corrected.name, original.name)
        self.assertEqual(corrected.bill_date, date(2020, 9, 7))

        rows = download("092021", "05-09-2021")
        self.assertEqual([row.bill_date for row in rows], [date(2020, 9, 7), date(2021, 9, 5)])

        download("032021", "31-03-2021")
        rows = download("042021", "01-04-2021")
        self.assertEqual([row.bill_date for row in rows], [date(2021, 3, 31), date(2021, 4, 1)])

    def test_blanks_from_the_portal(self):
        from india_compliance.gst_india.utils.gstr_2.gstr_2a import GSTR2a

        handler = GSTR2a(None, self.gstin, "042020", "B2B")
        transactions = handler.get_all_transactions(
            [{"ctin": self.gstin, "inv": [{"inum": "NO-ITEMS-1", "idt": "24-11-2016", "val": 100}]}]
        )
        self.assertEqual(len(transactions), 1)
        self.assertFalse(transactions[0]["items"])

        handler = GSTR2a(None, self.gstin, "042020", "ISD")
        transactions = handler.get_all_transactions(
            [{"ctin": self.gstin, "doclist": [{"docnum": "ISD-NC-1", "iamt": 10, "camt": 5, "samt": 5}]}]
        )
        self.assertEqual(transactions[0].document_value, 20)

    def test_another_gstins_download_keeps_unfiled_documents(self):
        period = "082020"
        other_gstin = "24AAQCA8719H1ZC"
        supplier = {
            "ctin": "01AAAAP1208Q1ZS",
            "flprdr1": "Aug-20",
            "inv": [{"inum": "UNFILED-1", "idt": "24-08-2020", "val": 100}],
        }

        save_gstr_2a(self.gstin, period, frappe._dict({"gstin": self.gstin, "fp": period, "b2b": [supplier]}))
        doc = self.get_doc(GSTRCategory.B2B, bill_no="UNFILED-1")
        self.addCleanup(frappe.delete_doc, self.doctype, doc.name, ignore_permissions=True)
        self.assertEqual(doc.gstr_1_filled, 0)

        other_gstin_supplier = {**supplier, "inv": [{**supplier["inv"][0], "inum": "OTHER-GSTIN-1"}]}
        save_gstr_2a(
            other_gstin,
            period,
            frappe._dict({"gstin": other_gstin, "fp": period, "b2b": [other_gstin_supplier]}),
        )

        self.assertTrue(frappe.db.exists(self.doctype, doc.name))

    @patch("india_compliance.gst_india.utils.gstr_2.GSTR2aAPI")
    def test_failed_category_keeps_unfiled_documents(self, gstr_2a_api):
        period = "092020"
        self.addCleanup(
            frappe.db.delete,
            self.log_doctype,
            {"gstin": self.gstin, "return_type": ReturnType.GSTR2A.value, "return_period": period},
        )
        supplier = {
            "ctin": "01AAAAP1208Q1ZS",
            "flprdr1": "Sep-20",
            "inv": [{"inum": "UNFILED-2", "idt": "24-09-2020", "val": 100}],
        }

        responses = {"B2B": frappe._dict(b2b=[supplier]), "ECOM": frappe._dict(error_type="not_applicable")}
        gstr_2a_api.return_value.get_data.side_effect = lambda action, return_period: responses.get(
            action, frappe._dict(error_type="no_docs_found")
        )

        download_gstr_2a(self.gstin, [period])
        doc = self.get_doc(GSTRCategory.B2B, bill_no="UNFILED-2")
        self.addCleanup(frappe.delete_doc, self.doctype, doc.name, ignore_permissions=True)

        responses["B2B"] = frappe._dict(error_type="queued")
        with self.assertRaisesRegex(frappe.ValidationError, "GSTR-2A B2B data"):
            download_gstr_2a(self.gstin, [period])

        self.assertTrue(frappe.db.exists(self.doctype, doc.name))

    @patch("india_compliance.gst_india.utils.gstr_2.GSTR2aAPI")
    def test_ret12501_system_failure_keeps_unfiled_cdnr_documents(self, gstr_2a_api):
        """RET12501 is a system failure, not "no documents" (#5145): the download
        must fail before saving, so unfiled CDNR documents are not deleted."""
        self.assertEqual(ReturnsAPI.IGNORED_ERROR_CODES["RET12501"], "system_failure")

        period = "122020"
        self.addCleanup(
            frappe.db.delete,
            self.log_doctype,
            {"gstin": self.gstin, "return_type": ReturnType.GSTR2A.value, "return_period": period},
        )
        supplier = {
            "ctin": "01AAAAP1208Q1ZS",
            "flprdr1": "Dec-20",
            "nt": [{"ntty": "C", "nt_num": "SYSFAIL-CN-1", "nt_dt": "24-12-2020", "val": 100}],
        }

        responses = {"CDN": frappe._dict(cdn=[supplier])}
        gstr_2a_api.return_value.get_data.side_effect = lambda action, return_period: responses.get(
            action, frappe._dict(error_type="no_docs_found")
        )

        download_gstr_2a(self.gstin, [period])
        doc = self.get_doc(GSTRCategory.CDNR, bill_no="SYSFAIL-CN-1")
        self.addCleanup(
            frappe.db.delete, self.doctype, {"company_gstin": self.gstin, "sup_return_period": period}
        )

        responses["CDN"] = frappe._dict(error_type="system_failure")
        with self.assertRaisesRegex(frappe.ValidationError, "GSTR-2A CDNR data"):
            download_gstr_2a(self.gstin, [period])

        self.assertTrue(frappe.db.exists(self.doctype, doc.name))
        raw = get_raw_return_data(self.gstin, ReturnType.GSTR2A.value, period)
        self.assertEqual(raw["cdn"][0]["nt"][0]["nt_num"], "SYSFAIL-CN-1")

    @patch("india_compliance.gst_india.utils.gstr_2.GSTR2aAPI")
    def test_failed_category_leaves_the_month_to_download(self, gstr_2a_api):
        downloaded, failed = "102020", "112020"
        logs = {"gstin": self.gstin, "return_type": ReturnType.GSTR2A.value}
        self.addCleanup(
            frappe.db.delete, self.log_doctype, {**logs, "return_period": ("in", (downloaded, failed))}
        )

        responses = {
            "B2BA": frappe._dict(token=frappe.generate_hash(length=10), est=1),
            "CDN": frappe._dict(error_type="queued"),
        }
        gstr_2a_api.return_value.get_data.side_effect = lambda action, return_period: (
            responses if return_period == failed else {}
        ).get(action, frappe._dict(error_type="no_docs_found"))

        with self.assertRaisesRegex(frappe.ValidationError, "GSTR-2A CDNR data"):
            download_gstr_2a(self.gstin, [downloaded, failed])

        self.assertTrue(frappe.db.exists(self.log_doctype, {**logs, "return_period": downloaded}))
        self.assertFalse(frappe.db.exists(self.log_doctype, {**logs, "return_period": failed}))

    @patch("india_compliance.gst_india.utils.gstr_2.GSTR2aAPI")
    def test_queued_category_keeps_other_categories(self, gstr_2a_api):
        period = "102020"
        supplier = {
            "ctin": "01AAAAP1208Q1ZS",
            "flprdr1": "Oct-20",
            "nt": [{"ntty": "C", "nt_num": "QUEUED-CN-1", "nt_dt": "24-10-2020", "val": 100}],
        }
        new_supplier = {**supplier, "nt": [{**supplier["nt"][0], "nt_num": "QUEUED-CN-2"}]}
        self.addCleanup(
            frappe.db.delete, self.doctype, {"company_gstin": self.gstin, "sup_return_period": period}
        )

        responses = {"CDN": frappe._dict(cdn=[supplier]), "TCS": frappe._dict(tcs=self.test_data.tcs)}
        gstr_2a_api.return_value.get_data.side_effect = lambda action, return_period: responses.get(
            action, frappe._dict(error_type="no_docs_found")
        )
        download_gstr_2a(self.gstin, [period])
        cdn = self.get_doc(GSTRCategory.CDNR, bill_no="QUEUED-CN-1")
        tcs = self.get_doc(GSTRCategory.TCS, sup_return_period=period)

        responses["CDN"] = frappe._dict(token=frappe.generate_hash(length=10), est=1)
        download_gstr_2a(self.gstin, [period])
        self.assertTrue(frappe.db.exists(self.doctype, cdn.name))
        self.assertEqual(
            get_raw_return_data(self.gstin, ReturnType.GSTR2A.value, period)["cdn"][0]["nt"][0]["nt_num"],
            "QUEUED-CN-1",
        )

        isda = frappe.get_doc(
            {
                "doctype": self.doctype,
                "company_gstin": self.gstin,
                "classification": GSTRCategory.ISDA.value,
                "sup_return_period": period,
            }
        ).insert(ignore_permissions=True)
        store_raw_return_data(
            self.gstin, ReturnType.GSTR2A.value, period, {"isda": self.test_data.isd}, overwrite=False
        )

        log = self.retry_queued_cdn(period, frappe._dict(urls=[]), frappe._dict(cdn=[new_supplier]))
        raw = get_raw_return_data(self.gstin, ReturnType.GSTR2A.value, period)
        new_cdn = self.get_doc(GSTRCategory.CDNR, bill_no="QUEUED-CN-2")
        self.assertFalse(frappe.db.exists(self.doctype, cdn.name))
        self.assertTrue(frappe.db.exists(self.doctype, tcs.name))
        self.assertTrue(frappe.db.exists(self.doctype, isda.name))
        self.assertEqual(raw["cdn"][0]["nt"][0]["nt_num"], "QUEUED-CN-2")
        self.assertLessEqual({"cdn", "tcs", "isda"}, set(raw))

        log.db_set("request_id", frappe.generate_hash(length=10))
        log = self.retry_queued_cdn(period, frappe._dict(error_type="no_docs_found"))
        raw = get_raw_return_data(self.gstin, ReturnType.GSTR2A.value, period)
        self.assertFalse(frappe.db.exists(self.doctype, new_cdn.name))
        self.assertTrue(frappe.db.exists(self.doctype, tcs.name))
        self.assertTrue(frappe.db.exists(self.doctype, isda.name))
        self.assertNotIn("cdn", raw)
        self.assertLessEqual({"tcs", "isda"}, set(raw))
        self.assertFalse(log.request_id)
        self.assertTrue(log.data_not_found)

    def retry_queued_cdn(self, period, portal_response, files=None):
        log = frappe.get_last_doc(
            self.log_doctype,
            filters={
                "gstin": self.gstin,
                "return_type": ReturnType.GSTR2A.value,
                "return_period": period,
                "classification": GSTRCategory.CDNR.value,
            },
        )
        with (
            patch.object(ReturnsAPI, "__init__", return_value=None),
            patch.object(ReturnsAPI, "get", return_value=portal_response),
            patch.object(FilesAPI, "get_all", return_value=files),
        ):
            _download_queued_request(log)

        return log.reload()

    def test_gstr2a_isd(self):
        doc = self.get_doc(GSTRCategory.ISD)
        self.assertImportLog(GSTRCategory.ISD)
        self.assertDocumentEqual(
            {
                "bill_date": date(2016, 3, 3),
                "bill_no": "S0080",
                "doc_type": "ISD Invoice",
                "supplier_gstin": "16DEFPS8555D1Z7",
                "itc_availability": "Yes",
                "other_return_period": "122018",
                "amendment_type": "Receiver GSTIN Amended",
                "is_amended": 1,
                "document_value": 80,
                "igst": 20,
                "cgst": 20,
                "sgst": 20,
                "cess": 20,
                "is_downloaded_from_2a": 1,
            },
            doc,
        )

    def test_gstr2a_isda(self):
        # No such API exists. Its merged with ISD.
        pass

    def test_gstr2a_impg(self):
        doc = self.get_doc(GSTRCategory.IMPG)
        self.assertImportLog(GSTRCategory.IMPG)
        self.assertDocumentEqual(
            {
                "bill_date": date(2019, 11, 18),
                "port_code": "18272A",
                "bill_no": "2566282",
                "doc_type": "Bill of Entry",
                "is_amended": 0,
                "document_value": 246.54,
                "taxable_value": 123.02,
                "igst": 123.02,
                "cess": 0.5,
                "is_downloaded_from_2a": 1,
            },
            doc,
        )

    def test_gstr2a_impgsez(self):
        doc = self.get_doc(GSTRCategory.IMPGSEZ)
        self.assertImportLog(GSTRCategory.IMPGSEZ)
        self.assertDocumentEqual(
            {
                "bill_date": date(2019, 11, 18),
                "port_code": "18272A",
                "bill_no": "2566282",
                "doc_type": "Bill of Entry",
                "supplier_gstin": self.gstin,
                "supplier_name": "GSTN",
                "is_amended": 0,
                "document_value": 246.54,
                "taxable_value": 123.02,
                "igst": 123.02,
                "cgst": 0,
                "sgst": 0,
                "cess": 0.5,
                "is_downloaded_from_2a": 1,
            },
            doc,
        )

    def test_gstr2a_ecom(self):
        doc = self.get_doc(GSTRCategory.ECOM)
        self.assertImportLog(GSTRCategory.ECOM)
        self.assertDocumentEqual(
            {
                "bill_no": "ECO-001",
                "bill_date": date(2019, 11, 24),
                "doc_type": "Invoice",
                "supplier_gstin": self.gstin,
                "supply_type": "Regular",
                "place_of_supply": "06-Haryana",
                "document_value": 1180,
                "taxable_value": 1000,
                "igst": 0,
                "cgst": 90,
                "sgst": 90,
                "cess": 0,
                "is_downloaded_from_2a": 1,
                "items": [
                    {
                        "item_number": 1,
                        "rate": 18,
                        "taxable_value": 1000,
                        "igst": 0,
                        "cgst": 90,
                        "sgst": 90,
                        "cess": 0,
                    }
                ],
            },
            doc,
        )

    def test_gstr2a_ecoma(self):
        doc = self.get_doc(GSTRCategory.ECOMA)
        self.assertImportLog(GSTRCategory.ECOMA)
        self.assertDocumentEqual(
            {
                "bill_no": "ECO-001-A",
                "bill_date": date(2019, 11, 25),
                "original_bill_no": "ECO-001",
                "original_bill_date": date(2019, 11, 24),
                "doc_type": "Invoice",
                "supplier_gstin": self.gstin,
                "amendment_type": "Receiver GSTIN Amended",
                "document_value": 1180,
                "taxable_value": 1000,
                "cgst": 90,
                "sgst": 90,
                "is_downloaded_from_2a": 1,
            },
            doc,
        )

    def test_gstr2a_tds(self):
        doc = self.get_doc(GSTRCategory.TDS)
        self.assertImportLog(GSTRCategory.TDS)
        self.assertDocumentEqual(
            {
                "supplier_gstin": "24AANFA2543R1ZG",
                "supplier_name": "Test Deductor",
                "sup_return_period": "022020",
                "taxable_value": 10000,
                "igst": 0,
                "cgst": 100,
                "sgst": 100,
                "document_value": 10000,
                "is_downloaded_from_2a": 1,
            },
            doc,
        )

    def test_gstr2a_tcs(self):
        doc = self.get_doc(GSTRCategory.TCS)
        self.assertImportLog(GSTRCategory.TCS)
        self.assertDocumentEqual(
            {
                "supplier_gstin": self.gstin,
                "sup_return_period": self.return_period,
                "taxable_value": 48000,
                "igst": 0,
                "cgst": 240,
                "sgst": 240,
                "cess": 0,
                "document_value": 50000,
                "is_downloaded_from_2a": 1,
            },
            doc,
        )

    def test_gstr2a_tds_tcs_across_periods(self):
        # TDS/TCS records have no bill number/date. Downloading the same deductor
        # (TDS) / collector (TCS) across multiple periods must yield one distinct
        # record per period, not a single record overwritten by the latest period.
        deductor = "27AAPFU0939F1ZV"
        periods = ("052020", "062020")
        section_data = {
            "tds": {"gstin_deductor": deductor, "amt_ded": 10000, "iamt": 0, "camt": 100, "samt": 100},
            "tcs": {
                "etin": deductor,
                "sup_val": 50000,
                "tx_val": 48000,
                "iamt": 0,
                "camt": 240,
                "samt": 240,
                "csamt": 0,
            },
        }

        for section, record in section_data.items():
            for period in periods:
                if section == "tds":
                    record["month"] = period

                save_gstr_2a(
                    self.gstin,
                    period,
                    frappe._dict({"gstin": self.gstin, "fp": period, section: [record]}),
                )

            classification = section.upper()
            stored_periods = frappe.get_all(
                "GST Inward Supply",
                filters={
                    "company_gstin": self.gstin,
                    "classification": classification,
                    "supplier_gstin": deductor,
                },
                pluck="sup_return_period",
            )
            self.assertCountEqual(
                stored_periods,
                periods,
                msg=f"{classification}: expected one record per period, got {stored_periods}",
            )

    def test_gstr2a_ecom_runs_amendment_linking(self):
        # ECOM docs now run the amendment machinery: an ECOM invoice carrying an
        # amendment period (aspd) is stamped match_status="Amended" in before_save.
        save_gstr_2a(
            self.gstin,
            "072020",
            frappe._dict(
                {
                    "gstin": self.gstin,
                    "fp": "072020",
                    "ecom": [
                        {
                            "ctin": self.gstin,
                            "inv": [
                                {
                                    "inum": "ECO-AMD-001",
                                    "idt": "24-07-2020",
                                    "val": 1180,
                                    "pos": "06",
                                    "rchrg": "N",
                                    "inv_typ": "R",
                                    "aspd": "May-20",
                                    "itms": [
                                        {
                                            "num": 1,
                                            "itm_det": {"rt": 18, "txval": 1000, "camt": 90, "samt": 90},
                                        }
                                    ],
                                }
                            ],
                        }
                    ],
                }
            ),
        )

        doc = frappe.get_doc(
            "GST Inward Supply",
            {"company_gstin": self.gstin, "classification": "ECOM", "bill_no": "ECO-AMD-001"},
        )
        self.assertEqual(doc.other_return_period, "052020")
        self.assertEqual(doc.match_status, "Amended")
