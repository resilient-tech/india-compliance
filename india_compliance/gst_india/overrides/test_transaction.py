import json
import re

import frappe
from erpnext.accounts.doctype.purchase_invoice.purchase_invoice import (
    make_regional_gl_entries,
)
from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return
from erpnext.accounts.party import _get_party_details, get_regional_address_details
from erpnext.buying.doctype.purchase_order.purchase_order import make_purchase_receipt
from erpnext.buying.doctype.supplier_quotation.supplier_quotation import (
    make_purchase_order as make_purchase_order_from_supplier_quotation,
)
from erpnext.controllers.accounts_controller import (
    update_child_qty_rate,
    update_gl_dict_with_regional_fields,
)
from erpnext.controllers.sales_and_purchase_return import make_return_doc
from erpnext.controllers.taxes_and_totals import get_regional_round_off_accounts
from erpnext.selling.doctype.quotation.quotation import make_sales_order as make_sales_order_from_quotation
from erpnext.selling.doctype.sales_order.sales_order import (
    make_delivery_note,
    make_purchase_order,
)
<<<<<<< HEAD
from erpnext.selling.doctype.sales_order.sales_order import (
    make_sales_invoice as make_sales_invoice_from_so,
)
from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_invoice
=======
from erpnext.selling.doctype.sales_order.mapper import (
    make_sales_invoice as make_sales_invoice_from_sales_order,
)
from erpnext.stock.doctype.delivery_note.mapper import make_sales_invoice
from erpnext.stock.doctype.purchase_receipt.mapper import make_purchase_invoice
>>>>>>> 24ba54c (feat: mark SEZ supplies not for authorised operations)
from erpnext.stock.doctype.purchase_receipt.purchase_receipt import (
    make_purchase_invoice,
    update_regional_gl_entries,
)
from frappe.desk.form.load import run_onload
from frappe.model.mapper import get_mapped_doc
from frappe.tests.utils import FrappeTestCase, change_settings
from frappe.utils import add_days, add_to_date, flt, getdate, now_datetime, today
from parameterized import parameterized_class

from india_compliance.gst_india.constants import (
    GST_TAX_TYPES,
    SALES_DOCTYPES,
)
from india_compliance.gst_india.constants.custom_fields import E_WAYBILL_FIELDS
from india_compliance.gst_india.overrides.transaction import (
    ADDRESS_DEPENDENT_FIELDS,
    DOCTYPES_WITH_GST_DETAIL,
    ItemGSTDetails,
    _is_multicurrency_doc,
    get_gst_details,
    sync_address_dependent_fields_after_submit,
    sync_gst_details_from_address,
    validate_gst_refund_accounts,
)
from india_compliance.gst_india.setup.property_setters import ADDRESS_FIELDS_BY_DOCTYPE
from india_compliance.gst_india.utils.e_waybill import (
    mark_e_waybill_as_cancelled,
    mark_e_waybill_as_generated,
)
from india_compliance.gst_india.utils.gstr3b.gstr3b_inward_data import GSTR3BInwardQuery
from india_compliance.gst_india.utils.gstr_1.gstr_1_data import GSTR1Query
from india_compliance.gst_india.utils.jinja import get_gst_breakup
from india_compliance.gst_india.utils.tests import (
    THREE_DECIMAL_NUMBER_FORMAT,
    TRANSPORTER_DETAILS,
    _append_taxes,
    append_item,
    create_purchase_invoice,
    create_sales_invoice,
    create_transaction,
)
from india_compliance.patches.post_install import set_out_of_scope_of_gst


