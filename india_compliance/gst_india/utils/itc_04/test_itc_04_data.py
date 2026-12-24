import frappe
from erpnext.buying.doctype.purchase_order.mapper import make_subcontracting_order
from erpnext.controllers.subcontracting_controller import make_rm_stock_entry
from erpnext.manufacturing.doctype.job_card.mapper import make_subcontracting_po
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.subcontracting.doctype.subcontracting_order.subcontracting_order import (
    make_subcontracting_receipt,
)
from frappe.tests import IntegrationTestCase
from frappe.utils import getdate

from india_compliance.gst_india.overrides.test_subcontracting_transaction import make_item
from india_compliance.gst_india.utils.itc_04.itc_04_data import ITC04Query
from india_compliance.gst_india.utils.tests import (
    SUBCONTRACTING_INWARD_TEST_CUSTOMER_WAREHOUSE,
    SUBCONTRACTING_INWARD_TEST_FG_ITEM,
    SUBCONTRACTING_INWARD_TEST_RM_ITEM,
    create_subcontracting_inward_data,
    create_subcontracting_inward_order,
    receive_customer_materials,
)
from india_compliance.tests.erpnext_test_utils import make_bom

COMPANY = "_Test Indian Registered Company"
STORES = "Stores - _TIRC"
SUPPLIER_WAREHOUSE = "Finished Goods - _TIRC"
WORKSTATION = "ITC-04 Test Workstation"


class TestITC04CustomerJobWork(IntegrationTestCase):
    def setUp(self):
        create_subcontracting_inward_data()
        frappe.db.set_single_value("Manufacturing Settings", "enable_operations_and_job_cards", 1)
        if not frappe.db.exists("Workstation", WORKSTATION):
            frappe.get_doc({"doctype": "Workstation", "workstation_name": WORKSTATION}).insert()

    def test_customer_material_sent_to_job_worker_is_skipped(self):
        """The customer's material and the scrap made from it are the customer's."""
        scrap = make_item("ITC-04 Scrap", {"is_stock_item": 1}).name
        straightening_bom = make_bom(
            item=SUBCONTRACTING_INWARD_TEST_FG_ITEM,
            raw_materials=[SUBCONTRACTING_INWARD_TEST_RM_ITEM],
            currency="INR",
            company=COMPANY,
            do_not_submit=True,
        )
        straightening_bom.append(
            "secondary_items", {"item_code": scrap, "stock_qty": 1, "secondary_item_type": "Scrap"}
        )
        straightening_bom.submit()
        # after the BOM, which caps scrap cost at the customer material's zero cost
        frappe.db.set_value("Item", scrap, "valuation_rate", 1)
        straightening = make_step(
            "Straightening", SUBCONTRACTING_INWARD_TEST_FG_ITEM, is_final=1, is_subcontracted=1
        )
        straightening["bom_no"] = straightening_bom.name
        make_inward_bom([straightening], [(SUBCONTRACTING_INWARD_TEST_RM_ITEM, 1)])
        sent, received = subcontract_step(make_inward_work_order(), "Straightening")

        self.assertIn(scrap, [row.item_code for row in received.items])
        self.assertNotIn(sent.name, get_goods_sent())
        self.assertNotIn(received.name, get_goods_received())

    def test_customer_goods_made_in_house_are_skipped(self):
        """Bars rolled in-house from the customer's billets are the customer's."""
        rolled_bar = make_item("ITC-04 Rolled Bar", {"is_stock_item": 1, "valuation_rate": 10}).name
        make_inward_bom(
            [
                make_step("Rolling", rolled_bar),
                make_step(
                    "Straightening", SUBCONTRACTING_INWARD_TEST_FG_ITEM, is_final=1, is_subcontracted=1
                ),
            ],
            [(SUBCONTRACTING_INWARD_TEST_RM_ITEM, 1), (rolled_bar, 2)],
        )
        work_order = make_inward_work_order()
        finish_step(work_order, "Rolling")
        sent, received = subcontract_step(work_order, "Straightening")

        self.assertNotIn(sent.name, get_goods_sent())
        self.assertNotIn(received.name, get_goods_received())

    def test_company_goods_sent_for_customer_job_are_reported(self):
        """The company's own brackets, coated by the job worker for a customer's job, stay in its ITC-04."""
        bracket = make_company_item("ITC-04 Bracket")
        coated_bracket = make_item(
            "ITC-04 Coated Bracket", {"is_stock_item": 1, "is_sub_contracted_item": 1}
        ).name
        make_bom(item=coated_bracket, raw_materials=[bracket], currency="INR", company=COMPANY)
        frappe.get_doc(
            {
                "doctype": "Subcontracting BOM",
                "finished_good": coated_bracket,
                "service_item": make_item("ITC-04 Coating Service", {"is_stock_item": 0}).name,
                "is_active": 1,
            }
        ).insert()
        make_inward_bom(
            [
                make_step("Coating", coated_bracket, is_subcontracted=1),
                make_step("Assembly", SUBCONTRACTING_INWARD_TEST_FG_ITEM, is_final=1),
            ],
            [(bracket, 1), (coated_bracket, 2), (SUBCONTRACTING_INWARD_TEST_RM_ITEM, 2)],
        )
        sent, received = subcontract_step(make_inward_work_order(), "Coating")

        self.assertIn(sent.name, get_goods_sent())
        self.assertIn(received.name, get_goods_received())

    def test_customer_material_assigned_by_operation_is_skipped(self):
        """Customer material linked to its step by operation name, not step ID, is the customer's."""
        lubricant = make_company_item("ITC-04 Lubricant")
        make_inward_bom(
            [make_step("Straightening", SUBCONTRACTING_INWARD_TEST_FG_ITEM, is_final=1, is_subcontracted=1)],
            [(lubricant, 1), (SUBCONTRACTING_INWARD_TEST_RM_ITEM, "Straightening")],
        )
        sent, _ = subcontract_step(make_inward_work_order(), "Straightening")

        self.assertEqual(get_items_sent(sent.name), [lubricant])

    def test_company_goods_sent_for_skipped_semi_finished_goods_are_reported(self):
        """With semi-finished goods skipped, the company's cartons stay in and the customer's goods don't."""
        carton = make_company_item("ITC-04 Carton")
        make_inward_bom(
            [
                make_step("Rolling", None),
                make_step("Packing", SUBCONTRACTING_INWARD_TEST_FG_ITEM, is_final=1, is_subcontracted=1),
            ],
            [(SUBCONTRACTING_INWARD_TEST_RM_ITEM, 1), (carton, 2)],
            skip_semi_finished_goods=1,
        )
        work_order = make_inward_work_order()
        finish_step(work_order, "Rolling")
        sent, received = subcontract_step(work_order, "Packing")

        self.assertEqual(get_items_sent(sent.name), [carton])
        self.assertNotIn(received.name, get_goods_received())


