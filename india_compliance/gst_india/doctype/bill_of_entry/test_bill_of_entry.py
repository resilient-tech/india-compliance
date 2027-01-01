# Copyright (c) 2023, Resilient Tech and Contributors
# See license.txt

import json
import re
from unittest.mock import patch

import frappe
from erpnext.accounts.doctype.journal_entry.mapper import make_reverse_journal_entry
from frappe.desk.form.load import run_onload
from frappe.exceptions import LinkExistsError
from frappe.tests import IntegrationTestCase
from frappe.utils import today

from india_compliance.gst_india.constants.default_accounts import (
    IC_CUSTOMS_DUTY_EXPENSE,
    IC_CUSTOMS_DUTY_PAYABLE,
)
from india_compliance.gst_india.doctype.bill_of_entry.bill_of_entry import (
    fetch_pending_boe_invoices,
    get_pi_items,
    make_bill_of_entry,
    make_journal_entry_for_payment,
    make_landed_cost_voucher,
)
from india_compliance.gst_india.overrides.test_transaction import create_cess_accounts
from india_compliance.gst_india.utils import get_gst_accounts_by_type
from india_compliance.gst_india.utils.itc_claim import format_period
from india_compliance.gst_india.utils.tests import create_purchase_invoice
from india_compliance.tests.erpnext_test_utils import make_project

IGNORE_TEST_RECORD_DEPENDENCIES = [
    "Bill of Entry",
    "Purchase Invoice",
    "Cost Center",
    "Tax Category",
    "Item",
    "UOM",
    "Item Tax Template",
    "Project",
    "Company",
    "Account",
]


