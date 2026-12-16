import frappe
from frappe.tests import IntegrationTestCase

from india_compliance.gst_india.utils import validate_invoice_number


class TestSalesInvoice(IntegrationTestCase):
    def test_validate_invoice_number(self):
        posting_date = "2021-05-01"

        invalid_names = [
            "SI$1231",
            "012345678901234567",
            "SI 2020 05",
            "SI.2020.0001",
            "PI2021 - 001",
        ]
        for name in invalid_names:
            doc = frappe._dict(name=name, posting_date=posting_date, doctype="Sales Invoice")
            self.assertRaises(frappe.ValidationError, validate_invoice_number, doc)

        valid_names = [
            "012345678901236",
            "SI/2020/0001",
            "SI/2020-0001",
            "2020-PI-0001",
            "PI2020-0001",
        ]
        for name in valid_names:
            doc = frappe._dict(name=name, posting_date=posting_date)
            try:
                validate_invoice_number(doc)
            except frappe.ValidationError:
                self.fail(f"Valid name {name} throwing error")

        # each problem is named only when it is there
        messages = {
            "MAT-DN-2026-00001": ["16 characters or fewer"],
            "SI 01#": ["should start with an alphanumeric character"],
            "SI 2020 05 0001 long#": [
                "16 characters or fewer",
                "should start with an alphanumeric character",
            ],
        }
        for name, expected in messages.items():
            doc = frappe._dict(name=name, doctype="Sales Invoice")
            with self.assertRaises(frappe.ValidationError) as error:
                validate_invoice_number(doc)

            shown = str(error.exception).split("<br>")
            self.assertEqual(len(shown), len(expected), name)
            for message, text in zip(shown, expected, strict=True):
                self.assertIn(text, message)

        # without throw it only warns, with every problem named
        frappe.clear_messages()
        validate_invoice_number(
            frappe._dict(name="SI 2020 05 0001 long#", doctype="Stock Entry"), throw=False
        )
        self.assertEqual(len(frappe.message_log), 1)
        self.assertIn("16 characters or fewer", str(frappe.message_log[0]))
        self.assertIn("should start with an alphanumeric character", str(frappe.message_log[0]))
