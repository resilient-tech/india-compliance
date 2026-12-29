import frappe

from ui_tests.base import UITest


class TestItem(UITest):
    @classmethod
    def setup_class(cls):
        cls.hsn_code = frappe.get_doc(
            {
                "doctype": "GST HSN Code",
                "hsn_code": "99887766",
                "taxes": [
                    {"item_tax_template": "GST 5% - _TIRC", "maximum_net_rate": 2500},
                    {
                        "item_tax_template": "GST 18% - _TIRC",
                        "minimum_net_rate": 2500.01,
                        "maximum_net_rate": 100000,
                    },
                    {"item_tax_template": "GST 28% - _TIRC", "minimum_net_rate": 100000.01},
                ],
            }
        ).insert()
        frappe.db.commit()  # nosemgrep

    @classmethod
    def teardown_class(cls):
        cls.hsn_code.delete()
        frappe.db.commit()  # nosemgrep
        super().teardown_class()

    def test_hsn_code_fills_taxes_with_price_range(self):
        form = self.open_form("Item")
        form.fill_fields({"gst_hsn_code": self.hsn_code.name})
        form.wait_for_row_count("taxes", 3)

        assert [
            (row["item_tax_template"], row.get("minimum_net_rate"), row.get("maximum_net_rate"))
            for row in form.doc()["taxes"]
        ] == [
            ("GST 5% - _TIRC", 0, 2500),
            ("GST 18% - _TIRC", 2500.01, 100000),
            ("GST 28% - _TIRC", 0, 0),
        ]
        assert not self.page_errors
