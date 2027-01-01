import frappe
from erpnext.accounts.utils import get_fiscal_year
from erpnext.controllers.sales_and_purchase_return import make_return_doc
from frappe.tests import IntegrationTestCase, change_settings
from frappe.utils import flt

from india_compliance.gst_india.doctype.bill_of_entry.bill_of_entry import make_bill_of_entry
from india_compliance.gst_india.doctype.gstr_3b_report.test_gstr_3b_report import (
    create_advance_payment_entry,
)
from india_compliance.gst_india.doctype.isd_distribution_invoice.test_isd_distribution_invoice import (
    create_recipient_invoice,
    make_isd_pi,
    make_source_item,
    setup_isd_fixtures,
)
from india_compliance.gst_india.report.hsn_wise_summary_of_inward_supplies.hsn_wise_summary_of_inward_supplies import (
    get_data as get_inward_hsn_data,
)
from india_compliance.gst_india.utils.gstr_9.books import GSTR9Books
from india_compliance.gst_india.utils.gstr_9.summary import get_summary
from india_compliance.gst_india.utils.tests import (
    append_item,
    create_itc_reclaim_journal_entry,
    create_itc_reversal_journal_entry,
    create_purchase_invoice,
    create_sales_invoice,
)
from india_compliance.gst_returns.fields.gstr1 import DocField, ItemField
from india_compliance.gst_returns.fields.gstr9 import (
    AMOUNT_FIELDS,
    HEADINGS,
    HSN_INWARD_ROW,
    HSN_ROWS,
    ITC_CLAIM_PERIOD,
    POSTING_DATE,
)
from india_compliance.tests.erpnext_test_utils import create_fiscal_year

COMPANY = "_Test Indian Registered Company"
COMPANY_GSTIN = "24AAQCA8719H1ZC"
YEAR = "2024-25"
COMPANY_ADDRESS = "_Test Indian Registered Company-Billing"


def make_fiscal_years():
    # last year's bills, the year's documents and next year's notes need fiscal years, which the site may
    # already have; a rolled-back test class leaves its years in ERPNext's cache, so read them afresh
    frappe.cache.delete_value("fiscal_years")
    for year in (2023, 2024, 2025):
        if not get_fiscal_year(f"{year}-04-01", company=COMPANY, boolean=True):
            create_fiscal_year(COMPANY, f"{year}-04-01", f"{year + 1}-03-31")


