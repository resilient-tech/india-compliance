# Copyright (c) 2017, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt
import re

import frappe
from frappe.tests import IntegrationTestCase, change_settings

from india_compliance.gst_india.doctype.gst_hsn_code.gst_hsn_code import (
    update_taxes_in_item_master,
)
from india_compliance.gst_india.utils import get_hsn_code_list
from india_compliance.gst_india.utils.tests import create_sales_invoice

IGNORE_TEST_RECORD_DEPENDENCIES = ["Item Tax Template", "Tax Category"]

FOUR_DIGIT_HSN = "0101"
SIX_DIGIT_HSN = "010121"
EIGHT_DIGIT_HSN = "01012100"


class TestGSTHSNCode(IntegrationTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()

    @change_settings("GST Settings", {"validate_hsn_code": 0})
    def test_validate_hsn_when_validate_hsn_code_disabled(self):
        doc = frappe.get_doc({"doctype": "GST HSN Code", "hsn_code": "1"})
        doc.save()
        self.assertDocumentEqual({"hsn_code": 1}, frappe.get_doc("GST HSN Code", "1"))

    def test_validate_hsn_with_invalid_hsn_length(self):
        doc = frappe.get_doc({"doctype": "GST HSN Code", "hsn_code": "100"})
        self.assertRaisesRegex(
            frappe.ValidationError,
            re.compile(r"^(HSN/SAC Code should be .*)"),
            doc.save,
        )

    @change_settings("GST Settings", {"validate_hsn_code": 1, "min_hsn_digits": 8})
    def test_validate_hsn_with_8_digit_setting(self):
        doc = frappe.get_doc({"doctype": "GST HSN Code", "hsn_code": "100000"})
        self.assertRaisesRegex(
            frappe.ValidationError,
            re.compile(r"^(HSN/SAC Code should be .*)"),
            doc.save,
        )

        doc = frappe.get_doc({"doctype": "GST HSN Code", "hsn_code": "10000000"})
        doc.save()

    @change_settings("GST Settings", {"validate_hsn_code": 1, "min_hsn_digits": 6})
    def test_get_hsn_code_list_by_description(self):
        # codes whose description matches, but which the code prefix search would miss
        options = get_hsn_code_list(txt="HORSES FOR POLO", limit=100)
        self.assertEqual([option.value for option in options], ["01012910", "01019010"])

        # LIKE is case insensitive on MariaDB, and rendered as ILIKE on Postgres
        self.assertEqual(options, get_hsn_code_list(txt="horses for polo", limit=100))

    @change_settings("GST Settings", {"validate_hsn_code": 1, "min_hsn_digits": 6})
    def test_get_hsn_code_list_excludes_invalid_lengths(self):
        # no seeded code has an invalid length, so make one longer than min_hsn_digits
        invalid_hsn = frappe.get_doc(
            {"doctype": "GST HSN Code", "hsn_code": f"{FOUR_DIGIT_HSN}123", "description": "HORSES"}
        )
        invalid_hsn.flags.ignore_validate = True
        invalid_hsn.insert(ignore_if_duplicate=True)
        self.addCleanup(invalid_hsn.delete)

        codes = [option.value for option in get_hsn_code_list(txt=FOUR_DIGIT_HSN, limit="100")]

        self.assertIn(SIX_DIGIT_HSN, codes)
        self.assertNotIn(invalid_hsn.name, codes)

    @change_settings("GST Settings", {"validate_hsn_code": 1, "min_hsn_digits": 8})
    def test_get_hsn_code_list_respects_min_hsn_digits(self):
        options = get_hsn_code_list(txt=FOUR_DIGIT_HSN, limit="100")
        codes = [option.value for option in options]

        self.assertIn(EIGHT_DIGIT_HSN, codes)
        self.assertNotIn(FOUR_DIGIT_HSN, codes)
        self.assertNotIn(SIX_DIGIT_HSN, codes)

        option = options[0]
        self.assertEqual(option.label, option.value)
        self.assertEqual(
            option.description,
            frappe.db.get_value("GST HSN Code", option.value, "description"),
        )

    def test_update_taxes_in_item_master(self):
        taxes = [{"item_tax_template": "GST 12% - _TIUC", "tax_category": "In-State"}]
        doc = frappe.get_doc({"doctype": "GST HSN Code", "hsn_code": "100000", "taxes": taxes})
        doc.save()
        item = frappe.get_doc(
            {
                "doctype": "Item",
                "item_code": "SKU9999",
                "item_group": "All Item Groups",
                "gst_hsn_code": "100000",
                "stock_uom": "Nos",
            }
        )
        item.save()
        update_taxes_in_item_master(taxes=taxes, hsn_code="100000")
        self.assertDocumentEqual(taxes[0], frappe.get_doc("Item", "SKU9999").taxes[0])
<<<<<<< HEAD
=======

        # new rate on the next invoice, though the last one cached the item
        invoice = {"item_code": "SKU9999", "is_in_state": True, "do_not_submit": True}
        for template in ("GST 18% - _TIRC", "GST 5% - _TIRC"):
            update_taxes_in_item_master(taxes=[{"item_tax_template": template}], hsn_code="100000")
            self.assertEqual(create_sales_invoice(**invoice).items[0].item_tax_template, template)

        # taxes of an Item Group and a GST HSN Code with an item's name stay
        frappe.copy_doc(item).update({"item_code": "100000", "taxes": []}).insert()
        item_group = frappe.get_doc(
            {
                "doctype": "Item Group",
                "item_group_name": "SKU9999",
                "parent_item_group": "All Item Groups",
                "taxes": [{"item_tax_template": "GST 18% - _TIRC"}],
            }
        ).insert()
        update_taxes_in_item_master(taxes=taxes, hsn_code="100000")
        self.assertEqual(len(item_group.reload().taxes), 1)
        self.assertEqual(len(doc.reload().taxes), 1)

    def test_item_comment_is_by_the_users_email(self):
        from frappe.core.doctype.user.test_user import test_user

        item_name = frappe.generate_hash()
        with test_user(roles=["System Manager"], generated_id=True) as user:
            with self.set_user(user.name):
                _add_comment_to_items([item_name], "100000")

            comment = frappe.db.get_value(
                "Comment",
                {"reference_doctype": "Item", "reference_name": item_name},
                ["comment_email", "comment_by", "owner"],
                as_dict=True,
            )

        self.assertEqual(comment.comment_email, user.email)
        self.assertEqual(comment.comment_by, frappe.utils.get_fullname(user.name))
        self.assertEqual(comment.owner, user.name)

    def test_item_comment_by_administrator_keeps_the_name(self):
        item_name = frappe.generate_hash()
        _add_comment_to_items([item_name], "100000")

        comment_email = frappe.db.get_value(
            "Comment",
            {"reference_doctype": "Item", "reference_name": item_name},
            "comment_email",
        )
        self.assertEqual(comment_email, "Administrator")
>>>>>>> 92dc7c3 (fix(gst): use the new item tax right after Update Taxes for Items)
