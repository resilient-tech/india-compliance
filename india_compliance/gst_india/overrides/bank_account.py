import frappe
from frappe import _

from india_compliance.gst_india.constants import IFSC_CODE


def validate(doc, method=None):
    if not doc.get("ifsc_code"):
        return

    # Validate whenever an IFSC is recorded, including party bank accounts
    # (which have no company): the field only holds Indian IFSC codes, and
    # empty values stay allowed so existing records are not blocked on save
    doc.ifsc_code = doc.ifsc_code.strip().upper()

    if not IFSC_CODE.match(doc.ifsc_code):
        frappe.throw(
            _(
                "IFSC Code {0} is invalid. It should be 11 characters: 4 letters, 0, then 6 alphanumeric characters."
            ).format(frappe.bold(doc.ifsc_code)),
            title=_("Invalid IFSC Code"),
        )
