from copy import deepcopy

import frappe
from erpnext.controllers.subcontracting_controller import get_materials_from_supplier
from erpnext.subcontracting.doctype.subcontracting_order.subcontracting_order import (
    make_subcontracting_receipt,
)
from frappe.tests import IntegrationTestCase

from india_compliance.gst_india.overrides.test_subcontracting_transaction import (
    create_purchase_order,
    create_subcontracting_data,
    make_stock_transfer_entry,
)
from india_compliance.gst_india.utils.itc_04.itc_04_data import ITC04Query
from india_compliance.gst_india.utils.itc_04.itc_04_export import download_itc_04_json
from india_compliance.gst_india.utils.tests import SUBCONTRACTING_TEST_FINISHED_ITEM
from india_compliance.tests.erpnext_test_utils import (
    create_fiscal_year,
    create_subcontracting_order,
    get_rm_items,
)

SERVICE_ITEM = {
    "item_code": "Subcontracted Service Item 1",
    "qty": 10,
    "rate": 100,
    "fg_item": "Subcontracted Item SA2",
    "fg_item_qty": 10,
}

response = {
    "data": {
        "gstin": "24AAQCA8719H1ZC",
        "fp": "182024",
        "table5A": [
            {
                "ctin": "24AABCR6898M1ZN",
                "jw_stcd": "24",
                "items": [
                    {
                        "o_chnum": None,
                        "o_chdt": "10-01-2025",
                        "jw2_chdt": "10-01-2025",
                        "nat_jw": "Job Work",
                        "uqc": "NOS",
                        "qty": 10.0,
                        "desc": "Subcontracted Item SA2",
                    }
                ],
                "flag": "N",
            }
        ],
        "m2jw": [
            {
                "jw_stcd": "24",
                "itms": [
                    {
                        "uqc": "MTR",
                        "qty": 10.0,
                        "desc": "Subcontracted SRM Item 1",
                        "txval": 200.0,
                        "goods_ty": "8b",
                        "tx_i": 0.0,
                        "tx_c": 0.0,
                        "tx_s": 0.0,
                        "tx_cs": 0.0,
                    },
                ],
                "chnum": None,
                "chdt": "10-01-2025",
                "flag": "N",
            }
        ],
    },
    "filename": "ITC-04-Gov-24AAQCA8719H1ZC-182024.json",
    "has_invalid_data": False,
}