def make_step(operation, finished_good, is_final=0, is_subcontracted=0):
    operation = f"ITC-04 {operation}"
    if not frappe.db.exists("Operation", operation):
        frappe.get_doc({"doctype": "Operation", "name": operation, "workstation": WORKSTATION}).insert()

    return {
        "operation": operation,
        "workstation": WORKSTATION,
        "finished_good": finished_good,
        "finished_good_qty": 1,
        "is_final_finished_good": is_final,
        "is_subcontracted": is_subcontracted,
        "time_in_mins": 60,
        "source_warehouse": SUBCONTRACTING_INWARD_TEST_CUSTOMER_WAREHOUSE,
        "fg_warehouse": STORES,
        "skip_material_transfer": 1,
    }


def make_company_item(item_code):
    item_code = make_item(item_code, {"is_stock_item": 1, "valuation_rate": 10}).name
    make_stock_entry(item_code=item_code, target=STORES, qty=10, basic_rate=10, company=COMPANY)
    return item_code


def make_inward_bom(steps, items, skip_semi_finished_goods=0):
    """A semi-finished goods BOM for the inward finished good; items are (item_code, step number or operation)."""
    bom = frappe.new_doc("BOM")
    bom.update(
        {
            "company": COMPANY,
            "item": SUBCONTRACTING_INWARD_TEST_FG_ITEM,
            "quantity": 1,
            "with_operations": 1,
            "track_semi_finished_goods": 1,
            "skip_semi_finished_goods": skip_semi_finished_goods,
            "is_default": 1,
            "currency": "INR",
        }
    )
    for idx, step in enumerate(steps, start=1):
        bom.append("operations", {**step, "sequence_id": idx})
    for item_code, step in items:
        step = {"operation": f"ITC-04 {step}"} if isinstance(step, str) else {"operation_row_id": step}
        bom.append("items", {"item_code": item_code, "qty": 1, **step})
    bom.insert()
    bom.submit()

    frappe.db.set_value(
        "Subcontracting BOM",
        {"finished_good": SUBCONTRACTING_INWARD_TEST_FG_ITEM},
        "finished_good_bom",
        bom.name,
    )


def make_inward_work_order():
    scio = create_subcontracting_inward_order()
    receive_customer_materials(scio)
    scio.reload()

    work_order = frappe.get_doc("Work Order", scio.make_work_order()[0])
    work_order.wip_warehouse = "Work In Progress - _TIRC"
    for item in work_order.required_items:
        if not item.is_customer_provided_item:
            item.source_warehouse = STORES
    return work_order.submit()


def get_job_card(work_order, operation):
    return frappe.get_doc("Job Card", {"work_order": work_order.name, "operation": f"ITC-04 {operation}"})


def finish_step(work_order, operation):
    job_card = get_job_card(work_order, operation)
    job_card.append(
        "time_logs",
        {
            "from_time": "2025-01-01 08:00:00",
            "to_time": "2025-01-01 09:00:00",
            "completed_qty": job_card.for_quantity,
        },
    )
    job_card.submit()
    frappe.get_doc(job_card.make_stock_entry_for_semi_fg_item()).submit()


def subcontract_step(work_order, operation):
    """Send the step to a job worker and receive it back."""
    job_card = get_job_card(work_order, operation)
    job_card.submit()

    po = frappe.get_doc(make_subcontracting_po(job_card.name))
    po.update(
        {
            "supplier": "_Test Registered Supplier",
            "supplier_warehouse": SUPPLIER_WAREHOUSE,
            "schedule_date": getdate(),
        }
    )
    for item in po.items:
        item.update({"schedule_date": getdate(), "rate": 100})
    po.insert()
    po.submit()

    sco = make_subcontracting_order(po.name)
    sco.supplier_warehouse = SUPPLIER_WAREHOUSE
    sco.insert()
    sco.submit()

    sent = frappe.new_doc("Stock Entry").update(make_rm_stock_entry(sco.name))
    sent.submit()
    received = make_subcontracting_receipt(sco.name)
    received.insert()
    received.get_secondary_items()
    received.submit()
    return sent, received


def get_itc04_query():
    return ITC04Query({"company": COMPANY, "from_date": getdate(), "to_date": getdate()})


def get_goods_sent():
    return {row.invoice_no for row in get_itc04_query().get_query_table_4_se().run(as_dict=True)}


def get_items_sent(stock_entry):
    rows = get_itc04_query().get_query_table_4_se().run(as_dict=True)
    return [row.item_code for row in rows if row.invoice_no == stock_entry]


def get_goods_received():
    return {row.original_invoice_no for row in get_itc04_query().get_query_table_5A_sr().run(as_dict=True)}