@parameterized_class(
    ("doctype",),
    [
        ("Purchase Order",),
        ("Purchase Receipt",),
        ("Purchase Invoice",),
        ("Supplier Quotation",),
        ("Quotation",),
        ("Sales Order",),
        ("Delivery Note",),
        ("Sales Invoice",),
        # TODO: Fix in ERPNext
        # ("POS Invoice"),
    ],
)
class TestTransaction(FrappeTestCase):
    @classmethod
    def setUpClass(cls):
        frappe.db.savepoint("before_test_transaction")
        cls.is_sales_doctype = cls.doctype in SALES_DOCTYPES
        create_cess_accounts()

    @classmethod
    def tearDownClass(cls):
        frappe.db.rollback(save_point="before_test_transaction")

    @classmethod
    def setUp(cls):
        cls.transaction_details = frappe._dict(doctype=cls.doctype)
        if cls.doctype == "Quotation":
            cls.transaction_details.party_name = "_Test Registered Customer"

            # Hack. Avoid failing validations as quotation does not have customer field
            cls.transaction_details.customer = "_Test Registered Customer"

        if cls.doctype == "Purchase Invoice":
            cls.transaction_details.bill_no = frappe.generate_hash(length=5)

    def test_transaction_for_unregistered_company(self):
        if self.is_sales_doctype:
            self.transaction_details.customer = "_Test Registered Customer"
        else:
            self.transaction_details.supplier = "_Test Registered Supplier"

        doc = create_transaction(
            **self.transaction_details,
            company="_Test Indian Unregistered Company",
        )

        # No validation error should occur for unregistered company
        self.assertDocumentEqual({"gst_category": "Registered Regular", "taxes": []}, doc)

    def test_transaction_for_foreign_company(self):
        if self.is_sales_doctype:
            self.transaction_details.customer = "_Test Registered Customer"
        else:
            self.transaction_details.supplier = "_Test Registered Supplier"

        doc = create_transaction(
            **self.transaction_details,
            company="_Test Foreign Company",
            currency="USD",
        )

        # No validation error should occur for foreign company
        self.assertDocumentEqual({"gst_category": "Registered Regular", "taxes": []}, doc)

    def test_transaction_with_gst_and_non_gst_items(self):
        error_message = re.compile(r"^(Items not covered under GST cannot be clubbed.*)$")

        # on insert
        doc = create_transaction(**self.transaction_details, do_not_save=True)
        append_item(doc, frappe._dict(item_code="_Test Non GST Item"))
        self.assertRaisesRegex(frappe.exceptions.ValidationError, error_message, doc.insert)

        # on re-save: a domestic doc must still raise when a Non-GST item is added
        doc = create_transaction(**self.transaction_details, do_not_submit=True)
        append_item(doc, frappe._dict(item_code="_Test Non GST Item"))
        self.assertRaisesRegex(frappe.exceptions.ValidationError, error_message, doc.save)

    def test_out_of_scope_of_gst(self):
        doc = create_transaction(**self.transaction_details, is_in_state=True, do_not_submit=True)

        # form toggle
        ticks = [field for field in ("is_reverse_charge", "is_export_with_gst") if doc.meta.has_field(field)]
        party_details = doc.as_dict()
        out_of_scope = get_gst_details(
            {**party_details, "is_out_of_scope_of_gst": 1, **dict.fromkeys(ticks, 1)},
            self.doctype,
            doc.company,
        )
        self.assertEqual((out_of_scope.taxes_and_charges, out_of_scope.taxes), ("", []))
        self.assertEqual({field: out_of_scope.get(field) for field in ticks}, dict.fromkeys(ticks, 0))

        in_scope = get_gst_details({**party_details, "is_out_of_scope_of_gst": 0}, self.doctype, doc.company)
        self.assertTrue(in_scope.taxes_and_charges)
        self.assertTrue(in_scope.taxes)

        # GST refused
        doc.is_out_of_scope_of_gst = 1
        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"since the transaction is Out of Scope of GST \(Marked by User\)"),
            doc.save,
        )

        # tick on form
        doc.reload()
        doc.is_out_of_scope_of_gst = 1
        doc.update(get_gst_details(doc.as_dict(), self.doctype, doc.company))
        doc.submit()

        # usual checks ran
        self.assertDocumentEqual(
            {
                "is_out_of_scope_of_gst": 1,
                "out_of_scope_reason": "Marked by User",
                "place_of_supply": "24-Gujarat",
            },
            doc,
        )
        self.assertDocumentEqual(
            {"gst_treatment": "Out of Scope", "taxable_value": 100, "cgst_amount": 0, "sgst_amount": 0},
            doc.items[0],
        )

        if self.doctype == "Sales Invoice":
            self.assertDocumentEqual(
                {"einvoice_status": "Not Applicable", "e_waybill_status": "Not Applicable"}, doc
            )

        if self.doctype == "Purchase Invoice":
            # no ITC
            self.assertDocumentEqual(
                {
                    "itc_classification": "",
                    "ineligibility_reason": "",
                    "is_boe_applicable": 0,
                    "is_isd_applicable": 0,
                    "reconciliation_status": "Not Applicable",
                },
                doc,
            )
            self.assertFalse(doc.itc_claim_period)

        # next document
        next_doc = self._make_next_document(doc)
        next_doc.save()
        self.assertDocumentEqual(
            {"is_out_of_scope_of_gst": 1, "out_of_scope_reason": "Marked by User", "taxes": []}, next_doc
        )
        self.assertDocumentEqual({"gst_treatment": "Out of Scope"}, next_doc.items[0])

        # last tick carries
        if self.doctype not in ("Sales Invoice", "Purchase Invoice"):
            combined = self._make_next_document(
                create_transaction(**self.transaction_details, is_in_state=True)
            )
            combined = self._make_next_document(doc, combined)
            self.assertDocumentEqual(
                {"is_out_of_scope_of_gst": 1, "out_of_scope_reason": "Marked by User", "taxes": []}, combined
            )

        # returns follow original
        if doc.meta.has_field("return_against"):
            for original, tick in (
                (doc, 0),
                (create_transaction(**self.transaction_details, is_in_state=True), 1),
            ):
                return_doc = make_return_doc(self.doctype, original.name)
                return_doc.is_out_of_scope_of_gst = tick
                return_doc.save()
                self.assertEqual(return_doc.is_out_of_scope_of_gst, original.is_out_of_scope_of_gst)

        # save drops ticks
        ticked = create_transaction(
            **self.transaction_details, is_out_of_scope_of_gst=1, **dict.fromkeys(ticks, 1)
        )
        self.assertEqual({field: ticked.get(field) for field in ticks}, dict.fromkeys(ticks, 0))

        # other charges kept
        doc = create_transaction(**self.transaction_details, is_out_of_scope_of_gst=1, do_not_save=True)
        _append_taxes(doc, ("CGST", "SGST"), rate=0)
        charge = {"account_head": "Freight and Forwarding Charges - _TIRC", "cost_center": "Main - _TIRC"}
        doc.append("taxes", {**charge, "charge_type": "Actual", "description": "Freight", "tax_amount": 10})
        doc.append("taxes", {**charge, "charge_type": "On Net Total", "description": "Insurance", "rate": 10})
        doc.submit()

        next_doc = self._make_next_document(doc)
        self.assertEqual(
            [(row.idx, row.description, abs(row.tax_amount)) for row in next_doc.taxes],
            [(1, "Freight", 10), (2, "Insurance", 10)],
        )

        # untick
        draft = create_transaction(
            **self.transaction_details,
            item_code="_Test Non GST Item",
            item_tax_template="Non-GST - _TIRC",
            is_out_of_scope_of_gst=1,
            do_not_submit=True,
        )
        draft.is_out_of_scope_of_gst = 0
        draft.save()
        self.assertDocumentEqual({"is_out_of_scope_of_gst": 0, "out_of_scope_reason": ""}, draft)
        self.assertEqual([item.gst_treatment for item in draft.items], ["Non-GST"])

        # resave in scope
        with change_settings("Accounts Settings", {"add_taxes_from_taxes_and_charges_template": 1}):
            resaved = create_transaction(
                **self.transaction_details, is_out_of_scope_of_gst=1, do_not_submit=True
            )
            resaved.update({"is_out_of_scope_of_gst": 0, "taxes_and_charges": in_scope.taxes_and_charges})
            resaved.save()
            self.assertTrue(resaved.taxes)

    def _make_next_document(self, doc, target_doc=None):
        if doc.doctype in ("Sales Invoice", "Purchase Invoice"):
            return make_return_doc(doc.doctype, doc.name)

        next_doc = {
            "Quotation": make_sales_order_from_quotation,
            "Sales Order": make_delivery_note,
            "Delivery Note": make_sales_invoice,
            "Supplier Quotation": make_purchase_order_from_supplier_quotation,
            "Purchase Order": make_purchase_receipt,
            "Purchase Receipt": make_purchase_invoice,
        }[doc.doctype](doc.name, target_doc)

        next_doc.update(
            {
                "delivery_date": getdate(),
                "schedule_date": getdate(),
                "bill_no": frappe.generate_hash(length=5),
            }
        )
        return next_doc

    def test_out_of_scope_of_gst_set_by_ic(self):
        if self.doctype not in ("Sales Invoice", "Purchase Invoice"):
            return

        party_gstin_field = "billing_address_gstin" if self.is_sales_doctype else "supplier_gstin"
        in_scope = create_transaction(**self.transaction_details, is_in_state=True)

        # opening keeps GST
        opening = create_transaction(
            **self.transaction_details, is_in_state=True, is_opening="Yes", do_not_submit=True
        )
        self.assertDocumentEqual(
            {"is_out_of_scope_of_gst": 1, "out_of_scope_reason": "Opening Entry"}, opening
        )
        self.assertTrue(get_gst_details(opening.as_dict(), self.doctype, opening.company).taxes)

        # and reverse charge
        rcm_opening = create_transaction(
            **self.transaction_details, is_opening="Yes", is_reverse_charge=1, do_not_submit=True
        )
        self.assertEqual(rcm_opening.is_reverse_charge, 1)

        # same GSTIN
        same_gstin = create_transaction(**self.transaction_details, do_not_save=True)
        same_gstin.company_gstin = "24AAQCA8719H1ZC"
        same_gstin.set(party_gstin_field, same_gstin.company_gstin)
        same_gstin.submit()
        self.assertDocumentEqual(
            {"is_out_of_scope_of_gst": 1, "out_of_scope_reason": "Same GSTIN"}, same_gstin
        )

        # GSTINs from address
        own_party = (
            {"customer": "_Test Own GSTIN Customer"}
            if self.is_sales_doctype
            else {"supplier": "_Test Own GSTIN Supplier"}
        )
        own_gstin = create_transaction(**self.transaction_details, **own_party, do_not_submit=True)
        self.assertDocumentEqual(
            {"is_out_of_scope_of_gst": 1, "out_of_scope_reason": "Same GSTIN"}, own_gstin
        )

        # reason on mapping
        source = {"doctype": "Delivery Note" if self.is_sales_doctype else "Purchase Receipt", **own_party}
        invoice = self._make_next_document(create_transaction(**source))
        self.assertDocumentEqual({"is_out_of_scope_of_gst": 1, "out_of_scope_reason": "Same GSTIN"}, invoice)

        # stale IC tick
        stale = {**in_scope.as_dict(), "is_out_of_scope_of_gst": 1, "out_of_scope_reason": "Same GSTIN"}
        self.assertTrue(get_gst_details(stale, self.doctype, in_scope.company).taxes)

        filters = {
            "company": in_scope.company,
            "company_gstin": in_scope.company_gstin,
            "from_date": in_scope.posting_date,
            "to_date": in_scope.posting_date,
        }
        if self.is_sales_doctype:
            rows = GSTR1Query(filters).get_base_query().run(as_dict=True)
            invoices = {row.invoice_no for row in rows}
        else:
            rows = GSTR3BInwardQuery(filters).get_base_purchase_query().run(as_dict=True)
            invoices = {row.voucher_no for row in rows}

        self.assertIn(in_scope.name, invoices)
        self.assertNotIn(same_gstin.name, invoices)

        # after submit
        same_gstin.reload()
        if self.is_sales_doctype:
            same_gstin.customer_address = "_Test Registered Customer-Billing-3"
        else:
            same_gstin.supplier_address = "_Test Registered Supplier-Billing-3"

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"move the document into or out of the scope of GST"),
            same_gstin.save,
        )

        if self.is_sales_doctype:
            # onto same GSTIN
            in_scope.reload()
            in_scope.customer_address = "_Test Same GSTIN Customer-Billing"
            self.assertRaisesRegex(
                frappe.exceptions.ValidationError,
                re.compile(r"move the document into or out of the scope of GST"),
                in_scope.save,
            )

            # still same GSTIN
            same_gstin.reload()
            same_gstin.customer_address = "_Test Same GSTIN Customer-Billing"
            same_gstin.save()
            self.assertEqual(same_gstin.is_out_of_scope_of_gst, 1)

        # patch
        frappe.db.set_value(
            self.doctype, same_gstin.name, {"is_out_of_scope_of_gst": 0, "out_of_scope_reason": ""}
        )
        set_out_of_scope_of_gst.execute()
        self.assertEqual(
            frappe.db.get_value(
                self.doctype, same_gstin.name, ["is_out_of_scope_of_gst", "out_of_scope_reason"]
            ),
            (1, "Same GSTIN"),
        )

        # no longer opening
        opening.is_opening = "No"
        opening.save()
        self.assertDocumentEqual({"is_out_of_scope_of_gst": 0, "out_of_scope_reason": ""}, opening)

    @change_settings(
        "GST Settings",
        {"enable_overseas_transactions": 1, "enable_rcm_for_unregistered_supplier": 1, "rcm_threshold": 0},
    )
    def test_out_of_scope_of_gst_exceptions(self):
        if self.doctype not in ("Sales Invoice", "Purchase Invoice"):
            return

        filters = {"company": "_Test Indian Registered Company", "company_gstin": "24AAQCA8719H1ZC"}

        # item tax templates
        with change_settings("Accounts Settings", {"add_taxes_from_item_tax_template": 1}):
            doc = create_transaction(**self.transaction_details, is_out_of_scope_of_gst=1, do_not_save=True)
            doc.items[0].item_tax_template = "GST 18% - _TIRC"
            doc.save()
            self.assertDocumentEqual({"taxes": []}, doc)

        if self.is_sales_doctype:
            # not an export
            doc = create_transaction(
                **self.transaction_details, customer="_Test Foreign Customer", is_out_of_scope_of_gst=1
            )
            self.assertDocumentEqual(
                {"place_of_supply": "96-Other Countries", "e_waybill_status": "Not Applicable"}, doc
            )
            self.assertDocumentEqual({"gst_treatment": "Out of Scope"}, doc.items[0])

            filters.update(from_date=doc.posting_date, to_date=doc.posting_date)
            rows = GSTR1Query(filters).get_base_query().run(as_dict=True)
            self.assertNotIn(doc.name, {row.invoice_no for row in rows})
            return

        # not an import
        doc = create_transaction(
            **self.transaction_details, supplier="_Test Foreign Supplier", is_out_of_scope_of_gst=1
        )
        self.assertDocumentEqual({"itc_classification": "", "is_boe_applicable": 0}, doc)
        self.assertEqual(doc.items[0].pending_boe_qty, 0)

        # no RCM
        rcm = create_transaction(
            **self.transaction_details, supplier="_Test Unregistered Supplier", is_out_of_scope_of_gst=1
        )
        self.assertDocumentEqual({"is_reverse_charge": 0, "taxes": []}, rcm)

        filters.update(from_date=doc.posting_date, to_date=doc.posting_date)
        rows = GSTR3BInwardQuery(filters).get_base_purchase_query().run(as_dict=True)
        self.assertFalse({doc.name, rcm.name} & {row.voucher_no for row in rows})

    @change_settings(
        "GST Settings",
        {"enable_rcm_for_unregistered_supplier": 1, "rcm_threshold": 5000},
    )
    def test_transaction_with_rcm_to_unregistered_supplier(self):
        if self.is_sales_doctype:
            return

        doc = create_transaction(
            **self.transaction_details,
            supplier="_Test Unregistered Supplier",
            rate=10000,
        )

        self.assertEqual(doc.is_reverse_charge, 1)
        self.assertEqual(doc.total_taxes_and_charges, 0)
        self.assertDocumentEqual(
            {"account_head": "Input Tax CGST - _TIRC", "base_tax_amount": 900},
            doc.taxes[0],
        )

    def test_rcm_transaction_with_returns(self):
        "Make sure RCM is not applied on Sales Return"
        if self.doctype not in [
            "Delivery Note",
            "Sales Invoice",
            "Purchase Receipt",
            "Purchase Invoice",
        ]:
            return

        doc = create_transaction(**self.transaction_details, is_reverse_charge=1, is_in_state_rcm=1)
        return_doc = make_return_doc(self.doctype, doc.name)
        return_doc.save().submit()

        self.assertEqual(return_doc.is_reverse_charge, 1)

    def test_transaction_for_items_with_duplicate_taxes(self):
        # Should not allow same item in invoice with multiple taxes
        doc = create_transaction(**self.transaction_details, do_not_save=True, is_in_state=True)

        append_item(doc, frappe._dict(item_tax_template="GST 28% - _TIRC"))
        doc.taxes[0].dont_recompute_tax = 1

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(Cannot use different Item Tax Templates in different.*)$"),
            doc.insert,
        )

    def test_transaction_for_items_with_different_tax_templates(self):
        doc = create_transaction(**self.transaction_details, do_not_save=True, is_in_state=True)

        append_item(doc, frappe._dict(item_tax_template="GST 12% - _TIRC"))
        doc.insert()

        # Verify that taxes and amounts are set correctly in both items
        self.assertEqual(doc.items[0].cgst_rate, 9)
        self.assertEqual(doc.items[0].sgst_rate, 9)
        self.assertEqual(doc.items[0].cgst_amount, 9)
        self.assertEqual(doc.items[0].sgst_amount, 9)

        self.assertEqual(doc.items[1].cgst_rate, 6)
        self.assertEqual(doc.items[1].sgst_rate, 6)
        self.assertEqual(doc.items[1].cgst_amount, 6)
        self.assertEqual(doc.items[1].sgst_amount, 6)

    def test_place_of_supply_is_set(self):
        doc = create_transaction(**self.transaction_details)

        self.assertTrue(doc.place_of_supply)

    def test_validate_mandatory_company_address(self):
        def unset_company_gstin():
            doc.set("company_address" if self.is_sales_doctype else "billing_address", "")
            doc.company_gstin = ""

        doc = create_transaction(**self.transaction_details, do_not_submit=True)
        unset_company_gstin()

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(.*to ensure Company GSTIN is fetched in the transaction.*)$"),
            doc.save,
        )

        doc.reload()
        unset_company_gstin()
        doc.flags.ignore_mandatory = True
        doc.save()

    def test_address_fields_allow_on_submit(self):
        """Party / GST / POS fields are editable after submit; company address stays locked."""
        meta = frappe.get_meta(self.doctype)

        gst_fields = (
            ("billing_address_gstin", "gst_category")
            if self.is_sales_doctype
            else ("supplier_gstin", "gst_category")
        )
        editable = (*ADDRESS_FIELDS_BY_DOCTYPE.get(self.doctype, ()), *gst_fields, "place_of_supply")

        for fieldname in editable:
            field = meta.get_field(fieldname)
            if field:
                self.assertTrue(
                    field.allow_on_submit,
                    msg=f"{self.doctype}.{fieldname} must have allow_on_submit=1",
                )

        company_address_field = "company_address" if self.is_sales_doctype else "billing_address"
        field = meta.get_field(company_address_field)
        if field:
            self.assertFalse(
                field.allow_on_submit,
                msg=f"{self.doctype}.{company_address_field} must stay locked so company_gstin can't change",
            )

    def test_sync_address_dependent_fields_after_submit(self):
        """Tax-neutral address change is allowed; party GSTIN/category re-sync."""
        doc = create_transaction(**self.transaction_details)

        if self.is_sales_doctype:
            # same state, different party
            address_field = "customer_address"
            gstin_field = "billing_address_gstin"
            new_address = "_Test Registered Customer-Billing-2"
            expected_gstin = "24AANCA4892J1Z8"
            expected_category = "Deemed Export"
        else:
            address_field = "supplier_address"
            gstin_field = "supplier_gstin"
            new_address = "_Test Registered Supplier-Billing-3"
            expected_gstin = "29AAACI1195H2ZH"
            expected_category = "Registered Regular"

        doc.reload()
        self.assertNotEqual(doc.get(address_field), new_address)

        doc.load_doc_before_save()
        doc.set(address_field, new_address)
        sync_address_dependent_fields_after_submit(doc)

        self.assertEqual(doc.get(gstin_field), expected_gstin)
        self.assertEqual(doc.get("gst_category"), expected_category)
        # company GSTIN must never change after submission
        self.assertEqual(doc.company_gstin, doc.get_doc_before_save().company_gstin)

    def test_sync_defaults_gst_category_to_unregistered(self):
        """Re-syncing from an address with no GST Category defaults the party
        category to Unregistered, not blank."""
        doc = create_transaction(**self.transaction_details)

        if self.is_sales_doctype:
            address_field = "customer_address"
            new_address = "_Test Registered Customer-Billing-2"
        else:
            address_field = "supplier_address"
            new_address = "_Test Registered Supplier-Billing-3"

        original_category = frappe.db.get_value("Address", new_address, "gst_category")
        frappe.db.set_value("Address", new_address, "gst_category", "")

        try:
            doc.set(address_field, new_address)
            sync_gst_details_from_address(doc, [address_field])

            self.assertEqual(doc.get("gst_category"), "Unregistered")
        finally:
            frappe.db.set_value("Address", new_address, "gst_category", original_category)

    def test_sync_persists_on_save_after_submit(self):
        """A party-address edit on a submitted doc re-syncs GSTIN/category through
        the before_update_after_submit hook (per-doctype wiring) and persists."""
        doc = create_transaction(**self.transaction_details)

        address_field = "customer_address" if self.is_sales_doctype else "supplier_address"
        gstin_field, category_field = ADDRESS_DEPENDENT_FIELDS[address_field]

        new_address = (
            "_Test Registered Customer-Billing-2"
            if self.is_sales_doctype
            else "_Test Registered Supplier-Billing-3"
        )

        # the synced values must match whatever the new address actually holds
        expected_gstin, expected_category = frappe.db.get_value(
            "Address", new_address, ("gstin", category_field)
        )

        doc.reload()
        self.assertEqual(doc.docstatus, 1)
        doc.set(address_field, new_address)
        doc.save()

        doc.reload()
        self.assertEqual(doc.get(gstin_field), expected_gstin)
        self.assertEqual(doc.get(category_field), expected_category)

    def test_block_tax_changing_address_after_submit(self):
        """Address change to another state is blocked once it turns intra -> inter-state.

        Source state differs by side: sales = company (so POS must follow the address),
        purchase = supplier (re-synced here, so the supplier change alone flips it)."""
        doc = create_transaction(**self.transaction_details, is_in_state=True)
        doc.reload()
        doc.load_doc_before_save()

        if self.is_sales_doctype:
            doc.customer_address = "_Test Registered Customer-Billing-3"  # Karnataka (29)
            doc.place_of_supply = "29-Karnataka"
        else:
            doc.supplier_address = "_Test Registered Supplier-Billing-3"  # Karnataka (29)

        self.assertRaises(
            frappe.exceptions.ValidationError,
            sync_address_dependent_fields_after_submit,
            doc,
        )

    def test_block_pos_change_to_different_state_after_submit(self):
        """POS edit that flips intra <-> inter-state is blocked."""
        doc = create_transaction(**self.transaction_details, is_in_state=True)
        doc.reload()

        # Gujarat company; a different-state POS makes it inter-state
        if doc.place_of_supply == "27-Maharashtra":
            return

        doc.load_doc_before_save()
        doc.place_of_supply = "27-Maharashtra"

        self.assertRaises(
            frappe.exceptions.ValidationError,
            sync_address_dependent_fields_after_submit,
            doc,
        )

    def test_allow_tax_neutral_pos_change_after_submit(self):
        """POS edit between two inter-state values (IGST stays valid) is allowed."""
        if self.doctype not in ADDRESS_FIELDS_BY_DOCTYPE:
            return

        details = dict(self.transaction_details)
        if self.is_sales_doctype:
            # Karnataka customer -> inter-state vs Gujarat company
            details["customer_address"] = "_Test Registered Customer-Billing-3"
            new_pos = "27-Maharashtra"
        else:
            # force an inter-state POS so IGST applies
            details["supplier_address"] = "_Test Registered Supplier-Billing"
            details["place_of_supply"] = "29-Karnataka"
            new_pos = "27-Maharashtra"

        doc = create_transaction(**details, is_out_state=True)
        doc.reload()

        doc.place_of_supply = new_pos
        doc.save()

        doc.reload()
        self.assertEqual(doc.place_of_supply, new_pos)

    def test_block_gst_category_change_after_submit(self):
        """Address change to SEZ (inter-state) is blocked even within the same state."""
        doc = create_transaction(**self.transaction_details, is_in_state=True)
        doc.reload()

        if self.is_sales_doctype:
            # same state but SEZ = inter-state
            address_field = "customer_address"
            new_address = "_Test Registered Customer-Billing-1"
        else:
            address_field = "supplier_address"
            new_address = "_Test Registered Supplier-Billing-2"

        doc.load_doc_before_save()
        doc.set(address_field, new_address)

        self.assertRaises(
            frappe.exceptions.ValidationError,
            sync_address_dependent_fields_after_submit,
            doc,
        )

    def test_block_address_or_pos_change_when_ewaybill_or_irn_exists(self):
        """Once an e-Waybill / IRN exists, any address/POS change is blocked."""
        meta = frappe.get_meta(self.doctype)
        ewb_field = "ewaybill" if meta.has_field("ewaybill") else ("irn" if meta.has_field("irn") else None)
        if not ewb_field:
            return

        doc = create_transaction(**self.transaction_details)
        doc.reload()
        doc.load_doc_before_save()

        # fake an e-Waybill / IRN, then a tax-neutral POS edit
        doc.set(ewb_field, "123456789012" if ewb_field == "ewaybill" else "a" * 64)
        doc.place_of_supply = "27-Maharashtra" if doc.place_of_supply != "27-Maharashtra" else "29-Karnataka"

        self.assertRaises(
            frappe.exceptions.ValidationError,
            sync_address_dependent_fields_after_submit,
            doc,
        )

        # NULL to "" is not an address change
        address_field = "customer_address" if self.is_sales_doctype else "supplier_address"
        doc.reload()
        doc.db_set({ewb_field: "123456789012" if ewb_field == "ewaybill" else "a" * 64, address_field: None})
        doc.set(address_field, "")
        doc.save()
        self.assertEqual(doc.get(address_field), "")

    def test_transporter_details_after_submit(self):
        """Transporter details stay editable after submit, until an e-Waybill is generated."""
        if self.doctype not in E_WAYBILL_FIELDS:
            return

        doc = create_transaction(**self.transaction_details)
        self.assertFalse(doc.ewaybill)

        # editable as long as no e-Waybill is generated
        doc.update(TRANSPORTER_DETAILS)
        doc.save()

        doc.reload()
        for fieldname, value in TRANSPORTER_DETAILS.items():
            self.assertEqual(
                doc.get(fieldname),
                getdate(value) if fieldname == "lr_date" else value,
                msg=f"{self.doctype}.{fieldname} must be editable after submit",
            )

        # transporter_name follows transporter, even though it isn't set explicitly
        self.assertEqual(doc.transporter_name, TRANSPORTER_DETAILS["transporter"])

        # validate isn't run after submit, and hence validated by the guard
        doc.gst_transporter_id = "05AAACG2140A1Z"
        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            "GST Transporter ID.*must have 15 characters",
            doc.save,
        )

        doc.reload()
        mark_e_waybill_as_generated(
            doc.doctype,
            doc.name,
            values={
                "ewaybill": "351002721233",
                "e_waybill_date": str(now_datetime()),
                "valid_upto": str(add_to_date(now_datetime(), days=1)),
            },
        )

        # locked once the e-Waybill is generated
        doc.reload()
        doc.vehicle_no = "GJ01AA5678"
        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            "Cannot change transporter details after the e-Waybill",
            doc.save,
        )

        # the Supplier's empty ID, fetched over a stored NULL, is not a change
        frappe.db.set_value("Supplier", doc.transporter, "gst_transporter_id", "")
        doc.reload()
        doc.db_set("gst_transporter_id", None)
        doc.driver_name = "Test Driver"
        doc.save()
        self.assertEqual(frappe.db.get_value(doc.doctype, doc.name, "driver_name"), "Test Driver")
        self.assertEqual(doc.gst_transporter_id, "")

        mark_e_waybill_as_cancelled(
            doc.doctype,
            doc.name,
            values={
                "reason": "Data Entry Mistake",
                "remark": "Manually Cancelled",
                "cancelled_on": str(now_datetime()),
            },
        )

        # editable again, as the e-Waybill is cancelled
        doc.reload()
        doc.vehicle_no = "GJ01AA5678"
        doc.save()

        doc.reload()
        self.assertEqual(doc.vehicle_no, "GJ01AA5678")

    def test_validate_mandatory_gst_category(self):
        doc = create_transaction(**self.transaction_details, do_not_submit=True)

        if self.is_sales_doctype:
            address = doc.customer_address
            doc.customer_address = ""
        else:
            address = doc.supplier_address
            doc.supplier_address = ""

        frappe.db.set_value("Address", address, "gst_category", "")
        gst_category = doc.gst_category
        doc.gst_category = ""

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(.*is a mandatory field for GST Transactions.*)$"),
            doc.save,
        )

        frappe.db.set_value("Address", address, "gst_category", gst_category)

    @change_settings("GST Settings", {"enable_overseas_transactions": 0})
    def test_validate_overseas_gst_category(self):
        # GST Setting is disabled by default.

        if self.is_sales_doctype:
            self.transaction_details.customer_address = "_Test Registered Customer-Billing-1"
        else:
            self.transaction_details.supplier_address = "_Test Registered Supplier-Billing-1"

        doc = create_transaction(**self.transaction_details, do_not_save=True)
        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(GST Category cannot be set to.*)$"),
            doc.insert,
        )

    def test_missing_hsn_code(self):
        if not self.is_sales_doctype:
            return

        # GST Setting is enabled by default.

        # create item
        item_without_hsn = frappe.new_doc("Item")
        item_without_hsn.update(
            {
                "description": "_Test Item Without HSN",
                "is_stock_item": 1,
                "item_code": "_Test Item Without HSN",
                "item_name": "_Test Item Without HSN",
                "valuation_rate": 100,
                "is_sales_item": 0,
            },
        )
        item_without_hsn.insert()
        item_without_hsn.db_set("is_sales_item", 1)

        # create transaction
        doc = create_transaction(
            **self.transaction_details,
            item_code="_Test Item Without HSN",
            do_not_submit=True,
        )

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(HSN/SAC must exist and should be 6 or 8 digits long for.*)$"),
            doc.submit,
        )

    def test_invalid_hsn_digits(self):
        if not self.is_sales_doctype:
            return

        # default GST Setting is 6 digits.
        doc = create_transaction(**self.transaction_details, do_not_submit=True)

        doc.items[0].gst_hsn_code = "12345"
        doc.save()
        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(HSN/SAC must exist and should be 6 or 8 digits long for.*)$"),
            doc.submit,
        )

    @change_settings("GST Settings", {"validate_hsn_code": 1, "min_hsn_digits": 8})
    def test_invalid_hsn_digits_with_8_digit_setting(self):
        if not self.is_sales_doctype:
            return

        doc = create_transaction(**self.transaction_details, do_not_submit=True)
        doc.items[0].gst_hsn_code = "100000"
        doc.save()
        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(HSN/SAC must exist and should be 8 digits long for.*)$"),
            doc.submit,
        )

        doc.reload()
        doc.items[0].gst_hsn_code = "10000000"
        doc.submit()

    def test_reverse_charge_transaction(self):
        if self.is_sales_doctype:
            return

        doc = create_transaction(
            **self.transaction_details,
            supplier="_Test Unregistered Supplier",
            is_reverse_charge=1,
            is_in_state_rcm=True,
            do_not_submit=True,
        )

        doc.taxes[0].rate = 18

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(Booked reverse charge is not equal to.*)$"),
            doc.save,
        )

    def test_validate_gst_category_unregistered(self):
        doc = create_transaction(**self.transaction_details, do_not_submit=True)

        if self.is_sales_doctype:
            address = doc.customer_address
        else:
            address = doc.supplier_address

        frappe.db.set_value("Address", address, "gst_category", "Unregistered")
        doc.gst_category = "Unregistered"

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(GST Category cannot be Unregistered.*)$"),
            doc.save,
        )

        frappe.db.set_value("Address", address, "gst_category", "Registered Regular")

    def test_gst_category_with_invalid_regex(self):
        doc = create_transaction(**self.transaction_details, do_not_submit=True)

        if self.is_sales_doctype:
            address = doc.customer_address
        else:
            address = doc.supplier_address

        frappe.db.set_value("Address", address, "gst_category", "UIN Holders")
        doc.gst_category = "UIN Holders"

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(The GSTIN you've entered doesn't match.*)$"),
            doc.save,
        )

        frappe.db.set_value("Address", address, "gst_category", "Registered Regular")

    def test_gst_category_without_gstin(self):
        doc = create_transaction(**self.transaction_details, do_not_submit=True)

        if self.is_sales_doctype:
            address = doc.customer_address
            gstin = doc.billing_address_gstin
        else:
            address = doc.supplier_address
            gstin = doc.supplier_gstin

        frappe.db.set_value("Address", address, "gstin", "")

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(GST Category should be one of.*)$"),
            doc.save,
        )

        frappe.db.set_value("Address", address, "gstin", gstin)

    def test_ecommerce_gstin(self):
        doc = create_transaction(**self.transaction_details, do_not_submit=True)
        doc.ecommerce_gstin = "123456789012@ab"

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(
                r"^(Invalid E-commerce GSTIN! The check digit validation has failed. Please ensure you've typed the E-commerce GSTIN correctly.*)$"
            ),
            doc.save,
        )

    def test_gst_tax_invoice_print(self):
        if self.doctype != "Sales Invoice":
            return

        # breakup table
        doc = create_transaction(**self.transaction_details)
        self.assertIsNone(frappe.get_doc(doc.doctype, doc.name).as_dict().get("gst_breakup_table"))

        run_onload(doc)
        gst_breakup_table = doc.get_onload()["ic_virtual_fields"]["gst_breakup_table"]
        html = frappe.get_print(doc.doctype, doc.name, print_format="GST Tax Invoice", doc=doc)

        self.assertIn(gst_breakup_table, html)

        # no logo, blank UPI ID
        company = frappe.get_doc("Company", doc.company)
        company.company_logo = None
        company.append("bank_details_for_printing", {"print_label": "UPI ID"})
        company.save()

        html = frappe.get_print(doc.doctype, doc.name, print_format="GST Tax Invoice", doc=doc)

        self.assertNotIn('src="None"', html)
        self.assertNotIn('class="payment_qr"', html)

        # logo and UPI ID set
        company.company_logo = "/assets/india_compliance/images/india-compliance.svg"
        company.bank_details_for_printing[0].print_value = "test@upi"
        company.save()

        html = frappe.get_print(doc.doctype, doc.name, print_format="GST Tax Invoice", doc=doc)

        self.assertIn(f'src="{company.company_logo}"', html)
        self.assertIn('class="payment_qr"', html)

        company.company_logo = None
        company.bank_details_for_printing = []
        company.save()

    def test_ecommerce_supply_type_virtual_field(self):
        if self.doctype != "Sales Invoice":
            return

        doc = create_transaction(
            **self.transaction_details, ecommerce_gstin="29AABCF8078M1C8", do_not_submit=True
        )
        run_onload(doc)
        self.assertEqual(
            doc.get_onload()["ic_virtual_fields"]["ecommerce_supply_type"],
            "Liable to collect tax u/s 52(TCS)",
        )

        doc.is_reverse_charge = 1
        run_onload(doc)
        self.assertEqual(
            doc.get_onload()["ic_virtual_fields"]["ecommerce_supply_type"], "Liable to pay tax u/s 9(5)"
        )

    def test_taxable_value_with_charges(self):
        if self.doctype not in DOCTYPES_WITH_GST_DETAIL:
            return

        doc = create_transaction(**self.transaction_details, do_not_save=True)

        # Adding charges
        doc.append(
            "taxes",
            {
                "charge_type": "Actual",
                "account_head": "Freight and Forwarding Charges - _TIRC",
                "description": "Freight",
                "tax_amount": 20,
                "cost_center": "Main - _TIRC",
            },
        )

        # Adding taxes
        _append_taxes(doc, ("CGST", "SGST"), charge_type="On Previous Row Total", row_id=1)
        doc.insert()

        self.assertDocumentEqual({"taxable_value": 120}, doc.items[0])  # 100 + 20

        with change_settings("System Settings", THREE_DECIMAL_NUMBER_FORMAT):
            doc = create_transaction(**self.transaction_details, do_not_save=True)
            append_item(doc)
            append_item(doc)
            doc.append(
                "taxes",
                {
                    "charge_type": "Actual",
                    "account_head": "Freight and Forwarding Charges - _TIRC",
                    "description": "Freight",
                    "tax_amount": 10,
                    "cost_center": "Main - _TIRC",
                },
            )
            _append_taxes(doc, ("CGST", "SGST"), charge_type="On Previous Row Total", row_id=1)
            doc.insert()

        self.assertEqual([flt(item.taxable_value, 3) for item in doc.items], [103.33, 103.33, 103.34])

    def test_taxable_value_with_charges_after_tax(self):
        if self.doctype not in DOCTYPES_WITH_GST_DETAIL:
            return

        for item_code in ("_Test Trading Goods 1", "_Test Nil Rated Item"):
            with self.subTest(item_code=item_code):
                doc = create_transaction(
                    **self.transaction_details, item_code=item_code, is_in_state=True, do_not_save=True
                )

                # Adding charges
                doc.append(
                    "taxes",
                    {
                        "charge_type": "Actual",
                        "account_head": "Freight and Forwarding Charges - _TIRC",
                        "description": "Freight",
                        "tax_amount": 20,
                        "cost_center": "Main - _TIRC",
                    },
                )
                doc.insert()
                self.assertDocumentEqual({"taxable_value": 100}, doc.items[0])

    def test_credit_note_without_quantity(self):
        if self.doctype != "Sales Invoice":
            return

        doc = create_transaction(**self.transaction_details, is_return=True, do_not_save=True)
        append_item(doc)

        for item in doc.items:
            item.qty = 0
            item.rate = 0
            item.price_list_rate = 0
            item.allow_zero_valuation_rate = 1

        # Adding charges
        doc.append(
            "taxes",
            {
                "charge_type": "Actual",
                "account_head": "Freight and Forwarding Charges - _TIRC",
                "description": "Freight",
                "tax_amount": 20,
                "cost_center": "Main - _TIRC",
            },
        )

        # Adding taxes
        _append_taxes(doc, ("CGST", "SGST"), charge_type="On Previous Row Total", row_id=1)
        doc.insert()

        # Ensure correct taxable_value and gst details
        for item in doc.items:
            self.assertDocumentEqual({"taxable_value": 10, "cgst_amount": 0.9, "sgst_amount": 0.9}, item)

    def test_taxable_value_with_charges_before_and_after_tax(self):
        if self.doctype not in DOCTYPES_WITH_GST_DETAIL:
            return

        for item_code, gst_amount in (("_Test Nil Rated Item", 0), ("_Test Trading Goods 1", 10.8)):
            with self.subTest(item_code=item_code):
                doc = create_transaction(**self.transaction_details, item_code=item_code, do_not_save=True)

                doc.append(
                    "taxes",
                    {
                        "charge_type": "Actual",
                        "account_head": "Freight and Forwarding Charges - _TIRC",
                        "description": "Freight",
                        "tax_amount": 20,
                        "cost_center": "Main - _TIRC",
                    },
                )

                _append_taxes(doc, ("CGST", "SGST"), charge_type="On Previous Row Total", row_id=1)

                # not a Tax Withholding Account: only its position below GST keeps it out
                doc.append(
                    "taxes",
                    {
                        "charge_type": "On Previous Row Total",
                        "row_id": 3,
                        "account_head": create_tax_accounts("TCS Payable").name,
                        "description": "TCS",
                        "rate": 1,
                        "cost_center": "Main - _TIRC",
                    },
                )
                doc.insert()

                self.assertDocumentEqual(
                    {"taxable_value": 120, "cgst_amount": gst_amount, "sgst_amount": gst_amount},
                    doc.items[0],
                )

    def test_validate_place_of_supply(self):
        doc = create_transaction(**self.transaction_details, do_not_save=True)
        # Address is required to avoid auto update of place of supply and taxes

        if self.is_sales_doctype:
            doc.customer_address = "_Test Registered Customer-Billing"
        else:
            doc.supplier_address = "_Test Registered Supplier-Billing"
        doc.place_of_supply = "96-Others"

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(.*not a valid Place of Supply.*)$"),
            doc.save,
        )

    #######################################################################################
    #            Validate GST Accounts                                                    #
    #######################################################################################
    def test_validate_same_company_and_party_gstin(self):
        doc = create_transaction(**self.transaction_details, is_in_state=True, do_not_save=True)

        party_gstin_field = "billing_address_gstin" if self.is_sales_doctype else "supplier_gstin"

        doc.company_gstin = "24AAQCA8719H1ZC"
        doc.set(party_gstin_field, doc.company_gstin)

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(.* Company GSTIN and Party GSTIN are same)$"),
            doc.insert,
        )

    def test_export_without_payment_of_gst(self):
        if not self.is_sales_doctype:
            return

        frappe.db.set_single_value("GST Settings", "enable_overseas_transactions", 1)
        # default is_export_with_gst is 0
        doc = create_transaction(
            **self.transaction_details,
            customer_address="_Test Registered Customer-Billing-1",
            is_out_state=1,
            do_not_save=True,
        )

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(.*since export is without.*)$"),
            doc.insert,
        )
        frappe.db.set_single_value("GST Settings", "enable_overseas_transactions", 0)

    def test_reverse_charge_for_sales_transaction(self):
        if not self.is_sales_doctype:
            return

        frappe.db.set_single_value("GST Settings", "enable_reverse_charge_in_sales", 1)
        doc = create_transaction(
            **self.transaction_details,
            is_in_state_rcm=True,
            do_not_save=True,
        )

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(Cannot use Reverse Charge Account.*)$"),
            doc.insert,
        )

        frappe.db.set_single_value("GST Settings", "enable_reverse_charge_in_sales", 0)

    def test_purchase_from_composition_dealer(self):
        if self.is_sales_doctype:
            return

        doc = create_transaction(
            **self.transaction_details,
            supplier="_Test Registered Composition Supplier",
            is_out_state=True,
            do_not_save=True,
        )

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(.*registered under Composition Scheme.*)$"),
            doc.insert,
        )

    def test_purchase_with_reverse_charge_account(self):
        if self.is_sales_doctype:
            return

        doc = create_transaction(
            **self.transaction_details,
            supplier="_Test Registered Supplier",
            is_in_state_rcm=True,
            do_not_save=True,
        )

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(Cannot use Reverse Charge Account.*)$"),
            doc.insert,
        )

    def test_purchase_from_unregistered_supplier(self):
        if self.is_sales_doctype:
            return

        doc = create_transaction(
            **self.transaction_details,
            supplier="_Test Unregistered Supplier",
            is_in_state=True,
            do_not_save=True,
        )

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(.*purchase is from a Supplier without GSTIN.*)$"),
            doc.insert,
        )

    def test_non_gst_transaction_with_gst_accounts(self):
        doc = create_transaction(
            **self.transaction_details,
            item_code="_Test Non GST Item",
            is_in_state=True,
            do_not_save=True,
        )
        doc.set("taxes", [])
        _append_taxes(doc, ["CGST", "SGST"], charge_type="Actual", tax_amount=9)

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(Row #\d+: Cannot charge GST for Non GST Items)$"),
            doc.insert,
        )

    @change_settings("GST Settings", {"enable_overseas_transactions": 1})
    def test_purchase_from_oidar_supplier(self):
        if self.is_sales_doctype:
            return

        def _oidar_purchase(**kwargs):
            details = self.transaction_details.copy()
            if self.doctype == "Purchase Invoice":
                details["bill_no"] = frappe.generate_hash(length=5)

            return create_transaction(
                **details,
                supplier="_Test OIDAR Supplier",
                item_code="_Test Service Item",
                **kwargs,
            )

        doc = _oidar_purchase(is_out_state=True)
        self.assertEqual(doc.gst_category, "Overseas")
        self.assertEqual(doc.supplier_gstin, "9917SGP29001OST")
        self.assertTrue(doc.taxes)

        doc = _oidar_purchase(is_out_state_rcm=True, is_reverse_charge=1)
        self.assertEqual(doc.gst_category, "Overseas")
        self.assertEqual(doc.supplier_gstin, "9917SGP29001OST")
        self.assertTrue(doc.taxes)

    @change_settings("GST Settings", {"enable_overseas_transactions": 1})
    def test_sales_to_oidar_is_blocked(self):
        if not self.is_sales_doctype:
            return

        details = self.transaction_details.copy()
        details["customer"] = "_Test OIDAR Customer"
        if self.doctype == "Quotation":
            details["party_name"] = "_Test OIDAR Customer"

        doc = create_transaction(**details, item_code="_Test Service Item", do_not_save=True)

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(.*Non-Resident Online Services Provider.*)$"),
            doc.insert,
        )

    @change_settings("GST Settings", {"enable_overseas_transactions": 1})
    def test_sales_to_oidar_is_blocked_after_submit(self):
        if self.doctype != "Sales Invoice":
            return

        doc = create_sales_invoice(
            customer="_Test Registered Customer",
            shipping_address_name="_Test Registered Customer-Billing",
            item_code="_Test Service Item",
            is_in_state=True,
        )
        self.assertEqual(doc.docstatus, 1)

        doc.customer_address = "_Test OIDAR Customer-Billing"

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(.*Non-Resident Online Services Provider.*)$"),
            doc.save,
        )

    def test_invalid_charge_type_as_actual(self):
        doc = create_transaction(**self.transaction_details, do_not_save=True)
        _append_taxes(doc, ["CGST", "SGST"], charge_type="Actual", tax_amount=9)

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(.*Charge Type is set to Actual. However, this would not compute item taxes.*)$"),
            doc.save,
        )

    def test_invalid_item_wise_tax_details(self):
        doc = create_transaction(**self.transaction_details, do_not_save=True)
        _append_taxes(
            doc,
            ["CGST", "SGST"],
            charge_type="Actual",
            tax_amount=9,
            item_wise_tax_detail=json.dumps({"_Test Trading Goods 1": [9, -9]}),
            dont_recompute_tax=1,
        )

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(.*Charge Type is set to Actual. However, Tax Amount.*)$"),
            doc.save,
        )

    def test_invalid_charge_type_for_cess_non_advol(self):
        doc = create_transaction(**self.transaction_details, do_not_save=True)
        _append_taxes(doc, ["CGST", "SGST"], charge_type="On Item Quantity")

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(.*as it is not a Cess Non Advol Account.*)$"),
            doc.save,
        )

        doc = create_transaction(**self.transaction_details, do_not_save=True)
        _append_taxes(doc, ["CGST", "SGST", "Cess Non Advol"])

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(.*as it is a Cess Non Advol Account.*)$"),
            doc.save,
        )

    def test_gst_details_set_correctly(self):
        doc = create_transaction(**self.transaction_details, rate=200, is_in_state=True, do_not_save=True)
        _append_taxes(doc, "Cess Non Advol", charge_type="On Item Quantity", rate=20)
        doc.insert()
        self.assertDocumentEqual(
            {
                "gst_treatment": "Taxable",
                "igst_rate": 0,
                "cgst_rate": 9,
                "sgst_rate": 9,
                "cess_non_advol_rate": 20,
                "igst_amount": 0,
                "cgst_amount": 18,
                "sgst_amount": 18,
                "cess_non_advol_amount": 20,
            },
            doc.items[0],
        )
        append_item(doc, frappe._dict(rate=300))
        doc.save()

        # test same item multiple times
        self.assertDocumentEqual(
            {
                "gst_treatment": "Taxable",
                "igst_rate": 0,
                "cgst_rate": 9,
                "sgst_rate": 9,
                "cess_non_advol_rate": 20,
                "igst_amount": 0,
                "cgst_amount": 27,
                "sgst_amount": 27,
                "cess_non_advol_amount": 20,
            },
            doc.items[1],
        )

        # test non gst treatment
        doc = create_transaction(**self.transaction_details, item_code="_Test Non GST Item")
        self.assertDocumentEqual(
            {"gst_treatment": "Non-GST"},
            doc.items[0],
        )

    def test_invalid_item_gst_details(self):
        doc = create_transaction(**self.transaction_details, rate=200, is_out_state=True, do_not_save=True)
        # Address is required to avoid auto update of place of supply and taxes
        if self.is_sales_doctype:
            doc.customer_address = "_Test Registered Customer-Billing"
        else:
            doc.supplier_address = "_Test Registered Supplier-Billing"
        row = frappe.copy_doc(doc.taxes[0])
        doc.append("taxes", row)
        doc.place_of_supply = "27-Maharashtra"
        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(.*GST amounts do not match the calculated values.*)$"),
            doc.insert,
        )

    def test_rounding_gst_details(self):
        doc = create_transaction(**self.transaction_details, rate=62.51, is_in_state=True, do_not_save=True)
        append_item(doc, frappe._dict(item_code="_Test Nil Rated Item"))
        doc.save().submit()

        self.assertDocumentEqual({"taxable_value": 62.51, "cgst_amount": 5.63}, doc.items[0])

        with change_settings("System Settings", THREE_DECIMAL_NUMBER_FORMAT):
            doc = create_transaction(
                **self.transaction_details, rate=10.01, is_in_state=True, do_not_save=True
            )
            append_item(doc, frappe._dict(rate=10.01))
            append_item(doc, frappe._dict(rate=10.01))
            doc.save()

        self.assertEqual([item.cgst_amount for item in doc.items], [0.9, 0.9, 0.9])

    def test_rounding_gst_details_across_many_items(self):
        """
        Rounding loss of each item must be diffused across items. It used to accumulate
        into the last item, which then failed validation once it crossed
        ALLOWED_TAX_DIFFERENCE.
        """
        if self.doctype not in DOCTYPES_WITH_GST_DETAIL:
            return

        doc = create_transaction(**self.transaction_details, rate=12.345, is_in_state=True, do_not_save=True)
        for _ in range(249):
            append_item(doc, frappe._dict(rate=12.345))

        doc.save().reload()

        precision = doc.items[0].precision("cgst_amount")
        allowed_difference = 10**-precision

        for tax_row in doc.taxes:
            tax_type = tax_row.gst_tax_type
            item_wise_amount = 0

            for item in doc.items:
                tax_amount = item.get(f"{tax_type}_amount")
                item_wise_amount += tax_amount

                # no item is off by more than a single unit of precision
                expected_amount = item.get(f"{tax_type}_rate") * item.taxable_value / 100
                self.assertLessEqual(flt(abs(tax_amount - expected_amount), precision), allowed_difference)

            # item wise amounts still add up to the tax row
            self.assertEqual(
                flt(item_wise_amount, precision),
                flt(tax_row.base_tax_amount_after_discount_amount, precision),
            )

    @change_settings("GST Settings", {"round_off_gst_values": 1})
    def test_item_gst_details_tie_to_rounded_tax_row(self):
        """
        With round_off_gst_values the tax row is rounded to whole rupees, so it no longer
        matches rate x taxable value. Item wise amounts must still add up to it.
        """
        if self.doctype not in DOCTYPES_WITH_GST_DETAIL:
            return

        doc = create_transaction(**self.transaction_details, rate=12.345, is_in_state=True, do_not_save=True)
        for _ in range(249):
            append_item(doc, frappe._dict(rate=12.345))

        doc.save().reload()

        for tax_row in doc.taxes:
            if not tax_row.gst_tax_type:
                continue

            # rounding must actually be in effect, else this proves nothing
            tax_amount = tax_row.base_tax_amount_after_discount_amount
            self.assertEqual(tax_amount, flt(tax_amount, 0))

            item_wise_amount = sum(item.get(f"{tax_row.gst_tax_type}_amount") for item in doc.items)
            self.assertEqual(
                flt(item_wise_amount, 2),
                flt(tax_row.base_tax_amount_after_discount_amount, 2),
            )

    @change_settings("GST Settings", {"enable_overseas_transactions": 1})
    def test_import_service_purchase_transaction_are_taxable(self):
        if self.is_sales_doctype:
            return

        doc = create_transaction(
            **self.transaction_details,
            supplier="_Test Foreign Supplier",
            item_code="_Test Service Item",
            do_not_submit=True,
        )

        self.assertEqual(doc.items[0].gst_treatment, "Taxable")
        if self.doctype == "Purchase Invoice":
            self.assertEqual(doc.itc_classification, "Import Of Service")

    @change_settings("GST Settings", {"enable_overseas_transactions": 1})
    def test_import_purchase_transaction_with_non_gst_charge_is_taxable(self):
        if self.is_sales_doctype:
            return

        doc = create_transaction(
            **self.transaction_details,
            supplier="_Test Foreign Supplier",
            item_code="_Test Trading Goods 1",
            do_not_save=True,
        )
        doc.append(
            "taxes",
            {
                "charge_type": "Actual",
                "account_head": "Expenses Included In Valuation - _TIRC",
                "description": "Freight",
                "tax_amount": 100,
                "cost_center": "Main - _TIRC",
            },
        )
        doc.save()

        self.assertEqual(doc.items[0].gst_treatment, "Taxable")

    def test_regular_purchase_without_gst_taxes_is_nil_rated(self):
        if self.is_sales_doctype:
            return

        doc = create_transaction(
            **self.transaction_details,
            supplier="_Test Registered Supplier",
            do_not_submit=True,
        )

        self.assertEqual(doc.items[0].gst_treatment, "Nil-Rated")

    @change_settings("GST Settings", {"enable_overseas_transactions": 1})
    def test_gst_treatment_for_exports(self):
        if not self.is_sales_doctype:
            return

        doc = create_transaction(
            **self.transaction_details,
            is_in_state=True,
        )
        self.assertEqual(doc.items[0].gst_treatment, "Taxable")

        # Update Customer after it's already set
        doc_details = {
            **self.transaction_details,
            "customer": "_Test Foreign Customer",
            "party_name": "_Test Foreign Customer",
        }
        doc = create_transaction(**doc_details, do_not_submit=True)
        self.assertEqual(doc.items[0].gst_treatment, "Zero-Rated")

        party_field = "party_name" if self.doctype == "Quotation" else "customer"

        customer = "_Test Registered Customer"
        doc.update(
            {
                party_field: customer,
                **_get_party_details(
                    party=customer,
                    company=doc.company,
                    posting_date=today(),
                    doctype=doc.doctype,
                ),
            }
        )
        doc.selling_price_list = "Standard Selling"
        doc.save()
        self.assertEqual(doc.items[0].gst_treatment, "Taxable")

    @change_settings("GST Settings", {"enable_overseas_transactions": 1})
    def test_place_of_supply_for_exports(self):
        if not self.is_sales_doctype:
            return

        doc_details = {
            **self.transaction_details,
            "customer": "_Test Foreign Customer-1",
            "party_name": "_Test Foreign Customer-1",
            "customer_address": "_Test Foreign Customer-1-Billing",
            "shipping_address_name": "_Test Foreign Customer-1-Shipping",
        }

        doc = create_transaction(**doc_details, is_in_state=True)

        # Place of Supply as Gujarat for Shipping Address in Gujarat
        self.assertEqual(doc.gst_category, "Overseas")
        self.assertEqual(doc.place_of_supply, "24-Gujarat")

    def test_other_countries_place_of_supply_requires_overseas(self):
        if not self.is_sales_doctype:
            return

        for customer, customer_address in (
            ("_Test Unregistered Customer", None),
            ("_Test Registered Customer", "_Test Registered Customer-Billing"),
        ):
            doc = create_transaction(
                **{
                    **self.transaction_details,
                    "customer": customer,
                    "party_name": customer,
                },
                customer_address=customer_address,
                place_of_supply="96-Other Countries",
                is_out_state=True,
                do_not_save=True,
            )

            self.assertRaisesRegex(
                frappe.exceptions.ValidationError,
                re.compile(r"^(Place of Supply .*96-Other Countries.* is only allowed for GST Category .*)$"),
                doc.save,
            )

    def test_purchase_with_different_place_of_supply(self):
        if self.is_sales_doctype:
            return

        doc = create_transaction(
            **self.transaction_details,
            is_out_state=True,
            do_not_save=True,
        )
        doc.supplier_address = "_Test Registered Supplier-Billing"

        doc.place_of_supply = "27-Maharashtra"
        doc.save()

        # place of supply shouldn't get overwritten
        self.assertEqual(doc.place_of_supply, "27-Maharashtra")

        # IGST should get applied
        self.assertIn("IGST", doc.taxes[-1].description)

    def test_invalid_gst_account_type(self):
        doc = create_transaction(**self.transaction_details, do_not_save=True)
        doc.append(
            "taxes",
            {
                "charge_type": "On Net Total",
                "account_head": (f"{'Input' if self.is_sales_doctype else 'Output'} Tax IGST - _TIRC"),
                "description": "IGST",
                "rate": 18,
                "cost_center": "Main - _TIRC",
            },
        )

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(.*not a valid GST account.*)$"),
            doc.insert,
        )

    def test_invalid_gst_account_outstate(self):
        doc = create_transaction(**self.transaction_details, is_out_state=True, do_not_save=True)

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(.*Cannot charge IGST for intra-state.*)$"),
            doc.insert,
        )

    def test_invalid_gst_account_instate(self):
        if self.is_sales_doctype:
            self.transaction_details.customer = self.transaction_details.party_name = (
                "_Test Registered Composition Customer"
            )
        else:
            self.transaction_details.supplier = "_Test Registered InterState Supplier"

        doc = create_transaction(**self.transaction_details, is_in_state=True, do_not_save=True)

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(.*Cannot charge CGST/SGST for inter-state.*)$"),
            doc.insert,
        )

    def test_invalid_charge_type_in_taxes(self):
        doc = create_transaction(**self.transaction_details, do_not_save=True)

        # Adding charges
        doc.append(
            "taxes",
            {
                "charge_type": "Actual",
                "account_head": "Freight and Forwarding Charges - _TIRC",
                "description": "Freight",
                "tax_amount": 20,
                "cost_center": "Main - _TIRC",
            },
        )

        # Adding taxes
        _append_taxes(doc, ("CGST", "SGST"), charge_type="On Previous Row Amount", row_id=1)

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(.*Charge Type cannot be.*)$"),
            doc.insert,
        )

    def test_invalid_intra_state_supply(self):
        doc = create_transaction(**self.transaction_details, do_not_save=True)

        # Adding CGST Account only
        _append_taxes(doc, "CGST")

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(Cannot use only one .* intra-state supplies)$"),
            doc.insert,
        )

    def test_invalid_row_id_for_taxes(self):
        doc = create_transaction(**self.transaction_details, do_not_save=True)

        # Adding charges
        doc.append(
            "taxes",
            {
                "charge_type": "Actual",
                "account_head": "Freight and Forwarding Charges - _TIRC",
                "description": "Freight",
                "tax_amount": 20,
                "cost_center": "Main - _TIRC",
            },
        )

        # Adding taxes
        _append_taxes(doc, "CGST", charge_type="On Previous Row Total", row_id=1)
        _append_taxes(doc, "SGST", charge_type="On Previous Row Total", row_id=2)

        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(.*Only one row can be selected as a Reference Row.*)$"),
            doc.insert,
        )

    def test_onload_for_non_gst_document(self):
        """
        For gst_breakup we are checking for "ignore_gst_validations".
        It should return silently for invalid docs.
        """
        doc = create_transaction(**self.transaction_details, do_not_save=True)

        append_item(doc, frappe._dict(item_tax_template="GST 28% - _TIRC"))

        doc.flags.update(
            ignore_mandatory=True,
            ignore_validate=True,
        )

        doc.save()
        doc.run_method("onload")

        print_settings = frappe.get_single("Print Settings").as_dict()
        doc.run_method("before_print", print_settings)

    def test_invalid_item_tax_template(self):
        frappe.clear_messages()
        item_tax_template = frappe.get_doc("Item Tax Template", "GST 28% - _TIRC")
        tax_accounts = item_tax_template.get("taxes")

        # Invalidate item tax template
        item_tax_template.taxes = [tax_accounts[0]]
        item_tax_template.save()

        create_transaction(
            **self.transaction_details,
            is_in_state=True,
            item_tax_template="GST 28% - _TIRC",
            do_not_submit=True,
        )

        for message in frappe.message_log:
            if "is missing in Item Tax Template" in message.get("message"):
                break

        else:
            self.fail("Item Tax Template validation message not found")

        # Restore item tax template
        item_tax_template.taxes = tax_accounts
        item_tax_template.save()

    def test_valid_item_tax_template(self):
        frappe.clear_messages()

        create_transaction(
            **self.transaction_details,
            is_in_state=True,
            item_tax_template="GST 12% - _TIRC",
            do_not_submit=True,
        )

        for message in frappe.message_log:
            if "is missing in Item Tax Template" in message.get("message"):
                self.fail("Item Tax Template validation message found")

    @change_settings("GST Settings", {"enable_overseas_transactions": 1})
    def test_validate_gst_refund_accounts(self):
        doc = create_refund_transaction()

        doc.taxes[1].rate = -9
        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(.*Total GST amount should be equal to Refund amount.*)$"),
            doc.save,
        )

        doc.reload()
        doc.taxes[1].rate = 18
        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(.*Tax amount should be negative for GST Account.*)$"),
            doc.save,
        )

    @change_settings("GST Settings", {"enable_overseas_transactions": 1})
    def test_validate_gst_refund_accounts_with_none_tax_amount(self):
        """
        Tax rows with None `base_tax_amount_after_discount_amount`
        must not crash refund-accounts validation.
        """
        doc = create_refund_transaction()
        for tax in doc.taxes:
            tax.base_tax_amount_after_discount_amount = None

        validate_gst_refund_accounts(doc)

    @change_settings("GST Settings", {"enable_overseas_transactions": 1})
    def test_validate_gst_refund_accounts_for_credit_note(self):
        doc = create_refund_transaction()
        doc.submit()

        # Credit note should save successfully: signs are flipped, refund row is positive
        return_doc = make_return_doc("Sales Invoice", doc.name)
        return_doc.save()
        self.assertGreater(return_doc.taxes[1].tax_amount, 0)

        # Force refund row to become negative on the credit note and expect a
        # validation error saying it should be positive
        return_doc.taxes[1].rate = 18
        self.assertRaisesRegex(
            frappe.exceptions.ValidationError,
            re.compile(r"^(.*Tax amount should be positive for GST Account.*)$"),
            return_doc.save,
        )

    @change_settings("GST Settings", {"enable_overseas_transactions": 1})
    def test_validate_gst_refund_accounts_with_other_charges(self):
        """
        Non-GST charges (e.g. freight) must not be counted when checking that
        the refund amount offsets the GST amount.
        """
        doc = create_refund_transaction()

        doc.append(
            "taxes",
            {
                "charge_type": "Actual",
                "account_head": "Freight and Forwarding Charges - _TIRC",
                "description": "Freight",
                "tax_amount": 20,
                "cost_center": "Main - _TIRC",
            },
        )

        doc.save()

    def test_item_gst_details_for_non_gst_transactions(self):
        """
        Test Non-GST Transactions can be processed without errors.
        """
        if self.doctype not in DOCTYPES_WITH_GST_DETAIL:
            return

        doc = create_transaction(
            **self.transaction_details,
            is_in_state=True,
            do_not_submit=True,
        )
        for item in doc.items:
            for tax in ["cgst", "sgst"]:
                self.assertNotEqual(item.get(f"{tax}_rate"), 0)
                self.assertNotEqual(item.get(f"{tax}_amount"), 0)

        doc.is_opening = "Yes"  # opening transaction
        doc.save()

        # validate item gst details
        for item in doc.items:
            for tax in GST_TAX_TYPES:
                self.assertEqual(item.get(f"{tax}_rate"), 0)
                self.assertEqual(item.get(f"{tax}_amount"), 0)

    def test_none_taxable_values(self):
        """
        For Non-GST Transactions (POS Merge Log) taxable value can be none
        """
        doc = create_transaction(
            **self.transaction_details,
            is_in_state=True,
            is_opening="Yes",
            do_not_save=True,
        )
        for item in doc.items:
            item.taxable_value = None

        ItemGSTDetails().update(doc)

    def test_none_tax_amount_after_discount_amount(self):
        """
        Tax rows with None `base_tax_amount_after_discount_amount`
        must not raise error.
        """
        if self.doctype not in DOCTYPES_WITH_GST_DETAIL:
            return

        doc = create_transaction(
            **self.transaction_details,
            is_in_state=True,
            do_not_save=True,
        )
        for tax in doc.taxes:
            tax.tax_amount_after_discount_amount = None
            tax.base_tax_amount_after_discount_amount = None

        ItemGSTDetails().update(doc)

    @change_settings("GST Settings", {"enable_overseas_transactions": 1})
    def test_overseas_resave_with_non_gst_item_does_not_raise(self):
        """
        On a SEZ/overseas sales doc, gst_treatment is forced to "Zero-Rated" for
        all items. Adding a Non-GST item after the doc is already saved must not
        raise "Invalid Items" — gst_treatment is normalized in validate (before
        validate_items), so the new item also becomes "Zero-Rated".
        """
        if not self.is_sales_doctype:
            return

        doc = create_transaction(**self.transaction_details, do_not_submit=True)
        doc.customer_address = "_Test Registered Customer-Billing-1"  # SEZ, gst_category="SEZ"
        doc.gst_category = "SEZ"
        doc.save()
        self.assertEqual(doc.items[0].gst_treatment, "Zero-Rated")

        # Add a Non-GST item after the first save and re-save
        append_item(doc, frappe._dict(item_code="_Test Non GST Item"))
        doc.save()

        for item in doc.items:
            self.assertEqual(item.gst_treatment, "Zero-Rated")
            # Zero-Rated items carry no GST amount
            for tax in GST_TAX_TYPES:
                self.assertEqual(item.get(f"{tax}_amount"), 0)

    @change_settings("GST Settings", {"enable_overseas_transactions": 1})
    def test_import_resave_with_non_gst_item_does_not_raise(self):
        """
        On an import purchase, gst_treatment is forced to "Taxable" for all items.
        Adding an item with a Non-GST item_tax_template after the doc is saved
        must not raise — gst_treatment is normalized in validate.
        """
        if self.is_sales_doctype:
            return

        doc = create_transaction(
            **self.transaction_details,
            supplier="_Test Foreign Supplier",
            do_not_submit=True,
        )
        self.assertEqual(doc.items[0].gst_treatment, "Taxable")

        append_item(doc, frappe._dict(item_tax_template="Non-GST - _TIRC"))
        doc.save()

        for item in doc.items:
            self.assertEqual(item.gst_treatment, "Taxable")