class TestITC04Export(IntegrationTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        create_fiscal_year("_Test Indian Registered Company", "2024-04-01", "2025-03-31")
        create_subcontracting_data()

        po = create_purchase_order(
            **SERVICE_ITEM,
            supplier_warehouse="Finished Goods - _TIRC",
            transaction_date="2025-01-07",
            do_no_submit=1,
        )
        po.schedule_date = "2025-01-10"
        po.save()
        po.submit()

        sco = create_subcontracting_order(po_name=po.name)

        rm_items = get_rm_items(sco.supplied_items)
        cls.se = make_stock_transfer_entry(sco_no=sco.name, rm_items=rm_items, do_not_submit=1)
        cls.se.posting_date = "2025-01-10"
        # a unit outside the GST list, reported through the GST UOM Map like GSTR-1
        cls.se.items[0].uom = "Meter"
        cls.se.set_posting_time = 1
        cls.se.save()
        cls.se.submit()

        cls.scr = make_subcontracting_receipt(sco.name)
        cls.scr.update({"posting_date": "2025-01-10", "set_posting_time": 1})
        cls.scr.save()

        cls.scr.append(
            "doc_references",
            {"link_doctype": "Stock Entry", "link_name": cls.se.name},
        )
        cls.scr.submit()

    def test_itc_04_export(self):
        data = download_itc_04_json(
            {
                "company": self.scr.company,
                "company_gstin": self.scr.company_gstin,
                "from_date": "2024-12-15",
                "to_date": "2025-02-20",
            }
        )
        expected = deepcopy(response)
        expected["data"]["table5A"][0]["items"][0]["o_chnum"] = self.se.name
        expected["data"]["m2jw"][0]["chnum"] = self.se.name
        self.assertDictEqual(expected, data)

        data = download_itc_04_json(
            {
                "company": self.scr.company,
                "company_gstin": self.scr.company_gstin,
                "from_date": "2024-05-15",
                "to_date": "2025-02-20",
            }
        )

        self.assertEqual(data["data"]["fp"], "192024")
        self.assertEqual(data["filename"], "ITC-04-Gov-24AAQCA8719H1ZC-192024.json")

    def test_export_follows_report_access(self):
        filters = {
            "company": self.scr.company,
            "company_gstin": self.scr.company_gstin,
            "from_date": "2024-12-15",
            "to_date": "2025-02-20",
        }
        user = frappe.get_doc(
            {
                "doctype": "User",
                "email": "itc-04-export@example.com",
                "first_name": "ITC-04 Export",
                "send_welcome_email": 0,
                "roles": [{"role": "Stock User"}],
            }
        ).insert(ignore_permissions=True)

        with self.set_user(user.name):
            data = download_itc_04_json(filters)
        self.assertEqual(data["data"]["m2jw"][0]["chnum"], self.se.name)

        # every document of a permitted company, none of another company
        for allow, value, permitted in (
            ("Company", self.scr.company, True),
            ("Supplier", "_Test Registered Composition Supplier", True),
            ("Company", "_Test Indian Unregistered Company", False),
        ):
            with self.subTest(allow=allow, value=value):
                user_permission = frappe.get_doc(
                    {"doctype": "User Permission", "user": user.name, "allow": allow, "for_value": value}
                ).insert(ignore_permissions=True)

                with self.set_user(user.name):
                    if permitted:
                        self.assertEqual(download_itc_04_json(filters), data)
                    else:
                        self.assertRaises(frappe.PermissionError, download_itc_04_json, filters)

                user_permission.delete(ignore_permissions=True)

        self.assertRaisesRegex(
            frappe.ValidationError,
            "Please select Company GSTIN",
            download_itc_04_json,
            {**filters, "company_gstin": None},
        )

        # not a role of the report
        user.set("roles", [{"role": "Sales User"}])
        user.save(ignore_permissions=True)
        with self.set_user(user.name):
            self.assertRaises(frappe.PermissionError, download_itc_04_json, filters)

    def test_table_5a_lists_raw_material_returned_by_job_worker(self):
        # dated after the export test's range, so the two tests do not see each other's documents
        po = create_purchase_order(
            **{**SERVICE_ITEM, "fg_item": SUBCONTRACTING_TEST_FINISHED_ITEM},
            supplier_warehouse="Finished Goods - _TIRC",
            transaction_date="2025-03-03",
            do_no_submit=1,
        )
        po.schedule_date = "2025-03-10"
        po.save()
        po.submit()

        sco = create_subcontracting_order(po_name=po.name)

        # each raw material on its own challan, a day apart
        challans = {}
        for day, rm_item in enumerate(get_rm_items(sco.supplied_items), start=10):
            challan = make_stock_transfer_entry(sco_no=sco.name, rm_items=[rm_item], do_not_submit=1)
            challan.update({"posting_date": f"2025-03-{day}", "set_posting_time": 1})
            challan.save()
            challan.submit()
            challans[rm_item["item_code"]] = challan.name

        # return, citing both challans
        frappe.flags.args = frappe._dict(
            subcontract_order=sco.name,
            rm_details=[row.name for row in sco.supplied_items],
            order_doctype=sco.doctype,
        )
        try:
            returned = get_materials_from_supplier(sco.name)
        finally:
            frappe.flags.args = None

        returned.update({"posting_date": "2025-03-12", "set_posting_time": 1})
        for challan in challans.values():
            returned.append("doc_references", {"link_doctype": "Stock Entry", "link_name": challan})
        returned.save()
        returned.submit()

        # report: each item once, under the challan that sent it
        filters = frappe._dict(
            company=sco.company,
            company_gstin=sco.company_gstin,
            from_date="2025-03-01",
            to_date="2025-03-31",
        )
        rows = ITC04Query(filters).get_table_5A_data()
        self.assertEqual(
            sorted((row.invoice_no, row.item_code, row.original_challan_no, row.qty) for row in rows),
            sorted(
                (returned.name, item.item_code, challans[item.item_code], item.qty) for item in returned.items
            ),
        )
        self.assertEqual(
            {(row.supplier_gstin, row.company_gstin, row.job_worker_state) for row in rows},
            {(sco.supplier_gstin, sco.company_gstin, "24-Gujarat")},
        )

        # export
        table_5a = download_itc_04_json(filters)["data"]["table5A"]
        self.assertEqual(
            [(row["ctin"], row["jw_stcd"], len(row["items"])) for row in table_5a],
            [(sco.supplier_gstin, "24", 1)] * len(challans),
        )

        # job worker in another state
        karnataka = "_Test Registered Supplier-Billing-3"
        frappe.db.set_value(
            "Stock Entry",
            returned.name,
            {
                "bill_from_address": karnataka,
                "bill_from_gstin": frappe.db.get_value("Address", karnataka, "gstin"),
            },
        )
        table_5a = download_itc_04_json(filters)["data"]["table5A"]
        self.assertEqual({row["jw_stcd"] for row in table_5a}, {"29"})

        # unregistered job worker
        for no_gstin in (None, ""):
            frappe.db.set_value("Stock Entry", returned.name, "bill_from_gstin", no_gstin)

            for company_gstin in (sco.company_gstin, None):
                query = ITC04Query(frappe._dict(filters, company_gstin=company_gstin))
                rows = query.get_table_5A_data()
                self.assertEqual(
                    {(row.invoice_no, row.job_worker_state) for row in rows},
                    {(returned.name, "29-Karnataka")},
                )
