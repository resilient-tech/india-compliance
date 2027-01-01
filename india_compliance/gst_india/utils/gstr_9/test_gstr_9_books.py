import frappe
from erpnext.accounts.utils import get_fiscal_year
from erpnext.controllers.sales_and_purchase_return import make_return_doc
from frappe.tests import IntegrationTestCase, change_settings
from frappe.utils import flt

from india_compliance.gst_india.doctype.gstr_3b_report.test_gstr_3b_report import (
    create_advance_payment_entry,
)
from india_compliance.gst_india.utils.gstr_9.books import GSTR9Books
from india_compliance.gst_india.utils.gstr_9.summary import get_summary
from india_compliance.gst_india.utils.tests import create_sales_invoice
from india_compliance.gst_returns.fields.gstr1 import DocField, ItemField
from india_compliance.gst_returns.fields.gstr9 import AMOUNT_FIELDS, HEADINGS, HSN_ROWS
from india_compliance.tests.erpnext_test_utils import create_fiscal_year

COMPANY = "_Test Indian Registered Company"
COMPANY_GSTIN = "24AAQCA8719H1ZC"
YEAR = "2024-25"


class TestGSTR9Books(IntegrationTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # the year's documents and next year's notes need fiscal years, which the site may already have
        for year in (2024, 2025):
            if not get_fiscal_year(f"{year}-04-01", company=COMPANY, boolean=True):
                create_fiscal_year(COMPANY, f"{year}-04-01", f"{year + 1}-03-31")

    def setUp(self):
        for doctype in ("Sales Invoice", "Payment Entry"):
            frappe.db.delete(doctype, filters={"company": COMPANY})

    @change_settings("GST Settings", {"enable_overseas_transactions": 1})
    def test_gstr9_books_workflow(self):
        """A year's documents land in the wrong GSTR-9 row, or a row stops adding up to its documents."""
        # sales: B2B 4B, B2C 4A, credit note 4I, debit note 4J
        b2b_invoice = self.make_sales_invoice(
            "2024-06-10", customer_address="_Test Registered Customer-Billing-3", is_out_state=1, qty=2
        )
        self.make_sales_invoice("2024-06-12", customer="_Test Unregistered Customer", is_in_state=1)
        self.make_credit_note(b2b_invoice, "2024-06-20")
        self.make_sales_invoice(
            "2024-06-25",
            customer_address="_Test Registered Customer-Billing-3",
            is_out_state=1,
            is_debit_note=1,
            return_against=b2b_invoice.name,
            rate=30,
        )

        # B2C (Large) and its credit note: both 4A, as 4I and 4J are for notes on (B) to (E)
        b2cl_invoice = self.make_sales_invoice(
            "2024-06-26",
            customer="_Test Unregistered Customer",
            place_of_supply="27-Maharashtra",
            is_out_state=1,
            qty=10,
            rate=30000,
        )
        self.make_credit_note(b2cl_invoice, "2024-06-28")

        # exports with tax 4C, without tax 5A; SEZ with tax 4D, without tax 5B and its credit note 5H;
        # deemed export 4E
        self.make_sales_invoice(
            "2024-07-02",
            customer="_Test Foreign Customer",
            customer_address="_Test Foreign Customer-Billing",
            is_out_state=1,
            is_export_with_gst=1,
            rate=400,
        )
        self.make_sales_invoice(
            "2024-07-03",
            customer="_Test Foreign Customer",
            customer_address="_Test Foreign Customer-Billing",
            rate=350,
        )
        self.make_sales_invoice(
            "2024-07-15",
            customer_address="_Test Registered Customer-Billing-1",
            is_export_with_gst=1,
            is_out_state=1,
            rate=555,
        )
        sez_invoice = self.make_sales_invoice(
            "2024-07-15", customer_address="_Test Registered Customer-Billing-1", rate=300
        )
        self.make_credit_note(sez_invoice, "2024-07-20")
        self.make_sales_invoice(
            "2024-07-16", customer_address="_Test Registered Customer-Billing-2", is_in_state=1, rate=250
        )

        # reverse charge 5C, through an e-commerce operator liable u/s 9(5) 5C1, nil-rated 5E,
        # exempted 5D, non-GST 5F
        for invoice in (
            dict(is_reverse_charge=1, item_code="_Test Trading Goods 1", is_in_state_rcm=1, rate=121),
            dict(ecommerce_gstin="29AABCF8078M1C8", is_reverse_charge=1, is_in_state_rcm=1, rate=180),
            dict(gst_treatment="Exempted", rate=150),
            dict(item_code="_Test Non GST Item", rate=222),
        ):
            self.make_sales_invoice("2024-08-05", **invoice)

        # a credit note on a nil-rated sale: 5H, as netting it into 5E is an option only up to FY 2024-25
        nil_rated_invoice = self.make_sales_invoice("2024-08-05", item_code="_Test Nil Rated Item")
        self.make_credit_note(nil_rated_invoice, "2024-08-20")

        # advance received, no invoice yet: 4F
        create_advance_payment_entry(posting_date="2024-09-02", set_posting_time=1)

        # notes of next April to October on this year's invoice: debit 10, credit 11; November is past the window
        noted_invoice = self.make_sales_invoice(
            "2024-09-10", customer_address="_Test Registered Customer-Billing-3", is_out_state=1, qty=4
        )
        self.make_credit_note(noted_invoice, "2025-05-15")
        self.make_credit_note(noted_invoice, "2025-11-15")
        self.make_sales_invoice(
            "2025-06-10",
            customer_address="_Test Registered Customer-Billing-3",
            is_out_state=1,
            is_debit_note=1,
            return_against=noted_invoice.name,
            rate=50,
        )

        books = GSTR9Books(COMPANY, COMPANY_GSTIN, YEAR).get_books()
        rows = {row["key"]: row for row in get_summary(books)}

        # rows
        self.assertRow(rows, "4A", taxable_value=270100, igst_amount=48600, cgst_amount=9, sgst_amount=9)
        self.assertRow(rows, "4B", taxable_value=600, igst_amount=108)
        self.assertRow(rows, "4C", taxable_value=400, igst_amount=72)
        self.assertRow(rows, "4D", taxable_value=555, igst_amount=99.9)
        self.assertRow(rows, "4E", taxable_value=250, cgst_amount=22.5, sgst_amount=22.5)
        self.assertRow(rows, "4F", taxable_value=500, cgst_amount=45, sgst_amount=45)
        self.assertRow(rows, "4I", taxable_value=-100, igst_amount=-18)
        self.assertRow(rows, "4J", taxable_value=30, igst_amount=5.4)
        self.assertRow(rows, "5A", taxable_value=350)
        self.assertRow(rows, "5B", taxable_value=300)
        self.assertRow(rows, "5C", taxable_value=121)
        self.assertRow(rows, "5C1", taxable_value=180)
        self.assertRow(rows, "5D", taxable_value=150)
        self.assertRow(rows, "5E", taxable_value=100)
        self.assertRow(rows, "5F", taxable_value=222)
        self.assertRow(rows, "5H", taxable_value=-400)
        self.assertRow(rows, "10", taxable_value=50, igst_amount=9)
        self.assertRow(rows, "11", taxable_value=-100, igst_amount=-18)

        # sub-totals; a section heading shows its section's total
        self.assertRow(
            rows, "4N", taxable_value=272335, igst_amount=48867.3, cgst_amount=76.5, sgst_amount=76.5
        )
        self.assertRow(rows, "5M", taxable_value=1023)
        # 5N has the taxes of Table 4; the tax a reverse charge sale (5C) keeps in books is not in it
        self.assertRow(
            rows, "5N", taxable_value=273358, igst_amount=48867.3, cgst_amount=76.5, sgst_amount=76.5
        )
        self.assertEqual(rows["4"][ItemField.TAXABLE_VALUE], rows["4N"][ItemField.TAXABLE_VALUE])

        # HSN as GSTR-1 builds it: every sale of the year but advances and 5C1, which is the operator's
        # to report; reverse charge sales keep their tax (5C: 10.89 each); one row per code, unit and rate
        self.assertRow(
            rows, "17", taxable_value=272678, igst_amount=48867.3, cgst_amount=42.39, sgst_amount=42.39
        )
        hsn_groups = [
            (row[DocField.HSN_CODE], row[DocField.UOM], row[DocField.TAX_RATE]) for row in books["17"]
        ]
        self.assertEqual(len(hsn_groups), len(set(hsn_groups)))
        self.assertEqual(rows["17"]["no_of_records"], len(hsn_groups))

        # rows books cannot fill carry no amount, not a zero: amendments, ITC still to come, and their sections
        for key in ("4G1", "4K", "5J", "6B", "7I", "8A", "12"):
            self.assertFalse(rows[key]["is_books_row"], key)
            self.assertIsNone(rows[key][ItemField.IGST], key)

        self.assertIsNone(rows["6"][ItemField.IGST])

        # traceability: each row is the sum of its documents
        for key, documents in books.items():
            if key in HSN_ROWS:
                continue

            for field in AMOUNT_FIELDS:
                if rows[key][field] is None:
                    continue

                self.assertEqual(
                    flt(sum(document[field] for document in documents), 2), rows[key][field], (key, field)
                )

            self.assertEqual(rows[key]["no_of_records"], len(documents), key)

        documents = {document["voucher_no"]: document for document in books["4B"]}
        self.assertEqual(documents[b2b_invoice.name]["party_gstin"], b2b_invoice.billing_address_gstin)
        self.assertEqual(str(documents[b2b_invoice.name]["posting_date"]), "2024-06-10")

        for key in HEADINGS:
            self.assertNotIn(key, books)

    @change_settings("System Settings", {"float_precision": 3})
    def test_hsn_rounded_once_for_the_year(self):
        """Table 17 adds up rounded months, so the year's quantity drifts from its documents."""
        # a unit sold in parts, as kilograms are
        frappe.db.set_value("UOM", "Nos", "must_be_whole_number", 0)
        self.addCleanup(frappe.db.set_value, "UOM", "Nos", "must_be_whole_number", 1)

        for posting_date in ("2024-06-10", "2024-07-10"):
            self.make_sales_invoice(posting_date, qty=1.005)

        books = GSTR9Books(COMPANY, COMPANY_GSTIN, YEAR).get_books()

        self.assertEqual([row[DocField.QUANTITY] for row in books["17"]], [2.01])

    def make_sales_invoice(self, posting_date, **data):
        return create_sales_invoice(
            **{
                "customer": "_Test Registered Customer",
                "posting_date": posting_date,
                "set_posting_time": 1,
                **data,
            }
        )

    def make_credit_note(self, invoice, posting_date):
        credit_note = make_return_doc("Sales Invoice", invoice.name)
        credit_note.items[0].qty = -1
        credit_note.posting_date = posting_date
        credit_note.set_posting_time = 1
        credit_note.save().submit()

    def assertRow(self, rows, key, **amounts):
        # the form's columns: Tables 6 to 8 and 12 to 14 have tax only, Table 5 but 5N, and 16A,
        # a taxable value only
        expected = {field: amounts.get(field, 0) for field in AMOUNT_FIELDS}
        if key.startswith(("6", "7", "8", "12", "13", "14")):
            expected[ItemField.TAXABLE_VALUE] = None

        if key.startswith(("5", "16A")) and key != "5N":
            expected.update({field: None for field in AMOUNT_FIELDS if field != ItemField.TAXABLE_VALUE})

        self.assertEqual({field: rows[key][field] for field in AMOUNT_FIELDS}, expected, key)