class TestGSTR9Books(IntegrationTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        make_fiscal_years()
        setup_isd_fixtures(cls)

    def setUp(self):
        for doctype in (
            "Sales Invoice",
            "Payment Entry",
            "Purchase Invoice",
            "Bill of Entry",
            "Journal Entry",
            "ISD Recipient Invoice",
        ):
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

        books = GSTR9Books(COMPANY, COMPANY_GSTIN, YEAR, ITC_CLAIM_PERIOD).get_books()
        rows = {row["key"]: row for row in get_summary(books, ITC_CLAIM_PERIOD)}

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

        # rows books cannot fill carry no amount, not a zero: amendments, rules 37 to 39, TRAN credits,
        # GSTR-2B, and totals of such rows only
        for key in ("4G1", "4K", "5J", "6K", "6N", "7A", "8A", "12"):
            self.assertFalse(rows[key]["is_books_row"], key)
            self.assertIsNone(rows[key][ItemField.IGST], key)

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
        self.assertEqual(documents[b2b_invoice.name]["itc_claim_period"], "062024")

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

        books = GSTR9Books(COMPANY, COMPANY_GSTIN, YEAR, ITC_CLAIM_PERIOD).get_books()

        self.assertEqual([row[DocField.QUANTITY] for row in books["17"]], [2.01])

    @change_settings("GST Settings", {"enable_overseas_transactions": 1})
    def test_gstr9_purchases_workflow(self):
        """A year's purchases land in the wrong GSTR-9 row, or ITC counts in the wrong year."""
        # claimed in its own month: 6B inputs; a bill of last year claimed this April: 6A1;
        # a bill of this March claimed next April: 8C and 13; claimed next November: past the window, no row
        domestic_purchase = self.make_purchase_invoice("2024-06-15", "062024", rate=1000, is_in_state=1)
        self.make_purchase_invoice("2024-03-20", "042024", rate=200, is_in_state=1)
        self.make_purchase_invoice("2025-03-20", "042025", rate=300, is_in_state=1)
        self.make_purchase_invoice("2025-03-25", "112025", rate=50, is_in_state=1)

        # 0.135 + 0.315 tax per item: adding up rounded items gives 0.46, the bill 0.45
        with change_settings("System Settings", {"currency_precision": 3}):
            rounding_purchase = self.make_purchase_invoice(
                "2024-06-20", "062024", rate=1.5, do_not_save=1, is_in_state=1
            )
            append_item(rounding_purchase, frappe._dict(rate=3.5))
            rounding_purchase.save().submit()

        # reverse charge: tax paid in 4G, ITC in 6C from unregistered and 6D from registered suppliers
        for supplier, rate in (("_Test Unregistered Supplier", 400), ("_Test Registered Supplier", 500)):
            self.make_purchase_invoice(
                "2024-07-10", "072024", supplier=supplier, is_reverse_charge=1, is_in_state_rcm=1, rate=rate
            )

        # an input service 6B-IS; bought from a composition supplier 16A
        self.make_purchase_invoice(
            "2024-08-20", "082024", item_code="_Test Service Item", rate=200, is_in_state=1
        )
        self.make_purchase_invoice(
            "2024-09-05", "092024", supplier="_Test Registered Composition Supplier", rate=250
        )

        # imports of goods, IGST paid 8G: a bill of entry claimed in its month and a SEZ purchase, 6E;
        # a bill of entry of March claimed next April, 8H1 and 13
        self.make_bill_of_entry("2024-08-10", "082024")
        sez_purchase = self.make_purchase_invoice(
            "2024-09-15", "092024", supplier_address="_Test Registered Supplier-Billing-2", is_out_state=1
        )
        self.assertEqual(sez_purchase.itc_classification, "Import Of Goods")
        self.make_bill_of_entry("2025-03-15", "042025")

        # an item ineligible under s.17(5): in 6B and reversed in 7E, but only on a bill of this year
        for posting_date, claim_period in (("2024-10-05", "102024"), ("2024-03-25", "042024")):
            ineligible_purchase = self.make_purchase_invoice(
                posting_date, claim_period, rate=100, do_not_save=1, is_in_state=1
            )
            ineligible_purchase.items[0].is_ineligible_for_itc = 1
            ineligible_purchase.save().submit()

        # ITC from an ISD: 6G
        isd_invoice = create_recipient_invoice(
            company_address=COMPANY_ADDRESS,
            party_address=self.isd_address.name,
            external_isd_invoice_number=frappe.generate_hash(length=8),
            source_items=make_source_item(make_isd_pi(self.isd_address.name)),
            posting_date="2024-11-05",
            itc_claim_period="112024",
        )

        # journal entries: reversed under rules 42 and 43, 7C + 7D; others, 7H; reclaimed, 6H
        create_itc_reversal_journal_entry(
            tax_amount=10, company_gstin=COMPANY_GSTIN, posting_date="2024-09-30"
        )
        create_itc_reversal_journal_entry(
            tax_amount=7,
            ineligibility_reason="Others",
            company_gstin=COMPANY_GSTIN,
            posting_date="2024-11-30",
        )
        create_itc_reclaim_journal_entry(tax_amount=4, company_gstin=COMPANY_GSTIN, posting_date="2024-12-31")

        books = GSTR9Books(COMPANY, COMPANY_GSTIN, YEAR, ITC_CLAIM_PERIOD).get_books()
        rows = {row["key"]: row for row in get_summary(books, ITC_CLAIM_PERIOD)}
        isd_item = isd_invoice.source_items[0]

        self.assertRow(rows, "4G", taxable_value=900, cgst_amount=81, sgst_amount=81)
        self.assertRow(rows, "6A1", cgst_amount=27, sgst_amount=27)
        self.assertRow(rows, "6B-IN", cgst_amount=99.45, sgst_amount=99.45)
        self.assertRow(rows, "6B-IS", cgst_amount=18, sgst_amount=18)
        self.assertRow(rows, "6C-IN", cgst_amount=36, sgst_amount=36)
        self.assertRow(rows, "6D-IN", cgst_amount=45, sgst_amount=45)
        self.assertRow(rows, "6E-IN", igst_amount=54)
        self.assertRow(
            rows, "6G", cgst_amount=isd_item.distributed_cgst, sgst_amount=isd_item.distributed_sgst
        )
        self.assertRow(rows, "6H", cgst_amount=4, sgst_amount=4)
        self.assertRow(rows, "7C+7D", cgst_amount=10, sgst_amount=10)
        self.assertRow(rows, "7E", cgst_amount=9, sgst_amount=9)
        self.assertRow(rows, "7H", cgst_amount=7, sgst_amount=7)
        self.assertRow(rows, "8C", cgst_amount=27, sgst_amount=27)
        self.assertRow(rows, "8G", igst_amount=90)
        self.assertRow(rows, "8H1", igst_amount=36)
        self.assertRow(rows, "13", igst_amount=36, cgst_amount=27, sgst_amount=27)
        self.assertRow(rows, "16A", taxable_value=250)

        # totals and checks: 6J is 0 by construction until GSTR-3B's own 6A is read from the portal
        self.assertRow(rows, "6J")
        self.assertRow(rows, "8I")
        for field in AMOUNT_FIELDS:
            if rows["7J"][field] is not None:
                self.assertEqual(rows["7J"][field], flt(rows["6O"][field] - rows["7I"][field], 2), field)

        # traceability: a document rounds once, as the bill does
        documents = {document["voucher_no"]: document for document in books["6B-IN"]}
        self.assertEqual(documents[domestic_purchase.name]["party_name"], domestic_purchase.supplier_name)
        self.assertEqual(documents[domestic_purchase.name]["itc_claim_period"], "062024")
        for tax in rounding_purchase.taxes:
            self.assertEqual(
                documents[rounding_purchase.name][f"{tax.gst_tax_type}_amount"], flt(tax.tax_amount, 2)
            )

        # HSN of inward supplies: as the HSN-wise summary of inward supplies gives it for the year
        self.assertEqual(
            sorted((row[DocField.HSN_CODE], row[DocField.TAXABLE_VALUE]) for row in books[HSN_INWARD_ROW]),
            sorted(
                (row["hsn_code"], row["total_taxable_value"])
                for row in get_inward_hsn_data(
                    frappe._dict(
                        company=COMPANY,
                        company_gstin=COMPANY_GSTIN,
                        from_date="2024-04-01",
                        to_date="2025-03-31",
                        filter_by=ITC_CLAIM_PERIOD,
                    )
                )
            ),
        )

        # by posting date: a bill counts in the year it is posted, and ITC claimed in another year is unknown
        books = GSTR9Books(COMPANY, COMPANY_GSTIN, YEAR, POSTING_DATE).get_books()
        rows = {row["key"]: row for row in get_summary(books, POSTING_DATE)}
        self.assertRow(rows, "6B-IN", cgst_amount=130.95, sgst_amount=130.95)
        self.assertRow(rows, "6E-IN", igst_amount=90)
        self.assertRow(rows, "6J")
        for key in ("6A1", "8C", "8H1", "13", "8I"):
            self.assertIsNone(rows[key][ItemField.CGST], key)

    def make_purchase_invoice(self, posting_date, itc_claim_period, **data):
        return create_purchase_invoice(
            posting_date=posting_date, set_posting_time=1, itc_claim_period=itc_claim_period, **data
        )

    def make_bill_of_entry(self, posting_date, itc_claim_period):
        purchase = create_purchase_invoice(
            supplier="_Test Foreign Supplier", update_stock=1, posting_date=posting_date, set_posting_time=1
        )
        bill_of_entry = make_bill_of_entry(purchase.name)
        bill_of_entry.update(
            {
                "posting_date": posting_date,
                "bill_of_entry_no": frappe.generate_hash(length=8),
                "bill_of_entry_date": posting_date,
                "itc_claim_period": itc_claim_period,
            }
        )
        bill_of_entry.items[0].customs_duty = 100
        bill_of_entry.items[0].gst_hsn_code = "730419"
        bill_of_entry.append(
            "taxes",
            {"charge_type": "Actual", "account_head": "Miscellaneous Expenses - _TIRC", "tax_amount": 500},
        )
        bill_of_entry.save().submit()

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
