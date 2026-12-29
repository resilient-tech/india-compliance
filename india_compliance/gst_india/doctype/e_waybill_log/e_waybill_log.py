# Copyright (c) 2022, Resilient Tech and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from india_compliance.gst_india.constants import CUSTOM_ADDRESS_FIELDS_DOCTYPES
from india_compliance.gst_india.utils import load_doc, send_updated_doc
from india_compliance.gst_india.utils.custom_transaction_controller import set_gstin_fields_for_e_waybill
from india_compliance.gst_india.utils.e_waybill import _fetch_e_waybill_data


class eWaybillLog(Document):
    def before_print(self, print_settings=None):
        if self.data and self.is_latest_data:
            return

        doc = frappe.get_doc(self.reference_doctype, self.reference_name)
        if doc.doctype in CUSTOM_ADDRESS_FIELDS_DOCTYPES:
            set_gstin_fields_for_e_waybill(doc)

        _fetch_e_waybill_data(doc, self)
        send_updated_doc(self)
        frappe.msgprint(_("Fetched latest e-Waybill data"), alert=True, indicator="green")


@frappe.whitelist(methods=["POST"])
def fetch_latest_data(log_name: str):
    log = load_doc("e-Waybill Log", log_name, "read")
    doc = load_doc(log.reference_doctype, log.reference_name, "print")
    _fetch_e_waybill_data(doc, log)
    send_updated_doc(log)
