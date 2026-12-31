from datetime import date
from unittest.mock import patch

import frappe
from frappe import parse_json, read_file
from frappe.tests import IntegrationTestCase

from india_compliance.gst_india.doctype.gst_return_log.gst_return_log import get_raw_return_data
from india_compliance.gst_india.utils import get_data_file_path, get_party_for_gstin, merge_dicts
from india_compliance.gst_india.utils.gstr_2 import (
    GSTRCategory,
    download_gstr_2b,
    save_gstr,
    save_gstr_2b,
)
from india_compliance.gst_india.utils.gstr_2.gstr_2b import GSTR2b
from india_compliance.gst_india.utils.gstr_2.test_gstr_2a import TestGSTRMixin
from india_compliance.gst_india.utils.gstr_utils import ReturnType


class TestGSTR2b(TestGSTRMixin, IntegrationTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        cls.gstin = "01AABCE2207R1Z5"
        cls.company = get_party_for_gstin(cls.gstin, "Company")
        cls.return_period = "032020"
        cls.doctype = "GST Inward Supply"
        cls.log_doctype = "GSTR Import Log"
        cls.test_data = parse_json(read_file(get_data_file_path("test_gstr_2b_v4_0.json")))

        save_gstr_2b(
            cls.gstin,
            cls.return_period,
            cls.test_data,
        )

    def test_gstr2b_b2b(self):
        doc = self.get_doc(GSTRCategory.B2B)
        self.assertImportLog()
        self.assertDocumentEqual(
            {
                "company_gstin": "01AABCE2207R1Z5",
                "return_period_2b": "032020",
                "gen_date_2b": date(2020, 4, 14),
                "supplier_gstin": "01AABCE2207R1Z5",
                "supplier_name": "GSTN",
                "gstr_1_filing_date": date(2019, 11, 18),
                "sup_return_period": "112019",
                "bill_no": "S008400",
                "supply_type": "Regular",
                "bill_date": date(2016, 11, 24),
                "document_value": 729248.16,
                "place_of_supply": "06-Haryana",
                "is_reverse_charge": 0,
                "itc_availability": "No",
                "reason_itc_unavailability": (
                    "POS and supplier state are same but recipient state is different"
                ),
                "diffprcnt": "1",
                "irn_source": "e-Invoice",
                "irn_number": ("897ADG56RTY78956HYUG90BNHHIJK453GFTD99845672FDHHHSHGFH4567FG56TR"),
                "irn_gen_date": date(2019, 12, 24),
                "doc_type": "Invoice",
                "taxable_value": 12200,
                "igst": 183,
                "cgst": 0,
                "sgst": 0,
                "cess": 0,
                "is_downloaded_from_2b": 1,
                "is_supplier_return_filed": 1,
            },
            doc,
        )

    def test_gstr2b_b2ba(self):
        doc = self.get_doc(GSTRCategory.B2BA)
        self.assertDocumentEqual(
            {
                "company_gstin": "01AABCE2207R1Z5",
                "return_period_2b": "032020",
                "gen_date_2b": date(2020, 4, 14),
                "supplier_gstin": "01AABCE2207R1Z5",
                "supplier_name": "GSTN",
                "gstr_1_filing_date": date(2019, 11, 18),
                "sup_return_period": "112019",
                "bill_no": "S008400",
                "supply_type": "Regular",
                "bill_date": date(2016, 11, 24),
                "document_value": 729248.16,
                "place_of_supply": "06-Haryana",
                "is_reverse_charge": 0,
                "itc_availability": "No",
                "reason_itc_unavailability": (
                    "POS and supplier state are same but recipient state is different"
                ),
                "diffprcnt": "1",
                "original_bill_no": "S008400",
                "original_bill_date": date(2016, 11, 24),
                "doc_type": "Invoice",
                "taxable_value": 12200,
                "igst": 183,
                "cgst": 0,
                "sgst": 0,
                "cess": 0,
                "is_downloaded_from_2b": 1,
                "is_supplier_return_filed": 1,
            },
            doc,
        )

    def test_gstr2b_ecom(self):
        doc = self.get_doc(GSTRCategory.ECOM)
        self.assertDocumentEqual(
            {
                "supplier_gstin": "07USERR0205A1ZS",
                "supplier_name": "GSTN",
                "gstr_1_filing_date": date(2023, 8, 26),
                "sup_return_period": "052023",
                "bill_no": "E123",
                "supply_type": "Regular",
                "bill_date": date(2023, 5, 1),
                "document_value": 234324234,
                "place_of_supply": "23-Madhya Pradesh",
                "is_reverse_charge": 0,
                "itc_availability": "Yes",
                "diffprcnt": "1",
                "irn_source": "e-Invoice",
                "irn_number": ("897ADG56RTY78956HYUG90BNHHIJK453GFTD99845672FDHHHSHGFH4567FG56TR"),
                "irn_gen_date": date(2019, 12, 24),
                "doc_type": "Invoice",
                "taxable_value": 12200,
                "igst": 183,
                "cgst": 0,
                "sgst": 0,
                "cess": 0,
                "is_downloaded_from_2b": 1,
                "is_supplier_return_filed": 1,
            },
            doc,
        )

    def test_gstr2b_ecoma(self):
        doc = self.get_doc(GSTRCategory.ECOMA)
        self.assertDocumentEqual(
            {
                "supplier_gstin": "07USERR0205A1ZS",
                "supplier_name": "GSTN",
                "gstr_1_filing_date": date(2023, 8, 26),
                "sup_return_period": "052023",
                "bill_no": "E123",
                "supply_type": "Regular",
                "bill_date": date(2023, 5, 1),
                "document_value": 234324234,
                "place_of_supply": "23-Madhya Pradesh",
                "is_reverse_charge": 0,
                "itc_availability": "Yes",
                "diffprcnt": "1",
                "original_bill_no": None,
                "original_bill_date": None,
                "doc_type": "Invoice",
                "taxable_value": 12200,
                "igst": 183,
                "cgst": 0,
                "sgst": 0,
                "cess": 0,
                "is_downloaded_from_2b": 1,
                "is_supplier_return_filed": 1,
            },
            doc,
        )

    def test_gstr2b_cdnr(self):
        doc = self.get_doc(GSTRCategory.CDNR)
        self.assertDocumentEqual(
            {
                "return_period_2b": "032020",
                "gen_date_2b": date(2020, 4, 14),
                "supplier_gstin": "01AAAAP1208Q1ZS",
                "supplier_name": "GSTN",
                "gstr_1_filing_date": date(2019, 11, 18),
                "sup_return_period": "112019",
                "bill_no": "533515",
                "supply_type": "Regular",
                "bill_date": date(2016, 9, 23),
                "document_value": 729248.16,
                "place_of_supply": "01-Jammu and Kashmir",
                "is_reverse_charge": 0,
                "itc_availability": "No",
                "reason_itc_unavailability": "Return filed post annual cut-off",
                "diffprcnt": "1",
                "irn_source": "e-Invoice",
                "irn_number": ("897ADG56RTY78956HYUG90BNHHIJK453GFTD99845672FDHHHSHGFH4567FG56TR"),
                "irn_gen_date": date(2019, 12, 24),
                "doc_type": "Credit Note",
                "taxable_value": 12200,
                "igst": 183,
                "cgst": 0,
                "sgst": 0,
                "cess": 0,
                "is_downloaded_from_2b": 1,
                "is_supplier_return_filed": 1,
            },
            doc,
        )

    def test_gstr2b_cdnra(self):
        doc = self.get_doc(GSTRCategory.CDNRA)
        self.assertDocumentEqual(
            {
                "return_period_2b": "032020",
                "gen_date_2b": date(2020, 4, 14),
                "supplier_gstin": "01AAAAP1208Q1ZS",
                "supplier_name": "GSTN",
                "gstr_1_filing_date": date(2019, 11, 18),
                "sup_return_period": "112019",
                "original_bill_no": "533515",
                "original_bill_date": date(2016, 9, 23),
                "original_doc_type": "Credit Note",
                "bill_no": "533515",
                "supply_type": "Regular",
                "bill_date": date(2016, 9, 23),
                "document_value": 729248.16,
                "place_of_supply": "01-Jammu and Kashmir",
                "is_reverse_charge": 0,
                "itc_availability": "No",
                "reason_itc_unavailability": "Return filed post annual cut-off",
                "diffprcnt": "1",
                "doc_type": "Credit Note",
                "taxable_value": 12200,
                "igst": 183,
                "cgst": 0,
                "sgst": 0,
                "cess": 0,
                "is_downloaded_from_2b": 1,
                "is_supplier_return_filed": 1,
            },
            doc,
        )

        # the supplier amends the same note again in a later month
        original = self.get_doc(GSTRCategory.CDNR)
        supplier = self.test_data["data"]["docdata"]["cdnra"][0]
        docdata = {"cdnra": [{**supplier, "nt": [{**supplier["nt"][0], "ntnum": "533515-A2"}]}]}
        save_gstr_2b(
            self.gstin,
            "042020",
            frappe._dict(
                data=frappe._dict(gstin=self.gstin, gendt=self.test_data["data"]["gendt"], docdata=docdata)
            ),
        )

        latest = self.get_doc(GSTRCategory.CDNRA, bill_no="533515-A2")
        original.reload()
        doc.reload()
        self.assertEqual(original.link_name, latest.name)
        self.assertEqual((doc.match_status, doc.link_name), ("Amended", latest.name))

    def test_gstr2b_isd(self):
        doc = self.get_doc(GSTRCategory.ISD, supplier_gstin="16DEFPS8555D1Z7")
        self.assertDocumentEqual(
            {
                "return_period_2b": "032020",
                "gen_date_2b": date(2020, 4, 14),
                "gstr_1_filing_date": date(2020, 3, 2),
                "sup_return_period": "022020",
                "supplier_gstin": "16DEFPS8555D1Z7",
                "supplier_name": "GSTN",
                "doc_type": "ISD Invoice",
                "bill_no": "S0080",
                "bill_date": date(2016, 3, 3),
                "itc_availability": "Yes",
                "document_value": 400,
                "igst": 0,
                "cgst": 200,
                "sgst": 200,
                "cess": 0,
                "is_downloaded_from_2b": 1,
                "is_supplier_return_filed": 1,
            },
            doc,
        )

    def test_rejecting_one_isd_document_leaves_the_others(self):
        """A rejected document is looked up by the same filters that stored it and deleted. Only
        that one goes: the distributor's other documents in the same 2B stay."""
        supplier = {"supplier_gstin": "27AABCE2207R1Z5"}
        invoice = self.get_doc(GSTRCategory.ISD, **supplier, bill_no="S9001")
        credit_note = self.get_doc(GSTRCategory.ISD, **supplier, bill_no="S9003")

        other_gstin = "24AAQCA8719H1ZC"
        distributor = {
            "ctin": "27AABCE2207R1Z5",
            "trdnm": "GSTN Mixed Eligibility",
            "supprd": "022020",
            "supfildt": "02-03-2020",
        }
        other_gstin_document = {
            "doctyp": "ISDC",
            "docnum": "S9999",
            "docdt": "03-03-2016",
            "igst": 0,
            "cgst": 50,
            "sgst": 50,
            "cess": 0,
            "itcelg": "Y",
        }
        save_gstr_2b(
            other_gstin,
            "072020",
            frappe._dict(
                data=frappe._dict(
                    gstin=other_gstin,
                    gendt=self.test_data["data"]["gendt"],
                    docdata={"isd": [{**distributor, "doclist": [other_gstin_document]}]},
                )
            ),
        )
        other_gstin_row = frappe.db.get_value(
            self.doctype, {"company_gstin": other_gstin, "bill_no": "S9999"}
        )

        rejected = frappe._dict(
            data=frappe._dict(
                gstin=self.gstin,
                gendt=self.test_data["data"]["gendt"],
                docdata={},
                docRejdata={
                    "isd": [
                        {
                            "ctin": "27AABCE2207R1Z5",
                            "trdnm": "GSTN Mixed Eligibility",
                            "supprd": "022020",
                            "supfildt": "02-03-2020",
                            "doclist": [
                                {
                                    "doctyp": "ISDC",
                                    "docnum": "S9003",
                                    "docdt": "03-03-2016",
                                    "igst": 0,
                                    "cgst": 50,
                                    "sgst": 50,
                                    "cess": 0,
                                    "itcelg": "Y",
                                },
                                other_gstin_document,
                            ],
                        }
                    ]
                },
            )
        )
        save_gstr_2b(self.gstin, self.return_period, rejected)

        self.assertFalse(frappe.db.exists(self.doctype, credit_note.name))
        self.assertTrue(frappe.db.exists(self.doctype, invoice.name))
        self.assertTrue(frappe.db.exists(self.doctype, other_gstin_row))

    def test_isd_credit_note_sharing_the_invoice_number_is_its_own_row(self):
        supplier = self.test_data["data"]["docdata"]["isd"][2]
        self.assertEqual(supplier["ctin"], "29AABCE2207R1Z5")
        supplier_isd = {**supplier, "doclist": [supplier["doclist"][0]]}  # doctyp ISDI, cgst 300
        supplier_isd_credit_note = {**supplier, "doclist": [supplier["doclist"][1]]}  # doctype ISDC, cgst 30
        period = "042020"

        GSTR2b(self.company, self.gstin, period, GSTRCategory.ISD.value).create_transactions(
            [supplier_isd], None
        )
        GSTR2b(self.company, self.gstin, period, GSTRCategory.ISD.value).create_transactions(
            [supplier_isd_credit_note], None
        )

        invoice = self.get_doc(
            GSTRCategory.ISD, supplier_gstin="29AABCE2207R1Z5", bill_no="S9010", doc_type="ISD Invoice"
        )
        credit_note = self.get_doc(
            GSTRCategory.ISD, supplier_gstin="29AABCE2207R1Z5", bill_no="S9010", doc_type="ISD Credit Note"
        )
        self.assertNotEqual(invoice.name, credit_note.name)
        self.assertEqual(credit_note.return_period_2b, period)
        self.assertEqual(invoice.return_period_2b, "")

    def test_isd_number_reported_as_eligible_and_ineligible_settles_each_half_separately(self):
        period = "052020"
        ctin = "27AABCE2207R1Z5"
        supplier = {
            "ctin": ctin,
            "trdnm": "GSTN Mixed Eligibility",
            "supprd": "022020",
            "supfildt": "02-03-2020",
        }

        def doclist(*eligibility):
            return [
                {
                    "doctyp": "ISDI",
                    "docnum": "S9500",
                    "docdt": "03-03-2016",
                    "igst": 0,
                    "cgst": 200,
                    "sgst": 200,
                    "cess": 0,
                    "itcelg": itcelg,
                }
                for itcelg in eligibility
            ]

        # what save_gstr does
        GSTR2b(self.company, self.gstin, period, GSTRCategory.ISD.value).create_transactions(
            [{**supplier, "doclist": doclist("Y", "N")}], None
        )

        eligible = self.get_doc(
            GSTRCategory.ISD, supplier_gstin=ctin, bill_no="S9500", itc_availability="Yes"
        )
        ineligible = self.get_doc(
            GSTRCategory.ISD, supplier_gstin=ctin, bill_no="S9500", itc_availability="No"
        )
        self.assertNotEqual(eligible.name, ineligible.name)
        self.assertEqual(eligible.return_period_2b, period)
        self.assertEqual(ineligible.return_period_2b, period)

        GSTR2b(self.company, self.gstin, period, GSTRCategory.ISD.value).create_transactions(
            [{**supplier, "doclist": doclist("Y")}], None
        )

        eligible.reload()
        ineligible.reload()

        self.assertEqual(eligible.return_period_2b, period)
        self.assertEqual(eligible.is_downloaded_from_2b, 1)
        self.assertEqual(ineligible.return_period_2b, "")
        self.assertEqual(ineligible.is_downloaded_from_2b, 0)

    def test_gstr2b_isda(self):
        doc = self.get_doc(GSTRCategory.ISDA, supplier_gstin="16DEFPS8555D1Z7")
        self.assertDocumentEqual(
            {
                "return_period_2b": "032020",
                "gen_date_2b": date(2020, 4, 14),
                "gstr_1_filing_date": date(2020, 3, 2),
                "sup_return_period": "022020",
                "supplier_gstin": "16DEFPS8555D1Z7",
                "supplier_name": "GSTN",
                "original_doc_type": "ISD Credit Note",
                "original_bill_no": "1004",
                "original_bill_date": date(2016, 3, 2),
                "doc_type": "ISD Invoice",
                "bill_no": "S0080",
                "bill_date": date(2016, 3, 3),
                "itc_availability": "Yes",
                "document_value": 400,
                "igst": 0,
                "cgst": 200,
                "sgst": 200,
                "cess": 0,
                "is_downloaded_from_2b": 1,
                "is_supplier_return_filed": 1,
            },
            doc,
        )

    def test_gstr2b_isd_keeps_each_distribution_apart(self):
        """Supplier 27AABCE2207R1Z5 reports three rows: an eligible distribution and an ineligible
        one, distributed under their own numbers per Rule 39(1)(b), and a credit note. Each is its
        own inward supply, and each keeps the amounts and eligibility it was reported with."""
        stored = frappe.get_all(
            self.doctype,
            filters={
                "company_gstin": self.gstin,
                "classification": GSTRCategory.ISD.value,
                "supplier_gstin": "27AABCE2207R1Z5",
            },
            fields=["name", "doc_type", "bill_no", "cgst", "sgst", "document_value", "itc_availability"],
        )

        self.assertEqual(len(stored), 3)

        by_key = {(row.doc_type, row.bill_no): row for row in stored}
        self.assertEqual(
            set(by_key),
            {("ISD Invoice", "S9001"), ("ISD Invoice", "S9002"), ("ISD Credit Note", "S9003")},
        )

        # each distribution keeps its own amounts and its own eligibility
        eligible = by_key[("ISD Invoice", "S9001")]
        self.assertEqual(
            (eligible.cgst, eligible.sgst, eligible.document_value, eligible.itc_availability),
            (200, 200, 400, "Yes"),
        )

        ineligible = by_key[("ISD Invoice", "S9002")]
        self.assertEqual(
            (ineligible.cgst, ineligible.sgst, ineligible.document_value, ineligible.itc_availability),
            (100, 100, 200, "No"),
        )

        credit_note = by_key[("ISD Credit Note", "S9003")]
        self.assertEqual((credit_note.cgst, credit_note.sgst), (50, 50))

        # no item rows: the portal reports ISD as a flat record
        self.assertFalse(frappe.get_doc(self.doctype, eligible.name).items)

    def test_gstr2b_impg(self):
        doc = self.get_doc(GSTRCategory.IMPG)
        self.assertDocumentEqual(
            {
                "return_period_2b": "032020",
                "gen_date_2b": date(2020, 4, 14),
                "doc_type": "Bill of Entry",
                "port_code": "18272A",
                "bill_no": "2566282",
                "bill_date": date(2019, 11, 18),
                "is_amended": 0,
                "document_value": 246.54,
                "taxable_value": 123.02,
                "igst": 123.02,
                "cess": 0.5,
                "is_downloaded_from_2b": 1,
            },
            doc,
        )

    def test_gstr2b_impgsez(self):
        doc = self.get_doc(GSTRCategory.IMPGSEZ)
        self.assertDocumentEqual(
            {
                "return_period_2b": "032020",
                "gen_date_2b": date(2020, 4, 14),
                "supplier_gstin": "01AABCE2207R1Z5",
                "supplier_name": "GSTN",
                "doc_type": "Bill of Entry",
                "port_code": "18272A",
                "bill_no": "2566282",
                "bill_date": date(2019, 11, 18),
                "is_amended": 0,
                "document_value": 246.54,
                "taxable_value": 123.02,
                "igst": 123.02,
                "cess": 0.5,
                "is_downloaded_from_2b": 1,
            },
            doc,
        )

    def test_impg_return_period_persists_on_redownload(self):
        """
        A 2B re-download must not clear return_period_2b for IMPG rows.
        """
        doc = self.get_doc(GSTRCategory.IMPG)
        self.assertEqual(doc.return_period_2b, self.return_period)
        self.assertEqual(doc.is_downloaded_from_2b, 1)

        other_gstin = "24AAQCA8719H1ZC"
        other_gstin_b2b = {
            **self.test_data["data"]["docdata"]["b2b"][0],
            "inv": [{**self.test_data["data"]["docdata"]["b2b"][0]["inv"][0], "inum": "OTHER-GSTIN-1"}],
        }
        other_gstin_data = frappe._dict(
            data=frappe._dict(
                gstin=other_gstin, gendt=self.test_data["data"]["gendt"], docdata={"b2b": [other_gstin_b2b]}
            )
        )

        for gstin, data in ((self.gstin, self.test_data), (other_gstin, other_gstin_data)):
            with self.subTest(gstin=gstin):
                save_gstr_2b(gstin, self.return_period, data)

                for category in (GSTRCategory.IMPG, GSTRCategory.B2B):
                    doc = self.get_doc(category)
                    self.assertEqual(doc.return_period_2b, self.return_period)
                    self.assertEqual(doc.is_downloaded_from_2b, 1)

        self.assertEqual(
            frappe.db.get_value(
                self.doctype, {"company_gstin": other_gstin, "bill_no": "OTHER-GSTIN-1"}, "return_period_2b"
            ),
            self.return_period,
        )

    @patch("india_compliance.gst_india.utils.gstr_2.GSTR2bAPI")
    def test_multi_file_download_keeps_every_files_invoices(self, gstr_2b_api):
        period = "092020"
        supplier = self.test_data["data"]["docdata"]["b2b"][0]
        files = {
            file_num: frappe._dict(
                gstin=self.gstin,
                gendt=self.test_data["data"]["gendt"],
                docdata={
                    "b2b": [{**supplier, "inv": [{**supplier["inv"][0], "inum": f"MULTI-FILE-{file_num}"}]}]
                },
            )
            for file_num in (1, 2)
        }
        gstr_2b_api.return_value.get_data.side_effect = lambda return_period, file_num=None: frappe._dict(
            data=files[file_num] if file_num else frappe._dict(fc=2)
        )

        download_gstr_2b(self.gstin, [period])
        self.assert_every_file_kept(period)

        gstr_2b_api.return_value.get_data.side_effect = lambda return_period, file_num=None: (
            frappe._dict(error_type="queued")
            if file_num == 2
            else frappe._dict(data=files[file_num] if file_num else frappe._dict(fc=2))
        )

        with self.assertRaisesRegex(frappe.ValidationError, "GSTR-2B file 2 of 2"):
            download_gstr_2b(self.gstin, [period])

        self.assert_every_file_kept(period)

    @patch("india_compliance.gst_india.utils.gstr_2.GSTR2bAPI")
    @patch("india_compliance.gst_india.utils.gstr_2.is_gstr_3b_filed_on_portal", return_value=False)
    def test_unhandled_portal_answer_is_reported_not_skipped(self, _, gstr_2b_api):
        not_generated, unknown_answer, downloaded, before_cutoff = "102020", "112020", "122020", "012021"
        supplier = self.test_data["data"]["docdata"]["b2b"][0]
        data = frappe._dict(
            gstin=self.gstin,
            gendt=self.test_data["data"]["gendt"],
            docdata={
                "b2b": [{**supplier, "inv": [{**supplier["inv"][0], "inum": "AFTER-UNHANDLED-ANSWER"}]}]
            },
        )
        answers = {
            not_generated: frappe._dict(error_type="not_generated"),
            unknown_answer: frappe._dict(
                error_type="unknown_portal_error", error=frappe._dict(message="Unexpected reply")
            ),
            downloaded: frappe._dict(data=data),
            before_cutoff: frappe._dict(error_type="requested_before_cutoff_date"),
        }
        gstr_2b_api.return_value.get_data.side_effect = answers.get

        with patch("frappe.publish_realtime") as publish:
            download_gstr_2b(self.gstin, list(answers))

        events = {call.args[0]: call.args[1] for call in publish.call_args_list}
        messages = {
            call.args[1]["indicator"]: call.args[1]["message"]
            for call in publish.call_args_list
            if call.args[0] == "gstr_2a_2b_download_message"
        }
        self.assertIn(
            f"return period {unknown_answer} from the GST Portal: Unexpected reply", messages["red"]
        )
        self.assertNotIn(before_cutoff, messages["red"])
        self.assertIn(before_cutoff, messages["orange"])
        self.assertEqual(events["regenerate_gstr_2b"], {"gstin": self.gstin, "return_period": not_generated})
        self.assertTrue(events["update_2a_2b_transactions_progress"]["is_last_period"])

        self.assertEqual(
            frappe.db.get_value(self.doctype, {"bill_no": "AFTER-UNHANDLED-ANSWER"}, "return_period_2b"),
            downloaded,
        )
        self.assertFalse(
            frappe.db.exists(
                self.log_doctype,
                {
                    "gstin": self.gstin,
                    "return_type": ReturnType.GSTR2B.value,
                    "return_period": ("in", [unknown_answer, before_cutoff]),
                },
            )
        )

        # the form shows success 1s after the last month first reaches 100%, so the warning must come first
        with patch("frappe.publish_realtime") as publish:
            download_gstr_2b(self.gstin, [unknown_answer, downloaded])

        sent = [
            (call.args[0], call.args[1].get("return_period"), call.args[1].get("current_progress"))
            for call in publish.call_args_list
        ]
        self.assertLess(
            sent.index(("gstr_2a_2b_download_message", None, None)),
            sent.index(("update_2a_2b_transactions_progress", downloaded, 100)),
        )

    def assert_every_file_kept(self, period):
        self.assertEqual(
            dict(
                frappe.get_all(
                    self.doctype,
                    filters={"company_gstin": self.gstin, "bill_no": ("like", "MULTI-FILE-%")},
                    fields=["bill_no", "return_period_2b"],
                    as_list=True,
                )
            ),
            {"MULTI-FILE-1": period, "MULTI-FILE-2": period},
        )

        raw = get_raw_return_data(self.gstin, ReturnType.GSTR2B.value, period)
        self.assertEqual(
            [invoice["inum"] for supplier in raw["docdata"]["b2b"] for invoice in supplier["inv"]],
            ["MULTI-FILE-1", "MULTI-FILE-2"],
        )

    @patch("india_compliance.gst_india.utils.gstr_2.can_fetch_gstin_info", return_value=True)
    @patch("india_compliance.gst_india.utils.gstr_2.update_gstr_returns_info")
    @patch("india_compliance.gst_india.utils.gstr_2.GSTR2bAPI")
    def test_not_generated_period_with_3b_filed_is_not_regenerated(self, gstr_2b_api, returns_info, _):
        """GSTN refuses to regenerate 2B once 3B is filed (IMS2B007), and later periods went undownloaded."""
        filed_in_log, filed_on_portal, unfiled, generated = "042020", "052020", "062020", "072020"
        frappe.get_doc(
            doctype="GST Return Log",
            company=self.company,
            gstin=self.gstin,
            return_type="GSTR3B",
            return_period=filed_in_log,
            filing_status="Filed",
            acknowledgement_number="AA0104200000001",
        ).insert(ignore_if_duplicate=True)
        returns_info.return_value = [
            {"return_type": "GSTR3B", "return_period": filed_on_portal, "status": "Filed"}
        ]

        supplier = self.test_data["data"]["docdata"]["b2b"][0]
        data = frappe._dict(
            gstin=self.gstin,
            gendt=self.test_data["data"]["gendt"],
            docdata={"b2b": [{**supplier, "inv": [{**supplier["inv"][0], "inum": "AFTER-NOT-GENERATED"}]}]},
        )
        gstr_2b_api.return_value.get_data.side_effect = lambda return_period, file_num=None: (
            frappe._dict(data=data)
            if return_period == generated
            else frappe._dict(error_type="not_generated")
        )

        with patch("frappe.publish_realtime") as publish:
            download_gstr_2b(self.gstin, [filed_in_log, filed_on_portal, unfiled, generated])

        for period in (filed_in_log, filed_on_portal):
            self.assertDocumentEqual(
                {"data_not_found": 1, "dont_redownload": 1},
                frappe.get_doc(
                    self.log_doctype,
                    {"gstin": self.gstin, "return_type": ReturnType.GSTR2B.value, "return_period": period},
                ),
            )

        regenerate = [call.args[1] for call in publish.call_args_list if call.args[0] == "regenerate_gstr_2b"]
        self.assertEqual(regenerate, [{"gstin": self.gstin, "return_period": unfiled}])
        self.assertEqual(
            frappe.db.get_value(self.doctype, {"bill_no": "AFTER-NOT-GENERATED"}, "return_period_2b"),
            generated,
        )

    def test_same_bill_number_of_another_financial_year_is_settled_on_its_own(self):
        period = "082020"
        supplier = self.test_data["data"]["docdata"]["b2b"][0]
        invoices = {
            bill_date: {**supplier["inv"][0], "inum": "SAME-NO-1", "dt": bill_date}
            for bill_date in ("10-03-2019", "10-03-2020")
        }

        def download(*bill_dates):
            docdata = {"b2b": [{**supplier, "inv": [invoices[bill_date] for bill_date in bill_dates]}]}
            save_gstr_2b(
                self.gstin,
                period,
                frappe._dict(
                    data=frappe._dict(
                        gstin=self.gstin, gendt=self.test_data["data"]["gendt"], docdata=docdata
                    )
                ),
            )
            return dict(
                frappe.get_all(
                    self.doctype,
                    filters={"company_gstin": self.gstin, "bill_no": "SAME-NO-1"},
                    fields=["bill_date", "return_period_2b"],
                    as_list=True,
                )
            )

        self.assertEqual(
            download("10-03-2019", "10-03-2020"), {date(2019, 3, 10): period, date(2020, 3, 10): period}
        )
        self.assertEqual(download("10-03-2020"), {date(2019, 3, 10): "", date(2020, 3, 10): period})

    def test_rejecting_an_amended_invoice_keeps_its_amendment(self):
        supplier = self.test_data["data"]["docdata"]["b2b"][0]
        amended_supplier = self.test_data["data"]["docdata"]["b2ba"][0]
        invoice = {**supplier["inv"][0], "inum": "AMENDED-NO-1"}
        amendment = {**amended_supplier["inv"][0], "oinum": "AMENDED-NO-1", "inum": "AMENDED-NO-1"}

        def download(period, docdata, rejected=None):
            save_gstr_2b(
                self.gstin,
                period,
                frappe._dict(
                    data=frappe._dict(
                        gstin=self.gstin,
                        gendt=self.test_data["data"]["gendt"],
                        docdata=docdata,
                        docRejdata=rejected,
                    )
                ),
            )

        # file and amend
        download("062021", {"b2b": [{**supplier, "inv": [invoice]}]})
        download("072021", {"b2ba": [{**amended_supplier, "inv": [amendment]}]})
        original = self.get_doc(GSTRCategory.B2B, bill_no="AMENDED-NO-1")
        amended = self.get_doc(GSTRCategory.B2BA, bill_no="AMENDED-NO-1")
        self.assertEqual((original.link_doctype, original.link_name), (self.doctype, amended.name))

        # reject in IMS
        download("062021", {}, {"b2b": [{**supplier, "inv": [invoice]}]})

        self.assertFalse(frappe.db.exists(self.doctype, original.name))
        self.assertTrue(frappe.db.exists(self.doctype, amended.name))


class TestEmptyPeriodProgress(IntegrationTestCase):
    def test_month_with_nothing_to_save_still_reports_done(self):
        """No save event means the sync progress never closes on screen."""
        with patch("frappe.publish_realtime") as publish:
            save_gstr("01AABCE2207R1Z5", ReturnType.GSTR2B, "032020", {"b2b": []})

        publish.assert_called_once()
        event, message = publish.call_args.args[:2]
        self.assertEqual(event, "update_2a_2b_transactions_progress")
        self.assertEqual(message, {"current_progress": 100, "return_period": "032020"})


class TestMultiFileRawMerge(IntegrationTestCase):
    def test_docs_concat_summary_comes_with_the_first_file(self):
        combined = {}
        file1 = {"itcsumm": {"itcavl": 100}, "docdata": {"b2b": [{"inum": "1"}]}}
        file2 = {"docdata": {"b2b": [{"inum": "2"}], "cdnr": [{"nt": "9"}]}}
        merge_dicts(combined, file1)
        merge_dicts(combined, file2)

        self.assertEqual(combined["docdata"]["b2b"], [{"inum": "1"}, {"inum": "2"}])
        self.assertEqual(combined["docdata"]["cdnr"], [{"nt": "9"}])
        self.assertEqual(combined["itcsumm"]["itcavl"], 100)