def create_refund_transaction():
    gst_settings = frappe.get_cached_doc("GST Settings")

    refund_row_exists = any(
        row.account_type == "Output Refund" and row.company == "_Test Indian Registered Company"
        for row in gst_settings.gst_accounts
    )
    if not refund_row_exists:
        gst_settings.append(
            "gst_accounts",
            {
                "company": "_Test Indian Registered Company",
                "cgst_account": "Output Tax CGST Refund - _TIRC",
                "sgst_account": "Output Tax SGST Refund - _TIRC",
                "igst_account": "Output Tax IGST Refund - _TIRC",
                "account_type": "Output Refund",
            },
        )
        gst_settings.save()

    transaction_details = {
        "doctype": "Sales Invoice",
        "customer": "_Test Registered Customer",
        "customer_address": "_Test Registered Customer-Billing-1",
        "is_out_state": 1,
        "do_not_save": True,
        "is_export_with_gst": 1,
    }
    doc = create_transaction(**transaction_details)
    doc.append(
        "taxes",
        {
            "charge_type": "On Net Total",
            "account_head": "Output Tax IGST Refund - _TIRC",
            "rate": -18,
            "description": "Output Tax IGST Refund",
        },
    )
    return doc.insert()


class TestQuotationTransaction(FrappeTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        cls.lead_name = get_lead("_Test Lead")

    def test_quotation_to_lead(self):
        doc = create_transaction(
            doctype="Quotation",
            quotation_to="Lead",
            party_name=self.lead_name,
            company_address="_Test Indian Registered Company-Billing",
        )

        self.assertEqual(doc.gst_category, "Unregistered")


def _create_currency_exchange(from_currency, to_currency, exchange_rate):
    frappe.get_doc(
        {
            "doctype": "Currency Exchange",
            "from_currency": from_currency,
            "to_currency": to_currency,
            "date": today(),
            "exchange_rate": exchange_rate,
            "for_buying": 1,
            "for_selling": 1,
        }
    ).insert(ignore_permissions=True)


def get_lead(first_name):
    if name := frappe.db.exists("Lead", {"first_name": first_name}):
        return name

    lead = frappe.get_doc(
        {
            "doctype": "Lead",
            "first_name": first_name,
        }
    )
    lead.insert(ignore_permissions=True)

    return lead.name


class TestSpecificTransactions(FrappeTestCase):
    @classmethod
    def tearDown(cls):
        frappe.db.rollback()

    @change_settings("GST Settings", {"enable_overseas_transactions": 1})
    def test_sez_non_authorised_supply(self):
        sez_invoice = {
            "doctype": "Sales Invoice",
            "customer_address": "_Test Registered Customer-Billing-1",
            "is_sez_non_authorised_supply": 1,
        }

        # it must be with payment of GST
        self.assertRaisesRegex(
            frappe.ValidationError,
            "must be with payment of GST",
            create_transaction,
            **sez_invoice,
            is_out_state=1,
        )

        doc = create_transaction(**sez_invoice, is_export_with_gst=1, is_out_state=1)
        self.assertEqual(doc.total_taxes_and_charges, 18)

        # the tick brings payment of GST and the taxes
        gst_details = get_gst_details({**doc.as_dict(), "is_export_with_gst": 0}, doc.doctype, doc.company)
        self.assertEqual(gst_details.is_export_with_gst, 1)
        self.assertTrue(gst_details.taxes)

        # only a party outside SEZ clears both
        self.assertNotIn("is_sez_non_authorised_supply", gst_details)
        gst_details = get_gst_details(
            {**doc.as_dict(), "gst_category": "Registered Regular"}, doc.doctype, doc.company
        )
        self.assertEqual(gst_details.is_sez_non_authorised_supply, 0)
        self.assertEqual(gst_details.is_export_with_gst, 0)

        # credit note follows its invoice
        credit_note = make_sales_return(doc.name)
        credit_note.is_sez_non_authorised_supply = 0
        credit_note.save()
        self.assertEqual(credit_note.is_sez_non_authorised_supply, 1)

        # the order carries it to its delivery note and invoice
        order = create_transaction(
            **{**sez_invoice, "doctype": "Sales Order"}, is_export_with_gst=1, is_out_state=1
        )
        for make_doc in (make_delivery_note, make_sales_invoice_from_sales_order):
            mapped = make_doc(order.name)
            mapped.insert()
            self.assertEqual(mapped.is_sez_non_authorised_supply, 1)
            self.assertEqual(mapped.is_export_with_gst, 1)

        # not an SEZ customer
        doc = create_transaction(doctype="Sales Invoice", is_in_state=1, is_sez_non_authorised_supply=1)
        self.assertEqual(doc.is_sez_non_authorised_supply, 0)

    @change_settings("GST Settings", {"validate_gstin_status": 1, "sandbox_mode": 1})
    def test_saved_gstin_status_is_validated(self):
        # setup
        doc = create_transaction(doctype="Sales Invoice", do_not_save=True)
        party_gstin = frappe.db.get_value("Customer", doc.customer, "gstin")
        frappe.db.delete("GSTIN", party_gstin)
        gstin = frappe.get_doc(
            doctype="GSTIN",
            gstin=party_gstin,
            status="Cancelled",
            registration_date="2017-07-01",
            cancelled_date=add_days(today(), -1),
        ).insert()

        # cancelled
        self.assertRaisesRegex(frappe.ValidationError, re.compile(r"is cancelled on"), doc.save)

        # active
        gstin.db_set("status", "Active")
        doc.save()
        self.assertTrue(doc.name)

    @change_settings(
        "GST Settings",
        {"enable_overseas_transactions": 1, "round_off_gst_values": 1},
    )
    @change_settings(
        "Accounts Settings",
        {"allow_multi_currency_invoices_against_single_party_account": 1},
    )
    def test_multicurrency_invoice_skips_gst_round_off(self):
        """
        With round_off_gst_values enabled, ERPNext whole-rounds the txn-currency
        GST. On a multicurrency doc that 0.5-foreign-unit shift is amplified by
        conversion_rate on the base (INR) side, exceeding ERPNext's 0.5 INR
        per-item-tax tolerance -> "Item Wise Tax Details do not match with Taxes
        and Charges".
        """
        _create_currency_exchange("USD", "INR", 95.99)

        doc = create_transaction(
            doctype="Sales Invoice",
            customer="_Test Foreign Customer",
            party_name="_Test Foreign Customer",
            currency="USD",  # conversion_rate intentionally NOT passed
            is_export_with_gst=1,
            is_out_state=1,  # IGST 18%
            qty=9,
            rate=5932.20,
            do_not_submit=True,
        )

        self.assertEqual(flt(doc.conversion_rate), 95.99)

        igst_row = next(row for row in doc.taxes if row.gst_tax_type == "igst")

        self.assertNotEqual(igst_row.tax_amount, flt(round(igst_row.tax_amount, 0)))

        # The IGST tax row was NOT added to the round-off accounts for this doc.
        self.assertNotIn(
            igst_row.account_head,
            get_regional_round_off_accounts(doc.company, [], doc),
        )

    @change_settings("GST Settings", {"round_off_gst_values": 1})
    def test_single_currency_invoice_still_rounds_off_gst(self):
        """
        Negative control: a single-currency (INR) doc must STILL whole-round GST
        when round_off_gst_values is enabled. The multicurrency skip must not
        leak into the default single-currency behavior.
        """
        doc = create_transaction(
            doctype="Sales Invoice",
            is_in_state=1,  # CGST + SGST 9% each
            qty=9,
            rate=5932.20,
            do_not_submit=True,
        )

        self.assertEqual(flt(doc.conversion_rate), 1)

        cgst_row = next(row for row in doc.taxes if row.gst_tax_type == "cgst")

        self.assertEqual(cgst_row.tax_amount, flt(round(cgst_row.tax_amount, 0)))

        self.assertIn(
            cgst_row.account_head,
            get_regional_round_off_accounts(doc.company, [], doc),
        )

    def test_is_multicurrency_doc(self):
        self.assertTrue(_is_multicurrency_doc(frappe._dict(conversion_rate=95.99)))
        self.assertTrue(_is_multicurrency_doc({"conversion_rate": 80}))
        self.assertTrue(_is_multicurrency_doc('{"conversion_rate": 95.99}'))

        self.assertFalse(_is_multicurrency_doc(frappe._dict(conversion_rate=1)))
        self.assertFalse(_is_multicurrency_doc({"conversion_rate": 0}))
        self.assertFalse(_is_multicurrency_doc({}))
        self.assertFalse(_is_multicurrency_doc('{"conversion_rate": 1}'))

    def test_copy_e_waybill_fields_from_dn_to_si(self):
        "Make sure e-Waybill fields are copied from Delivery Note to Sales Invoice"
        dn = create_transaction(doctype="Delivery Note", vehicle_no="GJ01AA1111")
        si = make_sales_invoice(dn.name)

        self.assertEqual(si.vehicle_no, dn.vehicle_no)

    def test_copy_e_waybill_fields_from_si_to_return(self):
        "Make sure e-Waybill fields are not copied from Sales Invoice to Sales Returns"
        si = create_transaction(doctype="Sales Invoice", vehicle_no="GJ01AA1111")
        si_return = make_sales_return(si.name)

        self.assertEqual(si_return.vehicle_no, None)

    @change_settings("GST Settings", {"restrict_changes_after_gstr_1": 1})
    def test_backdated_transaction(self):
        si = create_transaction(doctype="Sales Invoice", do_not_submit=True)

        # update filing date
        gstin_doc = frappe.new_doc(
            "GSTIN",
            gstin=si.company_gstin,
            status="Active",
            gstr_1_filed_upto=add_days(today(), 1),
        )
        gstin_doc.save(ignore_permissions=True)

        # create user
        test_user = frappe.get_doc("User", {"email": "test@example.com"})
        test_user.add_roles("Accounts User")

        with self.set_user(test_user.name):
            # submit invoice
            self.assertRaisesRegex(
                frappe.exceptions.ValidationError,
                re.compile(r"You are not allowed to submit Sales Invoice"),
                si.submit,
            )

    @change_settings("GST Settings", {"restrict_changes_after_gstr_1": 1})
    def test_backdated_transaction_with_comment(self):
        si = create_transaction(doctype="Sales Invoice", do_not_submit=True)

        # create filing log
        posting_date = getdate(si.posting_date)
        gst_return_log = frappe.new_doc(
            "GST Return Log",
            return_period=f"{posting_date.month:02d}{posting_date.year}",
            gstin=si.company_gstin,
            return_type="GSTR1",
        )
        gst_return_log.save()

        # update filing date
        gstin_doc = frappe.new_doc(
            "GSTIN",
            gstin=si.company_gstin,
            status="Active",
            gstr_1_filed_upto=add_days(today(), 1),
        )
        gstin_doc.save(ignore_permissions=True)

        # submit invoice
        si.submit()

        comment = frappe.get_value(
            "Comment",
            {"comment_type": "Comment", "reference_name": gst_return_log.name},
            ["content"],
        )
        self.assertTrue(si.name in comment)

    def test_post_submit_edit_flags_gstr1_for_refresh(self):
        """A successful post-submit SI edit flags the period's GST Return Log for refresh."""
        si = create_transaction(
            doctype="Sales Invoice",
            is_out_state=True,
            customer_address="_Test Registered Customer-Billing-3",
        )

        posting_date = getdate(si.posting_date)
        log = frappe.new_doc(
            "GST Return Log",
            return_period=f"{posting_date.month:02d}{posting_date.year}",
            gstin=si.company_gstin,
            return_type="GSTR1",
        )
        log.insert(ignore_permissions=True)
        frappe.db.set_value("GST Return Log", log.name, "is_latest_data", 1)

        si.reload()
        si.place_of_supply = "27-Maharashtra"  # tax-neutral (inter -> inter)
        si.save()

        self.assertEqual(frappe.db.get_value("GST Return Log", log.name, "is_latest_data"), 0)

        frappe.db.set_value("GST Return Log", log.name, "is_latest_data", 1)
        si.reload()
        si.shipping_bill_number = "7896542"
        si.save()

        self.assertEqual(frappe.db.get_value("GST Return Log", log.name, "is_latest_data"), 0)

    @change_settings("GST Settings", {"restrict_changes_after_gstr_1": 1})
    def test_block_post_submit_edit_after_gstr1_filed(self):
        """Post-submit SI edits are blocked once that period's GSTR-1 is filed."""
        si = create_transaction(
            doctype="Sales Invoice",
            is_out_state=True,
            customer_address="_Test Registered Customer-Billing-3",
        )

        # mark the invoice's GSTR-1 period as filed
        if not frappe.db.exists("GSTIN", si.company_gstin):
            frappe.new_doc("GSTIN", gstin=si.company_gstin, status="Active").save(ignore_permissions=True)
        frappe.db.set_value("GSTIN", si.company_gstin, "gstr_1_filed_upto", add_days(today(), 1))

        test_user = frappe.get_doc("User", {"email": "test@example.com"})
        test_user.add_roles("Accounts User")

        si.reload()
        si.place_of_supply = "27-Maharashtra"  # tax-neutral, so the edit reaches the GSTR-1 check
        with self.set_user(test_user.name):
            self.assertRaisesRegex(
                frappe.exceptions.ValidationError,
                re.compile(r"You are not allowed to update Sales Invoice"),
                si.save,
            )

        si.reload()
        si.shipping_bill_number = "7896542"
        with self.set_user(test_user.name):
            self.assertRaisesRegex(
                frappe.exceptions.ValidationError,
                re.compile(r"You are not allowed to update Sales Invoice"),
                si.save,
            )

    @change_settings("GST Settings", {"restrict_changes_after_gstr_1": 1})
    def test_restriction_precedes_tax_change_validation_after_gstr1_filed(self):
        """The GSTR-1 restriction must fire before the tax-change validation:
        a tax-changing post-submit address edit on a filed period reports the
        restriction error, not the tax-change error."""
        si = create_transaction(doctype="Sales Invoice", is_in_state=True)

        if not frappe.db.exists("GSTIN", si.company_gstin):
            frappe.new_doc("GSTIN", gstin=si.company_gstin, status="Active").save(ignore_permissions=True)
        frappe.db.set_value("GSTIN", si.company_gstin, "gstr_1_filed_upto", add_days(today(), 1))

        test_user = frappe.get_doc("User", {"email": "test@example.com"})
        test_user.add_roles("Accounts User")

        si.reload()
        si.load_doc_before_save()
        # intra -> inter-state edit that would otherwise raise a tax-change error
        si.customer_address = "_Test Registered Customer-Billing-3"  # Karnataka (29)
        si.place_of_supply = "29-Karnataka"

        with self.set_user(test_user.name):
            self.assertRaisesRegex(
                frappe.exceptions.ValidationError,
                re.compile(r"You are not allowed to update Sales Invoice"),
                sync_address_dependent_fields_after_submit,
                si,
            )


def create_cess_accounts():
    input_cess_non_advol_account = create_tax_accounts("Input Tax Cess Non Advol")
    output_cess_non_advol_account = create_tax_accounts("Output Tax Cess Non Advol")
    input_cess_account = create_tax_accounts("Input Tax Cess")
    output_cess_account = create_tax_accounts("Output Tax Cess")

    settings = frappe.get_doc("GST Settings")
    for row in settings.gst_accounts:
        if row.company != "_Test Indian Registered Company":
            continue

        if row.account_type == "Input":
            row.cess_account = input_cess_account.name
            row.cess_non_advol_account = input_cess_non_advol_account.name

        if row.account_type == "Output":
            row.cess_account = output_cess_account.name
            row.cess_non_advol_account = output_cess_non_advol_account.name

    settings.save()


def create_tax_accounts(account_name):
    defaults = {
        "company": "_Test Indian Registered Company",
        "doctype": "Account",
        "account_type": "Tax",
        "is_group": 0,
    }

    if "Input" in account_name:
        parent_account = "Tax Assets - _TIRC"
    else:
        parent_account = "Duties and Taxes - _TIRC"

    return frappe.get_doc(
        {
            "account_name": account_name,
            "parent_account": parent_account,
            **defaults,
        }
    ).insert(ignore_if_duplicate=True)


class TestRegionalOverrides(FrappeTestCase):
    @change_settings(
        "GST Settings",
        {"round_off_gst_values": 1},
    )
    def test_get_regional_round_off_accounts(self):
        data = get_regional_round_off_accounts("_Test Indian Registered Company", [])
        self.assertListEqual(
            data,
            [
                "Input Tax CGST - _TIRC",
                "Input Tax SGST - _TIRC",
                "Input Tax IGST - _TIRC",
                "Output Tax CGST - _TIRC",
                "Output Tax SGST - _TIRC",
                "Output Tax IGST - _TIRC",
                "Input Tax CGST RCM - _TIRC",
                "Input Tax SGST RCM - _TIRC",
                "Input Tax IGST RCM - _TIRC",
                "Output Tax CGST RCM - _TIRC",
                "Output Tax SGST RCM - _TIRC",
                "Output Tax IGST RCM - _TIRC",
            ],
        )

    @change_settings(
        "GST Settings",
        {"round_off_gst_values": 0},
    )
    def test_get_regional_round_off_accounts_with_round_off_unchecked(self):
        data = get_regional_round_off_accounts("_Test Indian Registered Company", [])
        self.assertListEqual(data, [])

    def test_update_gl_dict_with_regional_fields(self):
        doc = frappe.get_doc({"doctype": "Sales Invoice", "company_gstin": "29AAHCM7727Q1ZI"})
        gl_entry = {}
        update_gl_dict_with_regional_fields(doc, gl_entry)

        self.assertEqual(gl_entry.get("company_gstin", ""), "29AAHCM7727Q1ZI")

    def test_make_regional_gl_entries(self):
        pi = create_purchase_invoice()
        pi._has_ineligible_itc_items = True

        gl_entries = {"company_gstin": "29AAHCM7727Q1ZI"}
        frappe.flags.through_repost_accounting_ledger = True

        make_regional_gl_entries(gl_entries, pi)

        frappe.flags.through_repost_accounting_ledger = False
        self.assertEqual(pi._has_ineligible_itc_items, False)

    def test_update_regional_gl_entries(self):
        gl_entry = {"company_gstin": "29AAHCM7727Q1ZI"}
        doc = frappe.get_doc(
            {
                "doctype": "Sales Invoice",
                "is_opening": "Yes",
                "company_gstin": "29AAHCM7727Q1ZI",
            }
        )
        return_entry = update_regional_gl_entries(gl_entry, doc)
        self.assertDictEqual(return_entry, gl_entry)

    def test_get_regional_address_details(self):
        doctype = "Sales Order"
        company = "_Test Indian Registered Company"
        party_details = {
            "customer": "_Test Registered Customer",
            "customer_address": "_Test Registered Customer-Billing",
            "billing_address_gstin": "24AANFA2641L1ZF",
            "gst_category": "Registered Regular",
            "company_gstin": "24AAQCA8719H1ZC",
        }

        get_regional_address_details(party_details, doctype, company)

        self.assertEqual(party_details.get("taxes_and_charges"), "Output GST In-state - _TIRC")
        self.assertEqual(party_details.get("place_of_supply"), "24-Gujarat")
        self.assertTrue(party_details.get("taxes"))


class TestItemUpdate(FrappeTestCase):
    def test_gst_details_recomputed_when_item_updated_after_submit(self):
        for doctype in [
            "Sales Order",
            "Purchase Order",
            "Quotation",
            "Supplier Quotation",
        ]:
            # Quotation, needs an explicit customer.
            party = {"customer": "_Test Registered Customer"} if doctype == "Quotation" else {}
            doc = create_transaction(
                doctype=doctype,
                item_code="_Test Trading Goods 1",
                qty=1,
                rate=100,
                is_in_state=1,
                **party,
            )

            self.assertDocumentEqual(
                {
                    "taxable_value": 100,
                    "cgst_amount": 9,
                    "sgst_amount": 9,
                },
                doc.items[0],
            )

            # Update Item Rate
            item = doc.items[0]
            item_to_update = [
                {
                    "item_code": item.item_code,
                    "qty": item.qty,
                    "rate": 200,
                    "docname": item.name,
                    "name": item.name,
                    "idx": item.idx,
                }
            ]

            update_child_qty_rate(doctype, json.dumps(item_to_update), doc.name)
            doc = frappe.get_doc(doctype, doc.name)

            self.assertDocumentEqual(
                {
                    "taxable_value": 200,
                    "cgst_amount": 18,
                    "sgst_amount": 18,
                },
                doc.items[0],
            )

            # Insert New Item
            item_to_update.append({"item_code": "_Test Trading Goods 1", "qty": 1, "rate": 50, "idx": 2})

            update_child_qty_rate(doctype, json.dumps(item_to_update), doc.name)
            doc = frappe.get_doc(doctype, doc.name)

            self.assertDocumentEqual(
                {
                    "taxable_value": 50,
                    "cgst_amount": 4.5,
                    "sgst_amount": 4.5,
                },
                doc.items[1],
            )

            breakup = get_gst_breakup(doc)
            total_taxable = sum(row["Taxable Amount"] for row in breakup)
            self.assertEqual(total_taxable, doc.base_net_total)

    def _assert_new_item_treatment(self, doc, expected_treatment):
        item = doc.items[0]
        item_to_update = [
            {
                "item_code": item.item_code,
                "qty": item.qty,
                "rate": item.rate,
                "docname": item.name,
                "name": item.name,
                "idx": item.idx,
            },
            {"item_code": "_Test Trading Goods 1", "qty": 1, "rate": 50, "idx": 2},
        ]

        update_child_qty_rate(doc.doctype, json.dumps(item_to_update), doc.name)
        doc = frappe.get_doc(doc.doctype, doc.name)

        self.assertDocumentEqual(
            {"gst_treatment": expected_treatment, "taxable_value": 50},
            doc.items[1],
        )
        self.assertEqual(doc.items[0].gst_treatment, expected_treatment)

    @change_settings("GST Settings", {"enable_overseas_transactions": 1})
    def test_sales_gst_treatment_recomputed_when_item_updated_after_submit(self):
        for doctype in ["Sales Order", "Quotation"]:
            doc = create_transaction(
                doctype=doctype,
                customer="_Test Foreign Customer",
                party_name="_Test Foreign Customer",
                item_code="_Test Trading Goods 1",
                qty=1,
                rate=100,
                is_out_state=1,
                is_export_with_gst=1,
            )
            self.assertEqual(doc.items[0].gst_treatment, "Zero-Rated")

            self._assert_new_item_treatment(doc, "Zero-Rated")

    def test_purchase_gst_treatment_recomputed_when_item_updated_after_submit(self):
        for doctype in ["Purchase Order", "Supplier Quotation"]:
            doc = create_transaction(
                doctype=doctype,
                supplier="_Test Registered Supplier",
                item_code="_Test Trading Goods 1",
                qty=1,
                rate=100,
            )
            self.assertEqual(doc.items[0].gst_treatment, "Nil-Rated")

            self._assert_new_item_treatment(doc, "Nil-Rated")

    @change_settings("GST Settings", {"enable_overseas_transactions": 1})
    def test_overseas_order_add_non_gst_item_after_submit(self):
        """
        Adding a Non-GST item to a submitted SEZ/overseas Sales Order via the
        Update Items dialog must not raise. before_update_after_submit normalizes
        gst_treatment (to "Zero-Rated") before validating the Non-GST/GST mix.
        """
        so = create_transaction(
            doctype="Sales Order",
            customer="_Test Foreign Customer",
            item_code="_Test Trading Goods 1",
            qty=1,
            rate=100,
        )
        self.assertEqual(so.items[0].gst_treatment, "Zero-Rated")

        item = so.items[0]
        items = [
            {
                "item_code": item.item_code,
                "qty": item.qty,
                "rate": item.rate,
                "docname": item.name,
                "name": item.name,
                "idx": item.idx,
            },
            {"item_code": "_Test Non GST Item", "qty": 1, "rate": 50, "idx": 2},
        ]

        update_child_qty_rate("Sales Order", json.dumps(items), so.name)
        so = frappe.get_doc("Sales Order", so.name)

        for so_item in so.items:
            self.assertEqual(so_item.gst_treatment, "Zero-Rated")


class TestPlaceOfSupply(FrappeTestCase):
    def test_pos_sales_invoice(self):
        # Sales Invoice with Shipping Address
        doc_args = {
            "doctype": "Sales Invoice",
            "customer": "_Test Registered Composition Customer",
            "shipping_address_name": "_Test Same GSTIN Customer-Billing",
        }

        settings = ["Accounts Settings", None, "determine_address_tax_category_from"]

        # Shipping Address
        frappe.db.set_value(*settings, "Shipping Address")
        doc = create_transaction(**doc_args)
        self.assertEqual(doc.place_of_supply, "24-Gujarat")

        # Billing Address
        frappe.db.set_value(*settings, "Billing Address")
        doc = create_transaction(**doc_args)
        self.assertEqual(doc.place_of_supply, "29-Karnataka")

        frappe.db.set_value(*settings, "Shipping Address")

        # Sales Invoice with only Billing Address
        doc_args = {
            "doctype": "Sales Invoice",
            "customer": "_Test Registered Composition Customer",
        }

        settings = ["Accounts Settings", None, "determine_address_tax_category_from"]

        # (from Billing Address)
        doc = create_transaction(**doc_args)
        self.assertEqual(doc.place_of_supply, "29-Karnataka")  # Billing Address

        # Sales Invoice for Unregistered Customer
        doc_args = {
            "doctype": "Sales Invoice",
            "customer": "_Test Unregistered Customer",
        }

        doc = create_transaction(**doc_args)
        self.assertEqual(doc.place_of_supply, "24-Gujarat")  # Company GSTIN

    def test_correct_place_of_supply_on_address_update_by_erpnext(self):
        """
        Correct place of supply when ERPNext updates the party address.

        With change in address of party by erpnext, place of supply should be corrected
        and taxes should be applied accordingly on new document creation.
        """
        doc = create_transaction(
            doctype="Sales Invoice",
            customer="_Test Registered Composition Customer",
            do_not_save=True,
        )
        doc.place_of_supply = "24-Gujarat"
        doc.insert()

        # place_of_supply must be corrected to customer's state (Karnataka)
        self.assertEqual(doc.place_of_supply, "29-Karnataka")

        # check gst_tax_type of tax table
        for tax in doc.taxes:
            self.assertEqual(tax.gst_tax_type, "igst")

    def test_place_of_supply_when_purchase_order_created_from_sales_order(self):
        """
        Place_of_supply on a Purchase Order created from a Sales Order must
        reflect the buyer/company context, not the customer's state inherited
        from the source Sales Order.
        """
        so = create_transaction(
            doctype="Sales Order",
            customer="_Test Registered Composition Customer",
            do_not_submit=True,
        )
        so.submit()
        self.assertEqual(so.place_of_supply, "29-Karnataka")

        selected_items = [{"item_code": so.items[0].item_code, "supplier": "_Test Registered Supplier"}]

        po = make_purchase_order(so.name, selected_items=selected_items)
        self.assertTrue(po)

        if not po.supplier:
            self.skipTest("erpnext v15 make_purchase_order does not propagate selected_items supplier to PO")

        # Both supplier and company are in Gujarat (24), so the PO is intra-state
        # and place_of_supply must NOT inherit the customer's state from the SO.
        self.assertEqual(po.place_of_supply, "24-Gujarat")

        # Supplier GST category and taxes must be correctly set
        self.assertEqual(po.gst_category, "Registered Regular")
        self.assertTrue(po.taxes_and_charges)
        self.assertTrue(po.taxes)

    def test_gst_details_recomputed_through_sales_order_to_delivery_note(self):
        # Mapper recalcs taxes outside validate; saved DN must recompute GST details.
        so = create_transaction(
            doctype="Sales Order",
            customer="_Test Registered Customer",
            item_code="_Test Trading Goods 1",
            qty=1,
            rate=100,
            is_in_state=1,  # intra-state -> CGST + SGST
        )
        expected = {
            "gst_treatment": "Taxable",
            "taxable_value": 100,
            "igst_amount": 0,
            "cgst_amount": 9,
            "sgst_amount": 9,
        }
        self.assertDocumentEqual(expected, so.items[0])

        dn = make_delivery_note(so.name)
        dn.insert()
        self.assertDocumentEqual(expected, dn.items[0])

    def test_gst_details_recomputed_on_cross_mapping_sales_order_to_purchase_order(self):
        # Cross-mapping must reset GST to the purchase side; sales IGST must not leak.
        so = create_transaction(
            doctype="Sales Order",
            customer="_Test Registered Composition Customer",
            item_code="_Test Trading Goods 1",
            qty=1,
            rate=100,
            is_out_state=1,  # inter-state -> IGST
        )
        self.assertEqual(so.place_of_supply, "29-Karnataka")
        self.assertEqual({tax.gst_tax_type for tax in so.taxes}, {"igst"})

        selected_items = [{"item_code": so.items[0].item_code, "supplier": "_Test Registered Supplier"}]
        po = make_purchase_order(so.name, selected_items=selected_items)
        self.assertTrue(po)

        if not po.supplier:
            self.skipTest("erpnext v15 make_purchase_order does not propagate selected_items supplier to PO")

        # after_mapping resets to intra-state
        self.assertEqual(po.place_of_supply, "24-Gujarat")
        self.assertEqual({tax.gst_tax_type for tax in po.taxes}, {"cgst", "sgst"})

    def test_place_of_supply_when_sales_order_mapped_from_purchase_order(self):
        """
        Place_of_supply on a Sales Order mapped from a Purchase Order.
        (make_inter_company_sales_order)
        """

        po = create_transaction(
            doctype="Purchase Order",
            supplier="_Test Registered InterState Supplier",
        )
        # Supplier is in Tamil Nadu (33), company is in Gujarat (24);
        # for a purchase, place_of_supply tracks the company side.
        self.assertEqual(po.place_of_supply, "24-Gujarat")

        def set_customer(source, target):
            target.customer = "_Test Registered Composition Customer"
            target.delivery_date = po.transaction_date

        so = get_mapped_doc(
            "Purchase Order",
            po.name,
            {
                "Purchase Order": {
                    "doctype": "Sales Order",
                    "field_no_map": ["taxes_and_charges"],
                },
                "Purchase Order Item": {
                    "doctype": "Sales Order Item",
                    "field_map": {"schedule_date": "delivery_date"},
                },
            },
            postprocess=set_customer,
        )

        # Customer is in Karnataka (29). place_of_supply on the SO must reflect
        # that, not the PO's "24-Gujarat".
        self.assertEqual(so.place_of_supply, "29-Karnataka")

    def test_place_of_supply_when_purchase_receipt_mapped_from_delivery_note(self):
        """
        place_of_supply on a Purchase Receipt mapped from a Delivery Note
        (make_inter_company_purchase_receipt).
        """
        dn = create_transaction(
            doctype="Delivery Note",
            customer="_Test Registered Composition Customer",
        )
        # Customer is in Karnataka (29), so the DN's place_of_supply is 29.
        self.assertEqual(dn.place_of_supply, "29-Karnataka")

        def set_supplier(source, target):
            target.supplier = "_Test Registered Supplier"

        pr = get_mapped_doc(
            "Delivery Note",
            dn.name,
            {
                "Delivery Note": {
                    "doctype": "Purchase Receipt",
                    "field_no_map": ["taxes_and_charges"],
                },
                "Delivery Note Item": {
                    "doctype": "Purchase Receipt Item",
                },
            },
            postprocess=set_supplier,
        )

        # Supplier and company are both in Gujarat (24). place_of_supply on the
        # PR must reflect the receiving-company side, not the DN's Karnataka.
        self.assertEqual(pr.place_of_supply, "24-Gujarat")

    def test_place_of_supply_when_delivery_note_mapped_from_purchase_receipt(self):
        """
        place_of_supply on a Delivery Note mapped from a Purchase Receipt
        (make_inter_company_delivery_note)
        """

        pr = create_transaction(doctype="Purchase Receipt")
        # Supplier and company are in Gujarat (24), so the PR's POS is 24-Gujarat.
        self.assertEqual(pr.place_of_supply, "24-Gujarat")

        def set_customer(source, target):
            target.customer = "_Test Registered Composition Customer"

        dn = get_mapped_doc(
            "Purchase Receipt",
            pr.name,
            {
                "Purchase Receipt": {
                    "doctype": "Delivery Note",
                    "field_no_map": ["taxes_and_charges"],
                },
                "Purchase Receipt Item": {
                    "doctype": "Delivery Note Item",
                },
            },
            postprocess=set_customer,
        )

        # Customer is in Karnataka (29). place_of_supply on the DN must reflect
        # that, not the PR's "24-Gujarat".
        self.assertEqual(dn.place_of_supply, "29-Karnataka")

    @change_settings("GST Settings", {"enable_overseas_transactions": 1})
    def test_make_sales_invoice_from_sales_order_with_non_gst_items(self):
        """
        make_sales_invoice_from_so must not raise when a Sales Order for a SEZ
        customer contains items where some have a Non-GST item_tax_template and
        one has no template.
        Issue in mapping because gst_treatment was not set.
        """
        no_template_item = "_Test Item No Tax Template"
        if not frappe.db.exists("Item", no_template_item):
            frappe.get_doc(
                {
                    "doctype": "Item",
                    "item_code": no_template_item,
                    "item_name": no_template_item,
                    "item_group": "Products",
                    "stock_uom": "Nos",
                    "is_stock_item": 0,
                    "gst_hsn_code": "61149090",
                }
            ).insert()

        # SEZ billing address forces "Zero-Rated" on all SO items so the order
        # can be submitted despite having mixed-template items.
        so = create_transaction(
            doctype="Sales Order",
            item_code="_Test Non GST Item",  # has "Non-GST - _TIRC" template
            do_not_save=True,
        )
        so.customer_address = "_Test Registered Customer-Billing-1"  # SEZ, gst_category="SEZ"
        so.gst_category = "SEZ"
        append_item(
            so, frappe._dict(item_code=no_template_item, rate=100, item_tax_template="Non-GST - _TIRC")
        )  # non-gst tax template to replicate the mix
        so.insert()
        so.submit()

        si = make_sales_invoice_from_so(so.name)

        self.assertIsNotNone(si)
        self.assertEqual(si.doctype, "Sales Invoice")

    @change_settings("GST Settings", {"enable_overseas_transactions": 1})
    def test_pos_payment_entry_for_overseas_customer(self):
        # Payment Entry has no shipping address field, so the overseas branch must not
        # assume one. An advance from an overseas customer is 96-Other Countries.
        doc = create_transaction(
            doctype="Payment Entry",
            payment_type="Receive",
            mode_of_payment="Cash",
            company_address="_Test Indian Registered Company-Billing",
            party_type="Customer",
            party="_Test Foreign Customer",
            customer_address="_Test Foreign Customer-Billing",
            paid_to="Cash - _TIRC",
            paid_amount=500,
            received_amount=500,
            is_out_state=1,
        )

        self.assertEqual(doc.place_of_supply, "96-Other Countries")
