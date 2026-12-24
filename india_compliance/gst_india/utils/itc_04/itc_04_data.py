# Copyright (c) 2024, Resilient Tech and contributors
# For license information, please see license.txt

from collections import defaultdict
from functools import cached_property

import frappe
from frappe.query_builder import Case
from frappe.query_builder.functions import Date, IfNull
from frappe.utils import getdate
from pypika import Order
from pypika.functions import NullIf
from pypika.terms import Tuple, ValueWrapper


class ITC04Query:
    def __init__(self, filters=None):
        """Initialize the ITC04Query with optional filters."""
        self.filters = frappe._dict(filters or {})

        self.ref_doc = frappe.qb.DocType("Dynamic Link")
        self.se = frappe.qb.DocType("Stock Entry")
        self.se_item = frappe.qb.DocType("Stock Entry Detail")
        self.sr = frappe.qb.DocType("Subcontracting Receipt")
        self.sr_item = frappe.qb.DocType("Subcontracting Receipt Item")
        self.se_doctype = ValueWrapper("Stock Entry")
        self.sr_doctype = ValueWrapper("Subcontracting Receipt")

    def get_base_query_table_4(self, doc, doc_item):
        """Construct the base query for Table-4."""
        item = frappe.qb.DocType("Item")

        query = (
            frappe.qb.from_(doc)
            .inner_join(doc_item)
            .on(doc.name == doc_item.parent)
            .left_join(item)
            .on(doc_item.item_code == item.name)
            .select(
                IfNull(doc_item.item_code, doc_item.item_name).as_("item_code"),
                doc_item.qty,
                doc_item.gst_hsn_code,
                doc.supplier,
                doc.name.as_("invoice_no"),
                doc.posting_date,
                doc.is_return,
                IfNull(doc.place_of_supply, "").as_("place_of_supply"),
                doc.base_grand_total.as_("invoice_total"),
                IfNull(doc_item.description, "").as_("description"),
                IfNull(doc_item.gst_treatment, "Not Defined").as_("gst_treatment"),
                (doc_item.cgst_rate + doc_item.sgst_rate + doc_item.igst_rate).as_("gst_rate"),
                doc_item.cgst_rate,
                doc_item.sgst_rate,
                doc_item.igst_rate,
                doc_item.taxable_value,
                doc_item.cgst_amount,
                doc_item.sgst_amount,
                doc_item.igst_amount,
                doc_item.cess_amount,
                doc_item.cess_non_advol_amount,
                (doc_item.cess_amount + doc_item.cess_non_advol_amount).as_("total_cess_amount"),
                (
                    doc_item.cgst_amount
                    + doc_item.sgst_amount
                    + doc_item.igst_amount
                    + doc_item.cess_amount
                    + doc_item.cess_non_advol_amount
                ).as_("total_tax"),
                (
                    doc_item.taxable_value
                    + doc_item.cgst_amount
                    + doc_item.sgst_amount
                    + doc_item.igst_amount
                    + doc_item.cess_amount
                    + doc_item.cess_non_advol_amount
                ).as_("total_amount"),
                Case().when(item.is_fixed_asset == 1, "Capital Goods").else_("Inputs").as_("item_type"),
            )
            .where(doc.docstatus == 1)
            .orderby(doc.name, order=Order.desc)
        )
        query = self.get_query_with_common_filters(query, doc)

        return query

    def get_query_table_4_se(self):
        """
        Construct the query for Table-4 Stock Entry.
        - Table-4 is for goods sent to job worker.
        - This query is for Stock Entry with purpose "Send to Subcontractor".
        """

        query = (
            self.get_base_query_table_4(self.se, self.se_item)
            .select(
                self.se_item.uom,
                self.se.bill_to_gstin.as_("supplier_gstin"),
                self.se.bill_from_gstin.as_("company_gstin"),
                self.se_doctype.as_("invoice_type"),
            )
            .where(IfNull(self.se.bill_to_gstin, "") != self.se.bill_from_gstin)
            .where(self.se.purpose == "Send to Subcontractor")
        )
        query = self.exclude_customer_goods_sent(query)

        if self.filters.company_gstin:
            query = query.where(self.se.bill_from_gstin == self.filters.company_gstin)

        return query

    def get_query_table_4_sr(self):
        """
        Construct the query for Table-4 Subcontracting Receipt.
        - Table-4 is for goods sent to job worker.
        - This query is for Subcontracting Receipt Returns.
        """
        query = (
            self.get_base_query_table_4(self.sr, self.sr_item)
            .select(
                self.sr_item.stock_uom.as_("uom"),
                self.sr.company_gstin,
                self.sr.supplier_gstin,
                self.sr_doctype.as_("invoice_type"),
            )
            .where(IfNull(self.sr.supplier_gstin, "") != self.sr.company_gstin)
            .where(self.sr.is_return == 1)
        )
        query = self.exclude_customer_goods_received(query)

        if self.filters.company_gstin:
            query = query.where(self.sr.company_gstin == self.filters.company_gstin)

        return query

    def get_base_query_table_5A(self, doc, doc_item, ref_doc):
        """Construct the base query for Table-5A."""
        query = (
            frappe.qb.from_(doc)
            .inner_join(doc_item)
            .on(doc.name == doc_item.parent)
            .left_join(ref_doc)
            .on(ref_doc.parent == doc.name)
            .select(
                IfNull(doc_item.item_code, doc_item.item_name).as_("item_code"),
                doc_item.qty,
                IfNull(doc_item.description, "").as_("description"),
                doc_item.gst_hsn_code,
                IfNull(doc.supplier, "").as_("supplier"),
                doc.posting_date,
                doc.is_return,
                IfNull(doc.place_of_supply, "").as_("place_of_supply"),
                doc.base_grand_total.as_("invoice_total"),
                IfNull(doc_item.gst_treatment, "Not Defined").as_("gst_treatment"),
                ref_doc.link_doctype.as_("original_challan_invoice_type"),
                IfNull(ref_doc.link_name, "").as_("original_challan_no"),
                self.get_challan_date_query(ref_doc).as_("original_challan_date"),
            )
            .where(doc.docstatus == 1)
            .orderby(doc.name, order=Order.desc)
        )

        query = self.get_query_with_common_filters(query, doc)

        return query

    def get_query_table_5A_se(self):
        """
        Construct the query for Table-5A Stock Entry.
        - Table-5A is for goods received from job worker.
        - This query is for Stock Entry Returns.
        """
        query = (
            self.get_base_query_table_5A(self.se, self.se_item, self.ref_doc)
            .select(
                IfNull(self.se.name, "").as_("invoice_no"),
                self.se_item.uom,
                # on a return the job worker bills from and the company bills to
                self.se.bill_from_gstin.as_("supplier_gstin"),
                self.se.bill_to_gstin.as_("company_gstin"),
                self.se_doctype.as_("invoice_type"),
            )
            .where(IfNull(self.se.bill_from_gstin, "") != IfNull(self.se.bill_to_gstin, ""))
            .where(self.se.is_return == 1)
            .where(self.se.purpose == "Material Transfer")
        )
        query = self.exclude_customer_goods_sent(query)

        if self.filters.company_gstin:
            query = query.where(self.se.bill_to_gstin == self.filters.company_gstin)

        return query

    def get_query_table_5A_sr(self):
        """
        Construct the query for Table-5A Subcontracting Receipt.
        - Table-5A is for goods received from job worker.
        - This query is for Subcontracting Receipt.
        """
        query = (
            self.get_base_query_table_5A(self.sr, self.sr_item, self.ref_doc)
            .select(
                IfNull(self.sr.supplier_delivery_note, "").as_("invoice_no"),
                self.sr.name.as_("original_invoice_no"),
                self.sr_item.stock_uom.as_("uom"),
                self.sr.company_gstin,
                self.sr.supplier_gstin,
                self.sr_doctype.as_("invoice_type"),
            )
            .where(IfNull(self.sr.supplier_gstin, "") != self.sr.company_gstin)
            .where(self.sr.is_return == 0)
        )
        query = self.exclude_customer_goods_received(query)

        if self.filters.company_gstin:
            query = query.where(self.sr.company_gstin == self.filters.company_gstin)

        return query

    def exclude_customer_goods_sent(self, query):
        """Skip the customer's goods sent to a job worker for a Subcontracting Inward Order."""
        if not self.customer_job_work.goods_sent:
            return query

        sent = Tuple(IfNull(self.se.subcontracting_order, ""), self.se_item.item_code)
        return query.where(sent.notin([Tuple(*row) for row in self.customer_job_work.goods_sent]))

    def exclude_customer_goods_received(self, query):
        """Skip the customer's goods received back, with their scrap, for a Subcontracting Inward Order."""
        if not self.customer_job_work.job_cards:
            return query

        finished_good_row = self.sr_item.as_("finished_good_row")
        job_card = IfNull(NullIf(self.sr_item.job_card, ""), finished_good_row.job_card)

        return (
            query.left_join(finished_good_row)
            .on(finished_good_row.name == self.sr_item.reference_name)
            .where(IfNull(job_card, "").notin(self.customer_job_work.job_cards))
        )

    @cached_property
    def customer_job_work(self):
        """
        Subcontracted Job Cards of Subcontracting Inward Work Orders that make the customer's goods,
        and the (Subcontracting Order, item) pairs of the customer's goods sent for them.

        A step makes the customer's goods when any of its inputs is customer-provided
        or made by an earlier step from the customer's goods. The last step always does:
        it makes the inward order's finished good.
        """
        job_cards = self.get_inward_job_cards()
        if not job_cards:
            return frappe._dict(job_cards=[], goods_sent=set())

        customer_goods_at, customer_steps = self.get_customer_steps(
            {row.work_order: row.production_item for row in job_cards}
        )
        step_of = {row.name: (row.work_order, row.operation_row_id) for row in job_cards}
        orders = frappe.get_all(
            "Subcontracting Order Item",
            filters={"job_card": ("in", list(step_of))},
            fields=["parent", "job_card"],
        )

        return frappe._dict(
            job_cards=[name for name, step in step_of.items() if step in customer_steps],
            goods_sent={
                (row.parent, item_code)
                for row in orders
                for item_code in customer_goods_at.get(step_of[row.job_card], ())
            },
        )

    def get_inward_job_cards(self):
        job_card = frappe.qb.DocType("Job Card")
        work_order = frappe.qb.DocType("Work Order")

        query = (
            frappe.qb.from_(job_card)
            .inner_join(work_order)
            .on(job_card.work_order == work_order.name)
            .select(
                job_card.name,
                job_card.work_order,
                job_card.operation_row_id,
                work_order.production_item,
            )
            .where(job_card.is_subcontracted == 1)
            .where(IfNull(work_order.subcontracting_inward_order, "") != "")
        )
        if self.filters.company:
            query = query.where(work_order.company == self.filters.company)

        return query.run(as_dict=True)

    def get_customer_steps(self, production_items):
        """
        The customer's goods known at each (Work Order, step), and the steps that make the customer's goods.
        Customer-provided items are the customer's from the start; a step's output, once that step is done.
        """
        filters = {"parent": ("in", list(production_items))}
        inputs = defaultdict(list)
        customer_goods = defaultdict(set)
        for row in frappe.get_all(
            "Work Order Item",
            filters=filters,
            fields=["parent", "item_code", "operation", "operation_row_id", "is_customer_provided_item"],
        ):
            # like the Job Card, a row without a step ID belongs to the steps with its operation
            inputs[(row.parent, row.operation_row_id or row.operation)].append(row)
            if row.is_customer_provided_item:
                customer_goods[row.parent].add(row.item_code)

        customer_goods_at, customer_steps = {}, set()
        for step in frappe.get_all(
            "Work Order Operation",
            filters=filters,
            fields=["parent", "idx", "operation", "finished_good"],
            order_by="parent, idx",
        ):
            key = (step.parent, step.idx)
            goods = customer_goods[step.parent]
            # all of them: a phantom kit's materials are sent with the step but belong to no step
            customer_goods_at[key] = set(goods)

            step_inputs = inputs[key] + inputs[(step.parent, step.operation)]
            if (
                any(row.item_code in goods for row in step_inputs)
                or step.finished_good == production_items[step.parent]
            ):
                customer_steps.add(key)
                if step.finished_good:
                    goods.add(step.finished_good)

        return customer_goods_at, customer_steps

    def get_query_with_common_filters(self, query, doc):
        """Apply common filters to the query."""
        if self.filters.company:
            query = query.where(doc.company == self.filters.company)

        if self.filters.from_date:
            query = query.where(Date(doc.posting_date) >= getdate(self.filters.from_date))

        if self.filters.to_date:
            query = query.where(Date(doc.posting_date) <= getdate(self.filters.to_date))

        return query

    def get_challan_date_query(self, ref_doc):
        se_doc = frappe.qb.DocType("Stock Entry")
        sr_doc = frappe.qb.DocType("Subcontracting Receipt")

        return frappe.qb.from_(se_doc).select(se_doc.posting_date).where(
            (se_doc.name == ref_doc.link_name) & (ref_doc.link_doctype == "Stock Entry")
        ) + frappe.qb.from_(sr_doc).select(sr_doc.posting_date).where(
            (sr_doc.name == ref_doc.link_name) & (ref_doc.link_doctype == "Subcontracting Receipt")
        )
