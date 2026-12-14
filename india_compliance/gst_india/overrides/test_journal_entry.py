import re

import frappe
from erpnext.accounts.doctype.journal_entry.mapper import make_reverse_journal_entry
from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
from frappe.tests import IntegrationTestCase, change_settings

from india_compliance.gst_india.overrides.journal_entry import is_link_used_as_reference_only
from india_compliance.gst_india.utils import get_gst_accounts_by_type, get_gstin_list
from india_compliance.gst_india.utils.itc_claim import format_period
from india_compliance.gst_india.utils.tests import (
    create_itc_reclaim_journal_entry,
    create_itc_reversal_journal_entry,
    create_purchase_invoice,
    gstr_3b_filed_on_portal,
)


class TestJournalEntry(IntegrationTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # New company with a single GSTIN (no linked addresses).
        # The make_company_fixtures hook auto-creates GST accounts
        # and registers them in GST Settings.
        cls.company_name = "_Test JE Company"
        cls.company = frappe.new_doc("Company")
        cls.company_gstin = "27AAQCA8719H1Z6"
        cls.company.update(
            {
                "company_name": cls.company_name,
                "abbr": "_TJEC",
                "country": "India",
                "default_currency": "INR",
                "domain": "Manufacturing",
                "chart_of_accounts": "Standard",
                "enable_perpetual_inventory": 0,
                "gstin": cls.company_gstin,
                "gst_category": "Registered Regular",
            }
        )
        cls.company.insert()

        cls.multi_gstin_company_name = "_Test Indian Registered Company"
        cls._create_company_address(
            cls.multi_gstin_company_name,
            gstin="27AAQCA8719H1Z6",
            address_title="_Test JE Multi GSTIN Billing",
        )

    @classmethod
    def _create_company_address(cls, company, gstin, address_title):
        address = frappe.new_doc("Address")
        address.address_title = address_title
        address.address_type = "Billing"
        address.address_line1 = "Test Address"
        address.city = "Mumbai"
        address.state = "Maharashtra"
        address.country = "India"
        address.pincode = "400001"
        address.gstin = gstin
        address.gst_category = "Registered Regular"
        address.append("links", {"link_doctype": "Company", "link_name": company})
        address.insert()

    def test_auto_set_company_gstin_for_single_linked_gstin(self):
        """
        When a company has exactly one GSTIN and company_gstin is not set on
        the Journal Entry, validate() should auto-populate company_gstin.
        """
        doc = create_itc_reversal_journal_entry(
            company=self.company_name,
            tax_amount=9,
            do_not_submit=True,
        )
        self.assertEqual(doc.company_gstin, self.company_gstin)

    def test_validate_mandatory_company_gstin_if_multiple_gstins(self):
        """
        When a company has multiple GSTINs and company_gstin is not set on the
        Journal Entry, validate() should raise a ValidationError.
        """

        self.assertRaisesRegex(
            frappe.ValidationError,
            re.compile(r"Company GSTIN is mandatory if any GST account is present\."),
            create_itc_reversal_journal_entry,
            company=self.multi_gstin_company_name,
            tax_amount=9,
        )

    def test_gst_tax_type_set_in_journal_entry(self):
        """
        Validate that gst_tax_type is correctly set for each account row in a Journal Entry.
        """
        doc = create_itc_reversal_journal_entry(
            company=self.company_name,
            tax_amount=9,
            do_not_submit=True,
        )

        # accounts[0] is GST Expense (None), accounts[1] is CGST, accounts[2] is SGST
        self.assertEqual(doc.accounts[1].gst_tax_type, "cgst")
        self.assertEqual(doc.accounts[2].gst_tax_type, "sgst")

    def test_itc_journal_entry_links_purchase_invoice_without_settling_it(self):
        """A linked reversal or reclaim fails to submit or rewrites the invoice outstanding."""
        invoice = create_purchase_invoice(is_in_state=1)
        reversal = self._submit_itc_entry_linked_to_invoice(create_itc_reversal_journal_entry, invoice)

        invoice.reload()
        self.assertEqual(invoice.outstanding_amount, 118)
        self.assertFalse(
            frappe.db.exists("GL Entry", {"voucher_no": reversal.name, "against_voucher": invoice.name})
        )

        get_payment_entry("Purchase Invoice", invoice.name).submit()
        reclaim = self._submit_itc_entry_linked_to_invoice(create_itc_reclaim_journal_entry, invoice)
        reclaim.cancel()
        reversal.cancel()

        invoice.reload()
        self.assertEqual(invoice.outstanding_amount, 0)
        self.assertEqual(invoice.status, "Paid")

    def test_itc_journal_entry_skips_party_and_account_check(self):
        """A linked ITC row fails the invoice's party and account check."""
        invoice = create_purchase_invoice(is_in_state=1)

        def entry_with_gst_rows_linked_to_invoice(voucher_type):
            entry = create_itc_reversal_journal_entry(
                tax_amount=9, company_gstin=invoice.company_gstin, do_not_submit=True
            )
            entry.voucher_type = voucher_type
            for row in entry.accounts[1:]:
                row.reference_type = "Purchase Invoice"
                row.reference_name = invoice.name

            return entry

        self.assertRaisesRegex(
            frappe.ValidationError,
            "Party / Account does not match",
            entry_with_gst_rows_linked_to_invoice("Journal Entry").save,
        )
        entry_with_gst_rows_linked_to_invoice("Reversal Of ITC").save()

    @change_settings("Accounts Settings", {"unlink_payment_on_cancellation_of_invoice": 1})
    def test_invoice_linked_in_itc_entry_cannot_be_cancelled(self):
        """Cancelling the invoice drops the link from its ITC reversal."""
        invoice = create_purchase_invoice(is_in_state=1)
        reversal = self._submit_itc_entry_linked_to_invoice(create_itc_reversal_journal_entry, invoice)

        self.assertRaisesRegex(
            frappe.ValidationError, f"Cancel ITC Journal Entry {reversal.name}", invoice.cancel
        )
        self.assertEqual(
            frappe.db.count(
                "Journal Entry Account",
                {"parent": reversal.name, "reference_name": invoice.name},
            ),
            2,
        )

    def test_invoice_linked_only_on_a_non_gst_row_cannot_be_cancelled(self):
        """An ITC entry linking the invoice only on its non-GST row lets the invoice be cancelled."""
        invoice = create_purchase_invoice(is_in_state=1)
        reversal = create_itc_reversal_journal_entry(
            tax_amount=9, company_gstin=invoice.company_gstin, do_not_submit=True
        )
        reversal.accounts[0].reference_type = "Purchase Invoice"
        reversal.accounts[0].reference_name = invoice.name
        reversal.submit()

        self.assertRaisesRegex(
            frappe.ValidationError, f"Cancel ITC Journal Entry {reversal.name}", invoice.cancel
        )

    def test_itc_journal_entry_rejects_invalid_invoice_links(self):
        """An ITC entry can link a draft invoice, a return or an invoice of another GSTIN."""
        draft = create_purchase_invoice(is_in_state=1, do_not_submit=True)
        purchase_return = create_purchase_invoice(is_in_state=1, is_return=1, qty=-1)
        invoice = create_purchase_invoice(is_in_state=1)
        other_gstin = next(
            gstin for gstin in get_gstin_list(invoice.company) if gstin != invoice.company_gstin
        )

        for linked_invoice, company_gstin, message in (
            (draft, None, "is not submitted"),
            (purchase_return, None, "is a return"),
            (invoice, other_gstin, "belongs to Company GSTIN"),
        ):
            self.assertRaisesRegex(
                frappe.ValidationError,
                message,
                self._submit_itc_entry_linked_to_invoice,
                create_itc_reversal_journal_entry,
                linked_invoice,
                company_gstin,
            )

    def test_itc_journal_entry_rejects_excess_reversal(self):
        """An ITC entry can reverse more ITC than the invoice carries."""
        invoice = create_purchase_invoice(is_in_state=1)
        self._submit_itc_entry_linked_to_invoice(create_itc_reversal_journal_entry, invoice)
        self.assertRaisesRegex(
            frappe.ValidationError,
            "cannot be more than its eligible ITC",
            self._submit_itc_entry_linked_to_invoice,
            create_itc_reversal_journal_entry,
            invoice,
        )

    def test_itc_limit_check_skips_linked_non_gst_row(self):
        """Linking the contra row to the invoice crashes the ITC limit check."""
        invoice = create_purchase_invoice(is_in_state=1)
        entry = create_itc_reversal_journal_entry(
            tax_amount=9, company_gstin=invoice.company_gstin, do_not_submit=True
        )
        for row in entry.accounts:
            row.reference_type = "Purchase Invoice"
            row.reference_name = invoice.name

        entry.save()

    def test_reversal_cannot_be_cancelled_while_reclaimed(self):
        """Cancelling a reversal leaves its reclaim with no reversed ITC behind it."""
        invoice = create_purchase_invoice(is_in_state=1)
        reversal = self._submit_itc_entry_linked_to_invoice(create_itc_reversal_journal_entry, invoice)
        reclaim = self._submit_itc_entry_linked_to_invoice(create_itc_reclaim_journal_entry, invoice)

        self.assertRaisesRegex(
            frappe.ValidationError, "cannot be more than the ITC reversed", reversal.cancel
        )

        reclaim.cancel()
        reversal.reload()
        reversal.cancel()

    def test_rule_42_43_reversal_is_not_reclaimable(self):
        """A permanent rules 42 & 43 reversal can be reclaimed."""
        invoice = create_purchase_invoice(is_in_state=1)
        self._submit_itc_entry_linked_to_invoice(
            create_itc_reversal_journal_entry,
            invoice,
            reversal_type="As per rules 42 & 43 of CGST Rules",
        )

        self.assertRaisesRegex(
            frappe.ValidationError,
            "cannot be more than the ITC reversed",
            self._submit_itc_entry_linked_to_invoice,
            create_itc_reclaim_journal_entry,
            invoice,
        )

    def test_itc_reversed_again_after_reclaim(self):
        """A reclaimed invoice cannot be reversed again when its payment is cancelled."""
        invoice = create_purchase_invoice(is_in_state=1)
        self._submit_itc_entry_linked_to_invoice(create_itc_reversal_journal_entry, invoice)
        self._submit_itc_entry_linked_to_invoice(create_itc_reclaim_journal_entry, invoice)
        self._submit_itc_entry_linked_to_invoice(create_itc_reversal_journal_entry, invoice)

    def test_reclaim_cannot_be_cancelled_when_reversed_again(self):
        """Cancelling a reclaim leaves two reversals standing, more than the eligible ITC."""
        invoice = create_purchase_invoice(is_in_state=1)
        self._submit_itc_entry_linked_to_invoice(create_itc_reversal_journal_entry, invoice)
        reclaim = self._submit_itc_entry_linked_to_invoice(create_itc_reclaim_journal_entry, invoice)
        self._submit_itc_entry_linked_to_invoice(create_itc_reversal_journal_entry, invoice)

        self.assertRaisesRegex(frappe.ValidationError, "cannot be more than its eligible ITC", reclaim.cancel)

    def test_itc_entry_can_be_cancelled_in_a_filed_month(self):
        """An ITC entry can't be cancelled once its month's GSTR-3B is filed."""
        invoice = create_purchase_invoice(is_in_state=1)
        reversal = self._submit_itc_entry_linked_to_invoice(create_itc_reversal_journal_entry, invoice)

        with gstr_3b_filed_on_portal(reversal.company_gstin, format_period(reversal.posting_date)):
            reversal.cancel()

    def test_itc_entry_cannot_be_undone_with_a_reverse_journal_entry(self):
        """Reversing an ITC entry posts negative ITC amounts that GSTR-3B reports in the wrong table."""
        invoice = create_purchase_invoice(is_in_state=1)
        reversal = self._submit_itc_entry_linked_to_invoice(create_itc_reversal_journal_entry, invoice)

        reverse_entry = make_reverse_journal_entry(reversal.name)
        reverse_entry.posting_date = reversal.posting_date
        self.assertRaisesRegex(frappe.ValidationError, "Cancel .* instead", reverse_entry.insert)

    def test_itc_limit_check_skips_linked_reverse_charge_row(self):
        """A linked reverse charge row crashes the ITC limit check."""
        invoice = create_purchase_invoice(is_in_state=1)
        entry = create_itc_reversal_journal_entry(
            tax_amount=9, company_gstin=invoice.company_gstin, do_not_submit=True
        )
        entry.accounts[1].account = get_gst_accounts_by_type(
            invoice.company, "Purchase Reverse Charge"
        ).cgst_account
        for row in entry.accounts[1:]:
            row.reference_type = "Purchase Invoice"
            row.reference_name = invoice.name

        entry.save()

    def test_itc_link_only_for_registered_company(self):
        """An unregistered company's ITC entry skips ERPNext's reference checks and ours."""
        doc = frappe._dict(voucher_type="Reversal Of ITC", company="_Test Indian Unregistered Company")
        row = frappe._dict(reference_type="Purchase Invoice")
        self.assertFalse(is_link_used_as_reference_only(doc, row))

        doc.company = "_Test Indian Registered Company"
        self.assertTrue(is_link_used_as_reference_only(doc, row))

    def _submit_itc_entry_linked_to_invoice(
        self, create_itc_entry, invoice, company_gstin=None, reversal_type="Others"
    ):
        entry = create_itc_entry(
            tax_amount=9, company_gstin=company_gstin or invoice.company_gstin, do_not_submit=True
        )
        if entry.voucher_type == "Reversal Of ITC":
            entry.ineligibility_reason = reversal_type

        for row in entry.accounts[1:]:
            row.reference_type = "Purchase Invoice"
            row.reference_name = invoice.name

        entry.submit()
        return entry
