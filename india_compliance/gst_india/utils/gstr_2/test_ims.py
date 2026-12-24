from datetime import date
from unittest.mock import patch

import frappe
from frappe import parse_json, read_file
from frappe.tests import IntegrationTestCase

from india_compliance.gst_india.doctype.gst_invoice_management_system.gst_invoice_management_system import (
    download_and_upload_ims_invoices,
    get_data_for_upload,
)
from india_compliance.gst_india.doctype.gst_inward_supply.gst_inward_supply import create_inward_supply
from india_compliance.gst_india.utils import get_data_file_path
from india_compliance.gst_india.utils.gstr_2 import save_ims_invoices
from india_compliance.gst_india.utils.gstr_2.ims import IMSB2B, IMSB2BA, IMSB2BCN
from india_compliance.gst_india.utils.tests import create_purchase_invoice


class TestIMS(IntegrationTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        cls.gstin = "24AAQCA8719H1ZC"
        cls.doctype = "GST Inward Supply"
        cls.test_data = parse_json(read_file(get_data_file_path("test_ims.json")))

        save_ims_invoices(cls.gstin, "ALL", cls.test_data)

    def get_doc(self, category, doc_type):
        docname = frappe.get_value(
            self.doctype,
            {
                "company_gstin": self.gstin,
                "classification": category,
                "doc_type": doc_type,
            },
        )
        self.assertIsNotNone(docname)
        return frappe.get_doc(self.doctype, docname)

    def test_ims_b2b(self):
        doc = self.get_doc("B2B", "Invoice")
        self.assertDocumentEqual(
            {
                "bill_date": date(2023, 1, 23),
                "bill_no": "b1",
                "doc_type": "Invoice",
                "supplier_gstin": "24MAYAS0100J1JD",
                "supply_type": "Regular",
                "classification": "B2B",
                "place_of_supply": "24-Gujarat",
                "document_value": 1000,
                "is_downloaded_from_ims": 1,
                "ims_action": "Rejected",
                "previous_ims_action": "Rejected",
                "is_pending_action_allowed": 1,
                "is_supplier_return_filed": 0,
                "supplier_return_form": "R1",
                "sup_return_period": "012023",
                "taxable_value": 100,
                "igst": 20,
                "cgst": 20,
                "sgst": 20,
                "cess": 0,
                "action": "Ignore",
                "previous_action": "No Action",
            },
            doc,
        )

    def test_ims_b2ba(self):
        doc = self.get_doc("B2BA", "Invoice")
        self.assertDocumentEqual(
            {
                "bill_date": date(2023, 1, 23),
                "bill_no": "b1a",
                "doc_type": "Invoice",
                "supplier_gstin": "24MAYAS0100J1JD",
                "supply_type": "Regular",
                "classification": "B2BA",
                "place_of_supply": "07-Delhi",
                "original_bill_no": "ab2",
                "original_bill_date": date(2023, 2, 24),
                "is_amended": True,
                "document_value": 1000,
                "is_downloaded_from_ims": 1,
                "ims_action": "Accepted",
                "previous_ims_action": "Accepted",
                "is_pending_action_allowed": 1,
                "is_supplier_return_filed": 0,
                "supplier_return_form": "R1",
                "sup_return_period": "012023",
                "taxable_value": 100,
                "igst": 20,
                "cgst": 20,
                "sgst": 20,
                "cess": 0,
            },
            doc,
        )

    def test_ims_dn(self):
        doc = self.get_doc("CDNR", "Debit Note")
        self.assertDocumentEqual(
            {
                "bill_date": date(2023, 2, 24),
                "bill_no": "dn2",
                "doc_type": "Debit Note",
                "supplier_gstin": "24MAYAS0100J1JD",
                "supply_type": "Regular",
                "classification": "CDNR",
                "place_of_supply": "07-Delhi",
                "document_value": 1000.1,
                "is_downloaded_from_ims": 1,
                "ims_action": "Accepted",
                "previous_ims_action": "Accepted",
                "is_pending_action_allowed": 1,
                "is_supplier_return_filed": 1,
                "supplier_return_form": "R1",
                "sup_return_period": "012023",
                "taxable_value": 1000.1,
                "igst": 20,
                "cgst": 20,
                "sgst": 20,
                "cess": 0,
            },
            doc,
        )

    def test_ims_dna(self):
        doc = self.get_doc("CDNRA", "Debit Note")
        self.assertDocumentEqual(
            {
                "bill_no": "dna2",
                "bill_date": date(2023, 2, 24),
                "original_bill_no": "dn2",
                "original_bill_date": date(2023, 2, 24),
                "doc_type": "Debit Note",
                "supplier_gstin": "24MAYAS0100J1JD",
                "supply_type": "Regular",
                "classification": "CDNRA",
                "place_of_supply": "07-Delhi",
                "is_amended": True,
                "document_value": 1000.1,
                "is_downloaded_from_ims": 1,
                "ims_action": "Accepted",
                "previous_ims_action": "Accepted",
                "is_pending_action_allowed": 1,
                "is_supplier_return_filed": 1,
                "supplier_return_form": "R1",
                "sup_return_period": "012023",
                "taxable_value": 1000.1,
                "igst": 20,
                "cgst": 20,
                "sgst": 20,
                "cess": 0,
            },
            doc,
        )

    def test_ims_cn(self):
        doc = self.get_doc("CDNR", "Credit Note")
        self.assertDocumentEqual(
            {
                "bill_date": date(2023, 2, 24),
                "bill_no": "cn2",
                "doc_type": "Credit Note",
                "supplier_gstin": "24MAYAS0100J1JD",
                "supply_type": "Regular",
                "classification": "CDNR",
                "place_of_supply": "07-Delhi",
                "document_value": 1000.1,
                "is_downloaded_from_ims": 1,
                "ims_action": "Accepted",
                "previous_ims_action": "Accepted",
                "is_pending_action_allowed": 1,
                "is_supplier_return_filed": 0,
                "supplier_return_form": "R1",
                "sup_return_period": "012023",
                "taxable_value": 1000.1,
                "igst": 20,
                "cgst": 20,
                "sgst": 20,
                "cess": 0,
                "itc_reduction_required": 1,
                "is_itc_reduction_blocked": 0,
                "declared_igst": 0,
                "declared_cgst": 10,
                "declared_sgst": 10,
                "declared_cess": 0,
                "remarks": "partial reversal",
                "is_remarks_blocked": 0,
            },
            doc,
        )

    def test_ims_cna(self):
        doc = self.get_doc("CDNRA", "Credit Note")
        self.assertDocumentEqual(
            {
                "bill_no": "cna2",
                "bill_date": date(2023, 2, 24),
                "original_bill_no": "cn2",
                "original_bill_date": date(2023, 2, 24),
                "doc_type": "Credit Note",
                "supplier_gstin": "24MAYAS0100J1JD",
                "supply_type": "Regular",
                "classification": "CDNRA",
                "place_of_supply": "07-Delhi",
                "is_amended": True,
                "document_value": 1000.1,
                "is_downloaded_from_ims": 1,
                "ims_action": "Accepted",
                "previous_ims_action": "Accepted",
                "is_pending_action_allowed": 1,
                "is_supplier_return_filed": 0,
                "supplier_return_form": "R1",
                "sup_return_period": "012023",
                "taxable_value": 1000.1,
                "igst": 20,
                "cgst": 20,
                "sgst": 20,
                "cess": 0,
            },
            doc,
        )

    def test_same_bill_number_of_another_financial_year_is_settled_on_its_own(self):
        self.addCleanup(
            frappe.db.delete, self.doctype, {"company_gstin": self.gstin, "bill_no": "IMS-SAME-1"}
        )
        invoice = self.test_data["b2b"][0]
        invoices = {
            bill_date: {**invoice, "inum": "IMS-SAME-1", "idt": bill_date}
            for bill_date in ("10-03-2019", "10-03-2020")
        }

        def download(*bill_dates):
            IMSB2B("_Test Indian Registered Company", self.gstin).create_transactions(
                [invoice, *(invoices[bill_date] for bill_date in bill_dates)], None
            )
            return frappe.get_all(
                self.doctype,
                filters={"company_gstin": self.gstin, "bill_no": "IMS-SAME-1"},
                pluck="bill_date",
                order_by="bill_date",
            )

        self.assertEqual(download("10-03-2019", "10-03-2020"), [date(2019, 3, 10), date(2020, 3, 10)])
        self.assertEqual(download("10-03-2020"), [date(2020, 3, 10)])


class TestIMSActionTakenOnPortal(IntegrationTestCase):
    def setUp(self):
        self.gstin = "24AAQCA8719H1ZC"
        self.doctype = "GST Inward Supply"
        self.test_data = parse_json(read_file(get_data_file_path("test_ims.json")))
        self.addCleanup(frappe.db.delete, self.doctype, {"company_gstin": self.gstin})

    def download(self, action, handler=IMSB2B, **portal_data):
        invoice = self.test_data[handler.__name__.removeprefix("IMS").lower()][0]
        handler("_Test Indian Registered Company", self.gstin).create_transactions(
            [{**invoice, "action": action, **portal_data}], None
        )
        return self.get_row()

    def get_row(self):
        return frappe.get_last_doc(self.doctype, {"company_gstin": self.gstin})

    def set_row(self, **values):
        frappe.db.set_value(self.doctype, self.get_row().name, values)

    def assertActions(self, row, ims_action, previous_ims_action):
        self.assertEqual((row.ims_action, row.previous_ims_action), (ims_action, previous_ims_action))

    def test_sync_and_reupload_keeps_the_action_taken_on_portal(self):
        portal = {**self.test_data["b2b"][0], "action": "P"}

        def get_data(section):
            if section != "B2B":
                return frappe._dict(error_type="no_docs_found")
            return frappe._dict(b2b=[portal])

        def sync():
            with patch("india_compliance.gst_india.utils.gstr_2.IMSAPI") as api:
                api.return_value.get_data.side_effect = get_data
                download_and_upload_ims_invoices(self.gstin)
            return self.get_row()

        # uploaded as Pending
        self.assertActions(sync(), "Pending", "Pending")

        # accepted on the portal
        portal["action"] = "A"
        self.assertActions(sync(), "Accepted", "Accepted")
        self.assertEqual(get_data_for_upload(self.gstin, "save"), {})

        # changed on both sides
        self.set_row(ims_action="Rejected")
        portal["action"] = "P"
        self.assertActions(sync(), "Rejected", "Pending")
        upload = get_data_for_upload(self.gstin, "save")["b2b"][0]
        self.assertEqual((upload["action"], upload["prev_status"]), ("R", "P"))

        # reset on the portal
        self.set_row(ims_action="Pending")
        portal["action"] = "N"
        self.assertActions(sync(), "No Action", "No Action")
        self.assertEqual(get_data_for_upload(self.gstin, "reset"), {})

    def test_action_is_kept_when_last_synced_action_is_unknown(self):
        self.download("P", srcfilstatus="Filed")

        # missing from one download
        IMSB2B("_Test Indian Registered Company", self.gstin).create_transactions(None, None)
        self.assertActions(self.get_row(), "Pending", "")

        self.assertActions(self.download("A", srcfilstatus="Filed"), "Pending", "Accepted")

    def test_reconciliation_action_follows_rejection_on_portal(self):
        def assertReco(row, action, previous_action):
            self.assertEqual((row.action, row.previous_action), (action, previous_action))

        self.download("A")
        self.set_row(action="Pending")

        # a second download keeps the action to go back to
        assertReco(self.download("R"), "Ignore", "Pending")
        assertReco(self.download("R"), "Ignore", "Pending")
        assertReco(self.download("A"), "Pending", "Pending")

        # rejection withdrawn here, not uploaded yet
        self.download("R")
        self.set_row(ims_action="No Action", action="Pending")
        row = self.download("R")
        self.assertActions(row, "No Action", "Rejected")
        self.assertEqual(row.action, "Pending")

        # rejected here, not uploaded yet, and the user chose another action since
        self.set_row(ims_action="Rejected", previous_ims_action="Accepted", action="Accept")
        row = self.download("A")
        self.assertActions(row, "Rejected", "Accepted")
        self.assertEqual(row.action, "Accept")

        # matched
        pinv = create_purchase_invoice(bill_no="IMS-PORTAL-RECO", posting_date="2024-12-11")
        self.set_row(ims_action="Accepted", link_doctype="Purchase Invoice", link_name=pinv.name)
        for action, ims_action in (("R", "Rejected"), ("A", "Accepted")):
            row = self.download(action)
            self.assertActions(row, ims_action, ims_action)
            self.assertEqual(row.action, "Accept")

    def test_rejected_amendment_stays_ignored(self):
        amendment = self.test_data["b2ba"][0]
        self.download("A", inum=amendment["oinum"], idt=amendment["oidt"])
        self.set_row(action="Pending")

        self.download("R", IMSB2BA)
        self.assertEqual(self.download("R", IMSB2BA).action, "Ignore")
        self.assertEqual(self.download("R", IMSB2BA).action, "Ignore")

    def test_declaration_is_kept_unless_the_action_changed_on_portal(self):
        self.download("A", IMSB2BCN)

        # declared again after an upload began, which has since cleared the flag
        self.set_row(declared_cgst=8, declared_sgst=8, is_declaration_pending_upload=0)
        row = self.download("A", IMSB2BCN, declCgst=5, declSgst=5)
        self.assertEqual((row.declared_cgst, row.is_declaration_pending_upload), (8, 1))

        # waiting to be uploaded -> keep ours, whatever the portal's action
        row = self.download("R", IMSB2BCN, declCgst=5, declSgst=5)
        self.assertActions(row, "Accepted", "Rejected")
        self.assertEqual((row.declared_cgst, row.is_declaration_pending_upload), (8, 1))

        # nothing waiting -> the declaration comes with the portal's action
        self.set_row(previous_ims_action="Accepted", is_declaration_pending_upload=0)
        row = self.download("P", IMSB2BCN, declCgst=5, declSgst=5, remarks="from portal")
        self.assertActions(row, "Pending", "Pending")
        self.assertEqual((row.declared_cgst, row.remarks), (5, "from portal"))
        self.assertEqual(row.is_declaration_pending_upload, 0)

    def test_2a_2b_download_keeps_both_actions(self):
        row = self.download("P")
        self.set_row(ims_action="Rejected", action="Accept")

        create_inward_supply(
            frappe._dict(
                bill_no=row.bill_no,
                bill_date=row.bill_date,
                classification=row.classification,
                supplier_gstin=row.supplier_gstin,
                is_downloaded_from_2b=1,
            )
        )
        row = self.get_row()
        self.assertActions(row, "Rejected", "Pending")
        self.assertEqual(row.action, "Accept")
