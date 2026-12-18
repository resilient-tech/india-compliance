import frappe
from erpnext.buying.doctype.purchase_order.mapper import make_subcontracting_order
from erpnext.controllers.subcontracting_controller import make_rm_stock_entry
from erpnext.manufacturing.doctype.job_card.mapper import make_subcontracting_po
from erpnext.subcontracting.doctype.subcontracting_order.subcontracting_order import (
    make_subcontracting_receipt,
)
from frappe.tests import IntegrationTestCase
from frappe.utils import getdate

from india_compliance.gst_india.utils.itc_04.itc_04_data import ITC04Query
from india_compliance.gst_india.utils.tests import (
    SUBCONTRACTING_INWARD_TEST_FG_ITEM,
    SUBCONTRACTING_INWARD_TEST_RM_ITEM,
    create_subcontracting_inward_data,
    create_subcontracting_inward_order,
    receive_customer_materials,
)

SUPPLIER_WAREHOUSE = "Finished Goods - _TIRC"
WORKSTATION = "ITC-04 Test Workstation"
OPERATION = "ITC-04 Test Operation"


class TestITC04CustomerJobWork(IntegrationTestCase):
    def test_customer_material_sent_to_job_worker_is_skipped(self):
        """The customer files ITC-04 for its own material, even when sent on to a job worker."""
        make_bom_with_subcontracted_operation()
        scio = create_subcontracting_inward_order()
        receive_customer_materials(scio)

        scio.reload()
        work_order = frappe.get_doc("Work Order", scio.make_work_order()[0])
        work_order.wip_warehouse = "Work In Progress - _TIRC"
        work_order.submit()

        sco = make_subcontracting_order_from_job_card(work_order)
        sent = frappe.new_doc("Stock Entry").update(make_rm_stock_entry(sco.name))
        sent.submit()
        received = make_subcontracting_receipt(sco.name)
        received.submit()

        itc04 = ITC04Query({"company": scio.company, "from_date": getdate(), "to_date": getdate()})
        self.assertNotIn(sent.name, get_invoice_nos(itc04.get_query_table_4_se()))
        self.assertNotIn(received.name, get_invoice_nos(itc04.get_query_table_5A_sr(), "original_invoice_no"))


def make_bom_with_subcontracted_operation():
    create_subcontracting_inward_data()
    frappe.db.set_single_value("Manufacturing Settings", "enable_operations_and_job_cards", 1)

    if not frappe.db.exists("Workstation", WORKSTATION):
        frappe.get_doc({"doctype": "Workstation", "workstation_name": WORKSTATION}).insert()

    if not frappe.db.exists("Operation", OPERATION):
        frappe.get_doc({"doctype": "Operation", "name": OPERATION, "workstation": WORKSTATION}).insert()

    bom = frappe.new_doc("BOM")
    bom.update(
        {
            "company": "_Test Indian Registered Company",
            "item": SUBCONTRACTING_INWARD_TEST_FG_ITEM,
            "quantity": 1,
            "with_operations": 1,
            "track_semi_finished_goods": 1,
            "is_default": 1,
            "currency": "INR",
        }
    )
    bom.append(
        "operations",
        {
            "operation": OPERATION,
            "workstation": WORKSTATION,
            "finished_good": SUBCONTRACTING_INWARD_TEST_FG_ITEM,
            "finished_good_qty": 1,
            "is_final_finished_good": 1,
            "is_subcontracted": 1,
            "time_in_mins": 60,
            "sequence_id": 1,
        },
    )
    bom.append("items", {"item_code": SUBCONTRACTING_INWARD_TEST_RM_ITEM, "qty": 1, "operation_row_id": 1})
    bom.insert()
    bom.submit()
    frappe.db.set_value(
        "Subcontracting BOM",
        {"finished_good": SUBCONTRACTING_INWARD_TEST_FG_ITEM},
        "finished_good_bom",
        bom.name,
    )


def make_subcontracting_order_from_job_card(work_order):
    job_card = frappe.get_doc("Job Card", {"work_order": work_order.name})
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
        item.schedule_date = getdate()
    po.insert()
    po.submit()

    sco = make_subcontracting_order(po.name)
    sco.supplier_warehouse = SUPPLIER_WAREHOUSE
    sco.insert()
    return sco.submit()


def get_invoice_nos(query, field="invoice_no"):
    return {row[field] for row in query.run(as_dict=True)}
