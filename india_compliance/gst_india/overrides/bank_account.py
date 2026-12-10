import frappe
from frappe import _

from india_compliance.gst_india.constants import IFSC_CODE


def validate(doc, method=None):
    if not doc.get("ifsc_code"):
        return

    doc.ifsc_code = doc.ifsc_code.strip().upper()

    if frappe.get_cached_value("Company", doc.company, "country") != "India":
        return

    if not IFSC_CODE.match(doc.ifsc_code):
        frappe.throw(
            _(
                "IFSC Code {0} is invalid. It should be 11 characters: 4 letters, 0, then 6 alphanumeric characters."
            ).format(frappe.bold(doc.ifsc_code)),
            title=_("Invalid IFSC Code"),
        )
