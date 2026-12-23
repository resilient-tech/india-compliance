import random

import frappe
from frappe.model.document import Document
from frappe.utils import add_to_date, get_datetime_str, now_datetime

from india_compliance.gst_india.utils.e_invoice import mark_e_invoice_as_generated
from india_compliance.gst_india.utils.e_waybill import mark_e_waybill_as_generated
from india_compliance.gst_india.utils.tests import create_sales_invoice
from ui_tests.conftest import USER

# the desk shows e-Waybill actions only with the API on; the dummy secret never reaches the portal
E_WAYBILL_SETTINGS = {
    "enable_api": 1,
    "api_secret": "ui-test-api-secret",
    "enable_e_waybill": 1,
    "auto_generate_e_waybill": 0,
    "auto_cancel_e_waybill": 0,
}

E_INVOICE_SETTINGS = {
    **E_WAYBILL_SETTINGS,
    "enable_e_invoice": 1,
    "auto_generate_e_invoice": 0,
    "auto_cancel_e_invoice": 0,
}


def change_gst_settings(values: dict) -> dict:
    """Returns the values it replaced; pass them back to restore them."""
    previous = {key: frappe.db.get_single_value("GST Settings", key, cache=False) for key in values}
    frappe.db.set_single_value("GST Settings", values, update_modified=False)

    # the desk reads GST Settings from the boot, which frappe caches per user
    frappe.clear_cache(user=USER)
    frappe.db.commit()  # nosemgrep

    return previous


def create_sales_invoice_with_e_waybill(valid_for_hours: int) -> Document:
    invoice = create_sales_invoice(is_in_state=True)
    now = now_datetime()

    # what Mark as Generated sends, so nothing asks the portal
    mark_e_waybill_as_generated(
        invoice.doctype,
        invoice.name,
        {
            "ewaybill": str(random.randint(10**11, 10**12 - 1)),
            "e_waybill_date": get_datetime_str(now),
            "valid_upto": get_datetime_str(add_to_date(now, hours=valid_for_hours)),
        },
    )
    frappe.db.commit()  # nosemgrep

    return invoice.reload()


def create_sales_invoice_with_irn() -> Document:
    invoice = create_sales_invoice(is_in_state=True)

    mark_e_invoice_as_generated(
        invoice.doctype,
        invoice.name,
        {
            "irn": frappe.generate_hash(length=64),
            "ack_no": str(random.randint(10**14, 10**15 - 1)),
            "ack_dt": get_datetime_str(now_datetime()),
        },
    )
    frappe.db.commit()  # nosemgrep

    return invoice.reload()


def delete_sales_invoice(invoice: Document) -> None:
    # cancelled while its logs exist, so an IRN still reads as cancellable
    invoice.reload().cancel()

    for doctype, name in (("e-Waybill Log", invoice.ewaybill), ("e-Invoice Log", invoice.irn)):
        if name:
            frappe.delete_doc(doctype, name, force=True, ignore_permissions=True, delete_permanently=True)

    frappe.delete_doc(
        invoice.doctype, invoice.name, force=True, ignore_permissions=True, delete_permanently=True
    )
    frappe.db.commit()  # nosemgrep