class TestBillofEntry(IntegrationTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        frappe.db.set_single_value("GST Settings", "enable_overseas_transactions", 1)

    def test_create_bill_of_entry(self):
        pi = create_purchase_invoice(supplier="_Test Foreign Supplier", update_stock=1)

        # Create BOE

        boe = make_bill_of_entry(pi.name)
        boe.items[0].customs_duty = 100
        boe.bill_of_entry_no = "123"
        boe.bill_of_entry_date = today()
        boe.save()
        boe.submit()

        # Verify BOE
        self.assertDocumentEqual(
            {
                "total_customs_duty": 100,
                "total_taxes": 36,  # 18% IGST on (100 + 100)
                "total_amount_payable": 136,
            },
            boe,
        )

        # Verify GL Entries
        gl_entries = frappe.get_all(
            "GL Entry",
            filters={"voucher_type": "Bill of Entry", "voucher_no": boe.name},
            fields=["account", "debit", "credit"],
        )

        for gle in gl_entries:
            if gle.account == boe.customs_expense_account:
                self.assertEqual(gle.debit, boe.total_customs_duty)
            elif "IGST" in gle.account:
                self.assertEqual(gle.debit, boe.total_taxes)
            elif gle.account == boe.customs_payable_account:
                self.assertEqual(gle.credit, boe.total_amount_payable)

        # Create Journal Entry
        je = make_journal_entry_for_payment(boe.name)
        je.cheque_no = "123"
        je.save()
        je.submit()

        self.assertDocumentEqual(
            {
                "account": boe.customs_payable_account,
                "debit": boe.total_amount_payable,
            },
            je.accounts[0],
        )
        self.assertEqual(je.total_debit, boe.total_amount_payable)

        # Create Landed Cost Voucher
        lcv = make_landed_cost_voucher(boe.name)
        lcv.save()
        lcv.submit()

        item = pi.items[0]
        self.assertDocumentEqual(
            {
                "purchase_receipts": [
                    {
                        "receipt_document_type": "Purchase Invoice",
                        "receipt_document": pi.name,
                    }
                ],
                "items": [
                    {
                        "item_code": item.item_code,
                        "purchase_receipt_item": item.name,
                        "applicable_charges": boe.total_customs_duty,
                    }
                ],
                "taxes": [
                    {
                        "expense_account": boe.customs_expense_account,
                        "amount": boe.total_customs_duty,
                    }
                ],
                "distribute_charges_based_on": "Distribute Manually",
            },
            lcv,
        )

    def test_non_gst_charge_in_boe(self):
        pi = create_purchase_invoice(supplier="_Test Foreign Supplier", update_stock=1)

        boe = make_bill_of_entry(pi.name)
        boe.items[0].customs_duty = 100
        boe.bill_of_entry_no = "123"
        boe.bill_of_entry_date = today()
        boe.append(
            "taxes",
            {
                "charge_type": "Actual",
                "account_head": "Miscellaneous Expenses - _TIRC",
                "rate": 5,
                "tax_amount": 500,
            },
        )
        boe.append(
            "taxes",
            {
                "charge_type": "Actual",
                "account_head": "Round Off - _TIRC",
                "tax_amount": -0.3,
            },
        )
        boe.save()
        boe.submit()

        self.assertDocumentEqual(
            {"total_taxes": 535.7, "total_amount_payable": 635.7},
            boe,
        )
        self.assertEqual(boe.items[0].igst_amount, 36)
        self.assertEqual(boe.taxes[1].rate, 0)

        round_off_gle = frappe.db.get_value(
            "GL Entry",
            {"voucher_type": "Bill of Entry", "voucher_no": boe.name, "account": "Round Off - _TIRC"},
            ["debit", "credit"],
            as_dict=True,
        )
        self.assertEqual(round_off_gle.debit, 0)
        self.assertEqual(round_off_gle.credit, 0.3)

        lcv = make_landed_cost_voucher(boe.name)
        self.assertEqual([tax.amount for tax in lcv.taxes], [100])

        penalty_gle = frappe.db.get_value(
            "GL Entry",
            {
                "voucher_type": "Bill of Entry",
                "voucher_no": boe.name,
                "account": "Miscellaneous Expenses - _TIRC",
            },
            ["debit", "cost_center"],
            as_dict=True,
        )
        self.assertEqual(penalty_gle.debit, 500)
        self.assertEqual(penalty_gle.cost_center, "Main - _TIRC")

        igst_cost_center = frappe.db.get_value(
            "GL Entry",
            {"voucher_type": "Bill of Entry", "voucher_no": boe.name, "account": "Input Tax IGST - _TIRC"},
            "cost_center",
        )
        self.assertFalse(igst_cost_center)

    def test_non_input_gst_account_in_boe(self):
        pi = create_purchase_invoice(supplier="_Test Foreign Supplier", update_stock=1)

        boe = make_bill_of_entry(pi.name)
        boe.bill_of_entry_no = "123"
        boe.bill_of_entry_date = today()
        boe.taxes[0].account_head = "Output Tax IGST - _TIRC"

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"Only Input IGST and CESS accounts are allowed"),
            boe.save,
        )

        boe.taxes[0].account_head = "Miscellaneous Expenses - _TIRC"
        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"Input IGST account .* is required"),
            boe.save,
        )

        boe.taxes[0].account_head = frappe.db.get_value(
            "Account", {"company": ("!=", boe.company), "is_group": 0}
        )
        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"does not belong"),
            boe.save,
        )

        boe.taxes[0].account_head = "Indirect Expenses - _TIRC"
        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"account group"),
            boe.save,
        )

        boe.taxes[0].account_head = "Input Tax IGST - _TIRC"
        with patch(
            "india_compliance.gst_india.doctype.bill_of_entry.bill_of_entry.get_gst_accounts_by_type",
            return_value=frappe._dict(igst_account=None),
        ):
            self.assertRaisesRegex(
                frappe.exceptions.ValidationError,
                re.compile(r"Please set the Input IGST account"),
                boe.save,
            )

        boe.append(
            "taxes",
            {
                "charge_type": "On Net Total",
                "account_head": "Miscellaneous Expenses - _TIRC",
                "rate": 2,
            },
        )
        boe.save()
        self.assertEqual(boe.taxes[1].tax_amount, 2)
        self.assertEqual(boe.items[0].igst_amount, 18)

        exempt_boe = make_bill_of_entry(pi.name)
        exempt_boe.taxes[0].rate = 0
        exempt_boe.get_items_from_purchase_invoice([pi.name])
        self.assertEqual(len(exempt_boe.taxes), 1)
        self.assertEqual(exempt_boe.taxes[0].rate, 0)

    def test_gst_details_in_boe(self):
        pi = create_purchase_invoice(supplier="_Test Foreign Supplier", update_stock=1)

        # Create BOE
        boe = make_bill_of_entry(pi.name)
        boe.bill_of_entry_no = "123"
        boe.bill_of_entry_date = today()
        boe.items[0].customs_duty = 100
        boe.save()

        self.assertDocumentEqual(
            {
                "gst_treatment": "Taxable",
                "igst_rate": 18,
                "cgst_rate": 0,
                "sgst_rate": 0,
                "cess_rate": 0,
                "cess_non_advol_rate": 0,
                "igst_amount": 36,
                "cgst_amount": 0,
                "sgst_amount": 0,
                "cess_amount": 0,
                "cess_non_advol_amount": 0,
            },
            boe.items[0],
        )

        # test cess non_advol
        create_cess_accounts()

        gst_accounts = get_gst_accounts_by_type(boe.company, "Input")
        boe.append(
            "taxes",
            {
                "charge_type": "On Item Quantity",
                "account_head": gst_accounts.cess_non_advol_account,
                "rate": 20,
                "cost_center": "Main - _TIRC",
                "item_wise_tax_rates": {},
            },
        )

        boe.save()
        self.assertDocumentEqual(
            {
                "gst_treatment": "Taxable",
                "igst_rate": 18,
                "cgst_rate": 0,
                "sgst_rate": 0,
                "cess_rate": 0,
                "cess_non_advol_rate": 20,
                "igst_amount": 36,
                "cgst_amount": 0,
                "sgst_amount": 0,
                "cess_amount": 0,
                "cess_non_advol_amount": 20,
            },
            boe.items[0],
        )

    def test_charge_type_actual_without_item_wise_tax_rates(self):
        pi = create_purchase_invoice(supplier="_Test Foreign Supplier", update_stock=1)

        # Create BOE
        boe = make_bill_of_entry(pi.name)
        boe.bill_of_entry_no = "123"
        boe.bill_of_entry_date = today()
        boe.append(
            "taxes",
            {
                "charge_type": "Actual",
                "account_head": "Input Tax IGST - _TIRC",
                "tax_amount": 18,
                "cost_center": "Main - _TIRC",
                "item_wise_tax_rates": {},
            },
        )

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(Tax Row #\d+: Charge Type is set to Actual. However, this would*)"),
            boe.save,
        )

        boe.taxes = []

        boe.append(
            "taxes",
            {
                "charge_type": "Actual",
                "account_head": "Input Tax IGST - _TIRC",
                "tax_amount": 30,
                "cost_center": "Main - _TIRC",
                "item_wise_tax_rates": json.dumps({boe.items[0].name: 18}),
            },
        )

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(Tax Row #\d+: Charge Type is set to Actual. However, Tax Amount*)"),
            boe.save,
        )

        boe.taxes = []

        boe.append(
            "taxes",
            {
                "charge_type": "Actual",
                "account_head": "Input Tax IGST - _TIRC",
                "tax_amount": 18,
                "cost_center": "Main - _TIRC",
                "item_wise_tax_rates": json.dumps({boe.items[0].name: 18}),
            },
        )

        boe.save()

    def test_charge_type_actual_preserves_item_wise_tax_rates(self):

        pi = create_purchase_invoice(supplier="_Test Foreign Supplier", update_stock=1)

        boe = make_bill_of_entry(pi.name)
        boe.bill_of_entry_no = "123"
        boe.bill_of_entry_date = today()
        boe.save()

        manual_rates = json.dumps({boe.items[0].name: 18})
        boe.taxes = []
        boe.append(
            "taxes",
            {
                "charge_type": "Actual",
                "account_head": "Input Tax IGST - _TIRC",
                "tax_amount": 18,
                "cost_center": "Main - _TIRC",
                "item_wise_tax_rates": manual_rates,
            },
        )

        boe.save()

        actual_row = next(tax for tax in boe.taxes if tax.charge_type == "Actual")
        self.assertEqual(actual_row.item_wise_tax_rates, manual_rates)
        self.assertEqual(actual_row.tax_amount, 18)

        # Actual rows are user-entered and must still be included in the totals.
        self.assertEqual(boe.total_taxes, 18)
        self.assertEqual(boe.total_amount_payable, boe.total_customs_duty + 18)

    def test_item_tax_template_follows_price_of_one_unit(self):
        item = frappe.get_doc(
            {
                "doctype": "Item",
                "item_code": "_Test Item With Price Range",
                "item_group": "Products",
                "gst_hsn_code": "61149090",
                "stock_uom": "Nos",
                "is_stock_item": 0,
                "taxes": [
                    {"item_tax_template": "GST 5% - _TIRC", "maximum_net_rate": 2500},
                    {
                        "item_tax_template": "GST 18% - _TIRC",
                        "minimum_net_rate": 2500.01,
                        "maximum_net_rate": 100000,
                    },
                ],
            }
        ).insert()

        for qty, rate, template in ((10, 1000, "GST 5% - _TIRC"), (10, 3000, "GST 18% - _TIRC")):
            pi = create_purchase_invoice(
                supplier="_Test Foreign Supplier", item_code=item.name, qty=qty, rate=rate
            )
            self.assertEqual(pi.items[0].item_tax_template, template)

            boe = make_bill_of_entry(pi.name)
            boe.bill_of_entry_no = "123"
            boe.bill_of_entry_date = today()
            boe.save()
            self.assertEqual(boe.items[0].item_tax_template, template)

        # duty changed since the last save; 2500.006 for one unit is in no range until rounded
        boe.items[0].update({"assessable_value": 24000, "customs_duty": 0})
        boe.save()
        self.assertEqual(boe.items[0].item_tax_template, "GST 5% - _TIRC")

        boe.items[0].customs_duty = 1000.06
        boe.save()
        self.assertEqual(boe.items[0].item_tax_template, template)

        # row without a quantity uses the whole value
        boe.items[0].update({"assessable_value": 10000, "customs_duty": 0})
        for qty, template in ((10, "GST 5% - _TIRC"), (0, "GST 18% - _TIRC")):
            boe.items[0].qty = qty
            boe.save()
            self.assertEqual(boe.items[0].item_tax_template, template)

    def test_pending_boe_qty(self):
        pi = create_purchase_invoice(supplier="_Test Foreign Supplier", update_stock=1)

        self.assertDocumentEqual(
            {
                "pending_boe_qty": 1,
            },
            pi.items[0],
        )

        # Create BOE
        boe = make_bill_of_entry(pi.name)
        boe.bill_of_entry_no = "123"
        boe.bill_of_entry_date = today()
        boe.save()
        boe.submit()

        pi.reload()
        self.assertDocumentEqual(
            {
                "pending_boe_qty": 0,
            },
            pi.items[0],
        )

        boe.cancel()
        pi.reload()

        self.assertDocumentEqual(
            {
                "pending_boe_qty": 1,
            },
            pi.items[0],
        )

        # with partial boe
        pi = create_purchase_invoice(supplier="_Test Foreign Supplier", update_stock=1, qty=2)
        boe = make_bill_of_entry(pi.name)
        boe.bill_of_entry_no = "123"
        boe.bill_of_entry_date = today()
        boe.items[0].qty = 1
        boe.save()
        boe.submit()

        pi.reload()
        self.assertDocumentEqual(
            {
                "pending_boe_qty": 1,
            },
            pi.items[0],
        )

        boe.cancel()
        pi.reload()
        self.assertDocumentEqual(
            {
                "pending_boe_qty": 2,
            },
            pi.items[0],
        )

    def test_pay_bill_of_entry_in_parts(self):
        boe = self.create_bill_of_entry()
        self.assertEqual(boe.total_amount_payable, 136)

        first = create_payment_journal_entry(boe, 100)
        first.submit()
        self.assertOutstandingAmount(boe, 36)

        draft = create_payment_journal_entry(boe, 30)
        self.assertOutstandingAmount(boe, 36)

        draft.submit()
        self.assertOutstandingAmount(boe, 6)

        last = create_payment_journal_entry(boe)
        self.assertEqual(last.total_debit, 6)
        last.submit()
        self.assertOutstandingAmount(boe, 0)

        # cancelled amount is unpaid again
        draft.cancel()
        self.assertOutstandingAmount(boe, 30)

        reversal = make_reverse_journal_entry(last.name)
        reversal.posting_date = today()
        reversal.save()
        reversal.submit()
        self.assertOutstandingAmount(boe, 36)

        # only the customs payable account holds what is owed
        expense_row = make_journal_entry_for_payment(boe.name)
        expense_row.cheque_no = "123"
        expense_row.accounts[0].account = boe.customs_expense_account
        expense_row.save()
        expense_row.submit()
        self.assertOutstandingAmount(boe, 36)

        # overpaying is allowed and never fills a negative amount
        create_payment_journal_entry(boe, 50).submit()
        self.assertOutstandingAmount(boe, 0)
        self.assertRaisesRegex(
            frappe.ValidationError,
            re.compile(r"Both Debit and Credit values cannot be zero"),
            create_payment_journal_entry,
            boe,
        )

    def test_rounding_leaves_nothing_to_pay(self):
        # half a paisa: the ledger books the rounded payable
        boe = self.create_bill_of_entry(customs_duty=64.025, igst_rate=0, rate=100, qty=1)
        self.assertOutstandingAmount(boe, 64.02)
        create_payment_journal_entry(boe).submit()
        self.assertOutstandingAmount(boe, 0)

        # 0.3 - 0.1 is 0.19999999999999998 in floats
        boe = self.create_bill_of_entry(customs_duty=0.3, igst_rate=0, rate=100, qty=1)
        create_payment_journal_entry(boe, 0.1).submit()
        self.assertOutstandingAmount(boe, 0.2)

    def test_nothing_payable(self):
        boe = self.create_bill_of_entry(customs_duty=0, igst_rate=0)

        self.assertEqual(boe.total_amount_payable, 0)
        self.assertOutstandingAmount(boe, 0)

    def test_cancel_and_amend_paid_bill_of_entry(self):
        boe = self.create_bill_of_entry()

        je = create_payment_journal_entry(boe, 100)
        je.submit()

        frappe.db.savepoint("before_cancel")
        self.assertRaises(LinkExistsError, frappe.get_doc(boe.doctype, boe.name).cancel)
        frappe.db.rollback(save_point="before_cancel")

        je.cancel()
        boe.cancel()

        run_onload(boe)
        self.assertNotIn("outstanding_amount", boe.get_onload())
        self.assertRaises(frappe.ValidationError, make_journal_entry_for_payment, boe.name)

        amended = frappe.copy_doc(boe)
        amended.amended_from = boe.name
        amended.docstatus = 0
        amended.save()
        amended.submit()
        self.assertOutstandingAmount(amended, 136)

    def create_bill_of_entry(self, customs_duty=100, igst_rate=18, **invoice_args):
        pi = create_purchase_invoice(supplier="_Test Foreign Supplier", update_stock=1, **invoice_args)

        boe = make_bill_of_entry(pi.name)
        boe.items[0].customs_duty = customs_duty
        boe.taxes[0].rate = igst_rate
        boe.bill_of_entry_no = "123"
        boe.bill_of_entry_date = today()

        boe.save()
        boe.submit()

        return boe

    def assertOutstandingAmount(self, boe, amount):
        je = make_journal_entry_for_payment(boe.name)
        self.assertEqual(je.accounts[0].debit_in_account_currency, amount)
        self.assertEqual(je.accounts[1].credit_in_account_currency, amount)

        run_onload(boe)
        self.assertEqual(boe.get_onload("outstanding_amount"), amount)

    def test_project_in_gl_entries(self):
        """Test that project from Purchase Invoice is auto-copied to Bill of Entry and passed to GL Entry"""
        project = make_project(
            {
                "project_name": "_Test BOE Project",
                "company": "_Test Indian Registered Company",
            }
        ).name

        # Test 1: Project set on PI item
        pi = create_purchase_invoice(supplier="_Test Foreign Supplier", update_stock=1, do_not_submit=True)
        pi.items[0].project = project
        pi.submit()

        boe = make_bill_of_entry(pi.name)
        self.assertEqual(boe.items[0].project, project)

        boe.items[0].customs_duty = 100
        boe.bill_of_entry_no = "456"
        boe.bill_of_entry_date = today()
        boe.save()
        boe.submit()

        gl_entry = frappe.get_value(
            "GL Entry",
            {
                "voucher_type": "Bill of Entry",
                "voucher_no": boe.name,
                "account": boe.customs_expense_account,
            },
            "project",
        )
        self.assertEqual(gl_entry, project)

        # Test 2: Project set on PI header only (not on item) - should fallback
        pi2 = create_purchase_invoice(supplier="_Test Foreign Supplier", update_stock=1, do_not_submit=True)
        pi2.project = project
        pi2.items[0].project = None
        pi2.submit()

        boe2 = make_bill_of_entry(pi2.name)
        self.assertEqual(boe2.items[0].project, project)

        # Test get_pi_items function

        pi_items = get_pi_items([pi2.name])
        self.assertEqual(pi_items[0].project, project)

    def test_itc_claim_period_auto_set(self):
        """Test that ITC claim period is auto-set on Bill of Entry creation."""
        pi = create_purchase_invoice(supplier="_Test Foreign Supplier", update_stock=1)

        boe = make_bill_of_entry(pi.name)
        boe.bill_of_entry_no = "123"
        boe.bill_of_entry_date = today()
        boe.save()

        # ITC claim period should be set to posting period by default
        expected_period = format_period(boe.posting_date)
        self.assertEqual(boe.itc_claim_period, expected_period)

    def test_create_bill_of_entry_for_sez_goods_only(self):
        """
        SEZ goods-only invoice should allow BOE creation
        """
        pi = create_purchase_invoice(
            supplier="_Test Registered Supplier",
            supplier_address="_Test Registered Supplier-Billing-2",
            update_stock=1,
            do_not_submit=True,
            do_not_save=True,
        )
        pi.insert()
        pi.submit()

        pi.reload()
        self.assertEqual(pi.items[0].pending_boe_qty, 1)

        boe = make_bill_of_entry(pi.name)
        self.assertEqual(len(boe.items), 1)
        self.assertEqual(boe.items[0].pi_detail, pi.items[0].name)

    def test_sez_service_invoice_no_boe(self):
        """
        SEZ service-only invoice should have pending_boe_qty = 0
        """
        pi = create_purchase_invoice(
            supplier="_Test Registered Supplier",
            supplier_address="_Test Registered Supplier-Billing-2",
            item_code="_Test Service Item",
            do_not_submit=True,
            do_not_save=True,
        )
        pi.insert()
        pi.submit()

        pi.reload()
        self.assertEqual(pi.items[0].pending_boe_qty, 0)

    def test_sez_pending_boe_qty(self):
        """
        SEZ goods invoice: pending_boe_qty decrements on BOE submit,
        restores on cancel, and handles partial BOE correctly.
        """
        pi = create_purchase_invoice(
            supplier="_Test Registered Supplier",
            supplier_address="_Test Registered Supplier-Billing-2",
            update_stock=1,
            qty=2,
            do_not_submit=True,
            do_not_save=True,
        )
        pi.insert()
        pi.submit()

        boe = make_bill_of_entry(pi.name)
        boe.bill_of_entry_no = "SEZ-BOE-002"
        boe.bill_of_entry_date = today()
        boe.items[0].qty = 1
        boe.save()
        boe.submit()

        pi.reload()
        self.assertEqual(pi.items[0].pending_boe_qty, 1)

        boe.cancel()
        pi.reload()
        self.assertEqual(pi.items[0].pending_boe_qty, 2)

    def test_validate_account_currency_error_message(self):
        pi = create_purchase_invoice(supplier="_Test Foreign Supplier", update_stock=1)
        boe = make_bill_of_entry(pi.name)

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^Account .* must be of INR currency"),
            boe.validate_account_currency,
            boe.customs_payable_account,
            "USD",
        )

    def test_sez_goods_with_gst_taxes_cannot_be_linked_to_boe(self):
        """
        A SEZ goods invoice with GST taxes has is_boe_applicable = 0 and
        must fail BOE validation even if linked manually.
        """
        # SEZ Invoice with GST taxes - not BOE eligible
        pi2 = create_purchase_invoice(
            supplier="_Test Registered Supplier",
            supplier_address="_Test Registered Supplier-Billing-2",
            update_stock=1,
            is_out_state=True,
            do_not_save=True,
            do_not_submit=True,
        )
        pi2.save()
        pi2.submit()
        self.assertEqual(pi2.is_boe_applicable, 0)

        company = frappe.get_cached_doc("Company", pi2.company)
        gst_accounts = get_gst_accounts_by_type(pi2.company, "Input")

        boe = frappe.get_doc(
            {
                "doctype": "Bill of Entry",
                "company": pi2.company,
                "company_gstin": pi2.company_gstin,
                "bill_of_entry_no": "SEZ-BOE-003",
                "bill_of_entry_date": today(),
                "posting_date": today(),
                "customs_expense_account": company.get_default_account(IC_CUSTOMS_DUTY_EXPENSE),
                "customs_payable_account": company.get_default_account(IC_CUSTOMS_DUTY_PAYABLE),
                "items": [
                    {
                        "item_code": pi2.items[0].item_code,
                        "purchase_invoice": pi2.name,
                        "pi_detail": pi2.items[0].name,
                        "qty": pi2.items[0].qty,
                        "uom": pi2.items[0].uom,
                        "assessable_value": pi2.items[0].taxable_value,
                        "customs_duty": 0,
                        "cost_center": pi2.items[0].cost_center,
                    }
                ],
                "taxes": [
                    {
                        "charge_type": "On Net Total",
                        "account_head": gst_accounts.igst_account,
                        "rate": 0,
                        "cost_center": pi2.items[0].cost_center,
                    }
                ],
            }
        )

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^Bill of Entry is not applicable for Purchase Invoice"),
            boe.save,
        )

    def test_boe_not_applicable_excludes_invoice_from_boe(self):
        """
        An Import Of Service invoice (is_boe_applicable auto-set to 0) must not
        appear in get_pi_items or fetch_pending_boe_invoices.
        """
        pi = create_purchase_invoice(
            supplier="_Test Foreign Supplier",
            item_code="_Test Service Item",
            do_not_submit=True,
        )
        self.assertEqual(pi.is_boe_applicable, 0)
        pi.submit()

        pi.reload()
        self.assertEqual(pi.items[0].pending_boe_qty, 0)
        self.assertEqual(get_pi_items([pi.name]), [])

        pending_invoices = fetch_pending_boe_invoices(
            doctype="Purchase Invoice",
            txt="",
            searchfield="name",
            start=0,
            page_len=20,
            filters={},
        )

        self.assertNotIn(pi.name, [invoice.name for invoice in pending_invoices])

    def test_get_items_follows_invoice_permissions(self):
        pi = create_purchase_invoice(supplier="_Test Foreign Supplier", update_stock=1)
        user = frappe.get_doc(
            {
                "doctype": "User",
                "email": "boe-items@example.com",
                "first_name": "BoE Items",
                "send_welcome_email": 0,
                "roles": [{"role": "Accounts User"}],
            }
        ).insert(ignore_permissions=True)
        user_permission = frappe.get_doc(
            {
                "doctype": "User Permission",
                "user": user.name,
                "allow": "Company",
                "for_value": pi.company,
            }
        ).insert(ignore_permissions=True)

        def get_items():
            boe = frappe.new_doc("Bill of Entry", company=pi.company, company_gstin=pi.company_gstin)
            with self.set_user(user.name):
                boe.get_items_from_purchase_invoice([pi.name])
            return [row.purchase_invoice for row in boe.items]

        self.assertEqual(get_items(), [pi.name])

        user_permission.for_value = "_Test Indian Unregistered Company"
        user_permission.save(ignore_permissions=True)
        self.assertEqual(get_items(), [])

    def test_get_items_keeps_existing_rows(self):
        pi1, pi2, pi3, pi4, pi5 = (
            create_purchase_invoice(supplier="_Test Foreign Supplier", update_stock=1) for _ in range(5)
        )

        boe = make_bill_of_entry(pi1.name)
        boe.items[0].customs_duty = 77
        boe.items[0].assessable_value = 150
        boe.bill_of_entry_no = "123"
        boe.bill_of_entry_date = today()
        boe.save()

        saved_row = boe.items[0].name

        boe.get_items_from_purchase_invoice([pi2.name])

        self.assertEqual(boe.items[0].name, saved_row)
        self.assertEqual(boe.items[0].customs_duty, 77)
        self.assertEqual(boe.items[0].assessable_value, 150)
        self.assertEqual(boe.items[1].customs_duty, 0)
        self.assertEqual(boe.total_customs_duty, 77)
        self.assertEqual(boe.total_taxable_value, 327)
        self.assertEqual(boe.total_taxes, 58.86)
        self.assertEqual(boe.total_amount_payable, 135.86)

        boe.save()
        boe.reload()

        new_row = boe.items[1].name
        self.assertEqual(
            [(row.name, row.purchase_invoice, row.customs_duty) for row in boe.items],
            [(saved_row, pi1.name, 77), (new_row, pi2.name, 0)],
        )
        self.assertEqual(boe.total_taxes, 58.86)
        item_wise_tax_rates = json.loads(boe.taxes[0].item_wise_tax_rates)
        self.assertEqual(item_wise_tax_rates[saved_row], 18)
        self.assertEqual(item_wise_tax_rates[new_row], 18)

        boe.items[1].customs_duty = 50
        boe.get_items_from_purchase_invoice([pi1.name])
        boe.save()
        boe.reload()

        self.assertEqual(
            [(row.name, row.customs_duty) for row in boe.items],
            [(saved_row, 77), (new_row, 50)],
        )

        boe.taxes[0].rate = 5
        boe.save()

        boe.get_items_from_purchase_invoice([pi3.name])
        boe.save()
        boe.reload()

        self.assertEqual(len(boe.items), 3)
        self.assertEqual([tax.rate for tax in boe.taxes], [5])
        self.assertEqual(boe.total_taxes, 23.85)

        boe.submit()

        self.assertEqual(
            sum(frappe.get_all("Bill of Entry Item", {"parent": boe.name}, pluck="taxable_value")),
            boe.total_taxable_value,
        )

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"only on a draft"),
            boe.get_items_from_purchase_invoice,
            [pi4.name],
        )

        boe = make_bill_of_entry(pi4.name)
        boe.items[0].customs_duty = 40
        boe.get_items_from_purchase_invoice([pi5.name])

        self.assertEqual([row.customs_duty for row in boe.items], [40, 0])

        boe.bill_of_entry_no = "456"
        boe.bill_of_entry_date = today()
        boe.save()
        boe.reload()

        self.assertEqual([row.customs_duty for row in boe.items], [40, 0])
        self.assertEqual(boe.total_taxes, 43.2)

        for customs_duty, expected_duty in ((None, 0), ("", 0), ("25", 25), ("abc", 0)):
            boe.items[0].customs_duty = customs_duty
            boe.get_items_from_purchase_invoice([pi4.name])
            self.assertEqual(boe.items[0].customs_duty, expected_duty)

        company = frappe.get_cached_doc("Company", boe.company)
        self.assertEqual(boe.customs_expense_account, company.get_default_account(IC_CUSTOMS_DUTY_EXPENSE))
        self.assertEqual(boe.customs_payable_account, company.get_default_account(IC_CUSTOMS_DUTY_PAYABLE))

        expense_account = frappe.db.get_value(
            "Account",
            {
                "company": boe.company,
                "root_type": "Expense",
                "is_group": 0,
                "account_currency": "INR",
                "name": ["!=", boe.customs_expense_account],
            },
        )
        payable_account = frappe.db.get_value(
            "Account",
            {
                "company": boe.company,
                "root_type": "Liability",
                "account_type": ["!=", "Payable"],
                "is_group": 0,
                "account_currency": "INR",
                "name": ["!=", boe.customs_payable_account],
            },
        )
        boe.customs_expense_account = expense_account
        boe.customs_payable_account = payable_account
        boe.get_items_from_purchase_invoice([pi5.name])
        boe.save()
        boe.reload()

        self.assertEqual(boe.customs_expense_account, expense_account)
        self.assertEqual(boe.customs_payable_account, payable_account)


def create_payment_journal_entry(boe, amount=None):
    je = make_journal_entry_for_payment(boe.name)
    je.cheque_no = "123"

    if amount:
        je.accounts[0].debit_in_account_currency = amount
        je.accounts[1].credit_in_account_currency = amount

    return je.save()
