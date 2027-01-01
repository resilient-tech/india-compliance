import frappe
from erpnext.accounts.services.advances import get_amount_to_allocate
from erpnext.accounts.services.payment_schedule import PaymentScheduleService
from frappe import _, bold
from frappe.model.meta import get_field_precision
from frappe.utils import flt, fmt_money

from india_compliance.gst_india.overrides.payment_entry import (
    get_proportionate_tax,
    get_taxes_summary,
)
from india_compliance.gst_india.overrides.transaction import (
    ignore_gst_validations,
    validate_backdated_transaction,
    validate_transaction,
)
from india_compliance.gst_india.overrides.unreconcile_payment import (
    reverse_gst_adjusted_against_payment_entry,
)
from india_compliance.gst_india.utils import (
    are_goods_supplied,
    get_changed_fields,
    is_api_enabled,
    run_after_response_or_enqueue,
    update_dashboard_with_gst_logs,
    validate_invoice_number,
)
from india_compliance.gst_india.utils.e_invoice import (
    auto_generate_e_invoice,
    before_invoice_cancel,
    get_e_invoice_info,
    validate_fields_and_set_status_for_e_invoice,
)
from india_compliance.gst_india.utils.e_waybill import (
    _get_e_waybill_threshold,
    generate_e_waybill,
    get_e_waybill_info,
)
from india_compliance.gst_india.utils.transaction_data import (
    validate_unique_hsn_and_uom,
)


class SalesInvoice:
    # for the Get Advances Received button, which runs no doc event
    @frappe.whitelist()
    def set_advances(self):
        super().set_advances()
        leave_room_for_gst_in_advances(self)

    # for Allocate Advances Automatically, which fills the rows again on every save
    def calculate_taxes_and_totals_with_advances(self):
        super().calculate_taxes_and_totals_with_advances()

        if self.should_allocate_advances() and leave_room_for_gst_in_advances(self):
            self.calculate_taxes_and_totals()


def onload(doc, method=None):
    if not doc.get("ewaybill"):
        if doc.gst_category == "Overseas" and is_e_waybill_applicable(doc):
            doc.set_onload("shipping_address_in_india", is_shipping_address_in_india(doc))

        if not doc.get("irn"):
            return

    gst_settings = frappe.get_cached_doc("GST Settings")

    if not is_api_enabled(gst_settings):
        return

    if gst_settings.enable_e_waybill and doc.ewaybill and (e_waybill_info := get_e_waybill_info(doc)):
        doc.set_onload("e_waybill_info", e_waybill_info)

    if gst_settings.enable_e_invoice and doc.irn and (e_invoice_info := get_e_invoice_info(doc)):
        doc.set_onload("e_invoice_info", e_invoice_info)


def validate(doc, method=None):
    if validate_transaction(doc) is False:
        return

    gst_settings = frappe.get_cached_doc("GST Settings")

    validate_invoice_number(doc)
    validate_credit_debit_note(doc)
    validate_fields_and_set_status_for_e_invoice(doc, gst_settings)
    validate_unique_hsn_and_uom(doc)
    validate_port_address(doc)
    set_and_validate_advances_with_gst(doc)
    set_e_waybill_status(doc, gst_settings)


def validate_credit_debit_note(doc):
    if doc.is_return and doc.is_debit_note:
        frappe.throw(
            _(
                "You have selected both 'Is Return' and 'Is Rate Adjustment Entry'. You can select only one of them."
            ),
            title=_("Invalid Options Selected"),
        )


def validate_port_address(doc):
    if (
        doc.gst_category != "Overseas"
        or not is_e_waybill_applicable(doc)
        or doc.port_address
        or is_shipping_address_in_india(doc)
    ):
        return

    label = doc.meta.get_label("port_address")

    frappe.msgprint(
        _(
            "{0} must be specified for generating e-Waybills against export of goods"
            " (if Shipping Address is not in India)"
        ).format(frappe.bold(label)),
        title=_("{0} Not Set").format(label),
        indicator="yellow",
    )


def is_shipping_address_in_india(doc):
    if doc.shipping_address_name and (
        frappe.db.get_value("Address", doc.shipping_address_name, "country") == "India"
    ):
        return True


def on_submit(doc, method=None):
    # Check to validate_backdated_transaction
    if ignore_gst_validations(doc):
        return

    validate_backdated_transaction(doc)

    # Checks to validate generation of e-Invoice
    if validate_transaction(doc) is False:
        return

    gst_settings = frappe.get_cached_doc("GST Settings")
    if not is_api_enabled(gst_settings):
        return

    if auto_generate_e_invoice(doc, gst_settings):
        return

    if (
        gst_settings.auto_generate_e_waybill
        and doc.e_waybill_status == "Pending"
        and not doc.is_debit_note
        and not doc.is_return
    ):
        run_after_response_or_enqueue(
            generate_e_waybill, doc, _("e-Waybill generation failed"), doctype=doc.doctype, docname=doc.name
        )


def before_cancel(doc, method=None):
    before_invoice_cancel(doc)

    if ignore_gst_validations(doc):
        return

    validate_backdated_transaction(doc, action="cancel")
    payment_references = frappe.get_all(
        "Payment Entry Reference",
        filters={
            "reference_doctype": doc.doctype,
            "reference_name": doc.name,
            "docstatus": 1,
        },
        fields=["name as voucher_detail_no", "parent as payment_name"],
    )

    if not payment_references:
        return

    for reference in payment_references:
        reverse_gst_adjusted_against_payment_entry(reference.voucher_detail_no, reference.payment_name)


def is_e_waybill_applicable(doc, gst_settings=None):
    if not gst_settings:
        gst_settings = frappe.get_cached_doc("GST Settings")

    if (
        not gst_settings.enable_e_waybill
        or doc.is_out_of_scope_of_gst
        or doc.ewaybill
        or not are_goods_supplied(doc)
    ):
        return False

    threshold = _get_e_waybill_threshold(doc, gst_settings)

    if threshold is None:
        return False

    return abs(doc.base_grand_total) >= threshold


def validate_shipping_fields_after_submit(doc, method=None):
    if ignore_gst_validations(doc) or not get_changed_fields(
        doc, ("port_code", "shipping_bill_number", "shipping_bill_date")
    ):
        return

    # GSTR-1 reports the shipping bill, so a filed period stays closed and saved data is rebuilt
    validate_backdated_transaction(doc, action="update")


def on_update_after_submit(doc, method=None):
    if not doc.has_value_changed("group_same_items") or ignore_gst_validations(doc):
        return

    if doc.ewaybill or doc.irn:
        frappe.msgprint(
            _(
                "You have already generated e-Waybill/e-Invoice for this document."
                " This could result in mismatch of item details in e-Waybill/e-Invoice with print format.",
            ),
            title="Possible Inconsistent Item Details",
            indicator="orange",
        )


def get_dashboard_data(data):
    return update_dashboard_with_gst_logs(
        "Sales Invoice", data, "e-Waybill Log", "e-Invoice Log", "Integration Request"
    )


def set_e_waybill_status(doc, gst_settings=None):
    if doc.docstatus != 1 or doc.e_waybill_status:
        return

    e_waybill_status = "Not Applicable"

    if is_e_waybill_applicable(doc, gst_settings):
        e_waybill_status = "Pending"

    if doc.ewaybill:
        e_waybill_status = "Manually Generated"

    doc.update({"e_waybill_status": e_waybill_status})


def leave_room_for_gst_in_advances(doc):
    """Returns True if an advance has GST, as only then the rows are allocated again."""
    if not doc.advances:
        return False

    taxes = get_taxes_summary(doc.company, doc.advances)
    if not taxes:
        return False

    precision = get_party_account_precision(doc)
    smallest_unit = 10**-precision
    balance = flt(get_amount_to_allocate(doc), precision)

    for advance in doc.advances:
        tax_row = taxes.get(advance.reference_name)
        share = 1
        if tax_row and tax_row.taxable_amount:
            share = tax_row.taxable_amount / (tax_row.taxable_amount + tax_row.tax_amount)

        # GST is rounded for each account, so the exact amount can be a unit above the plain share
        allocated_amount = min(advance.advance_amount, flt(balance * share + smallest_unit, precision))
        tax_amount = get_gst_on_advance(tax_row, allocated_amount, doc)
        while flt(allocated_amount + tax_amount - balance, precision) > 0:
            allocated_amount = flt(allocated_amount - smallest_unit, precision)
            tax_amount = get_gst_on_advance(tax_row, allocated_amount, doc)

        advance.allocated_amount = allocated_amount
        balance = flt(balance - allocated_amount - tax_amount, precision)

    return True


def set_and_validate_advances_with_gst(doc):
    if not doc.advances:
        return

    taxes = get_taxes_summary(doc.company, doc.advances)

    precision = get_party_account_precision(doc)
    allocated_amount_with_taxes = 0
    tax_amount = 0

    for advance in doc.get("advances"):
        if not advance.allocated_amount:
            continue

        _tax_amount = get_gst_on_advance(taxes.get(advance.reference_name), advance.allocated_amount, doc)
        tax_amount += _tax_amount
        allocated_amount_with_taxes += _tax_amount
        allocated_amount_with_taxes += advance.allocated_amount

    # allocated_amount is in the party account currency, which is not always the invoice
    # currency (a USD invoice can be booked to an INR receivable), so the ceiling follows
    # the receivable. Same branch as erpnext's set_advances.
    if doc.get("party_account_currency") == doc.company_currency:
        total = doc.get("base_rounded_total") or doc.base_grand_total
    else:
        total = doc.get("rounded_total") or doc.grand_total

    excess_allocation = flt(flt(allocated_amount_with_taxes, precision) - total, precision)
    if excess_allocation > 0:
        message = _(
            "Allocated amount with taxes (GST) in advances table cannot be greater than"
            " outstanding amount of the document. Allocated amount with taxes is greater by {0}."
        ).format(bold(fmt_money(excess_allocation, precision=precision, currency=doc.party_account_currency)))

        if excess_allocation < 1:
            message += (
                "<br><br>Is it becasue of Rounding Adjustment? Try disabling Rounded Total in the document."
            )

        frappe.throw(message, title=_("Invalid Allocated Amount"))

    doc.total_advance = flt(allocated_amount_with_taxes, precision)

    PaymentScheduleService(doc).set_payment_schedule()
    doc.outstanding_amount = flt(doc.outstanding_amount - tax_amount, precision)


def get_party_account_precision(doc):
    # advances, their GST share and the outstanding are all in the party account currency;
    # doc.precision may have cached this field before that currency was set
    return get_field_precision(
        frappe.get_meta("Sales Invoice").get_field("outstanding_amount"), currency=doc.party_account_currency
    )


def get_gst_on_advance(tax_row, allocated_amount, doc):
    if not tax_row:
        return 0

    # same as the reversal entry: the allocation, then each GST account, is rounded in company currency
    base_precision = frappe.get_precision("Payment Entry", "base_paid_amount", doc.company_currency)
    tax_precision = frappe.get_precision("Advance Taxes and Charges", "base_tax_amount", doc.company_currency)
    exchange_rate = flt(tax_row.exchange_rate) or 1
    base_allocated_amount = flt(allocated_amount * exchange_rate, base_precision)

    # proportion off net base so inclusive (paid_amount = gross) reverses like exclusive
    tax_amount = sum(
        get_proportionate_tax(amount, base_allocated_amount, tax_row.taxable_amount, tax_precision)
        for amount in tax_row.tax_by_account.values()
    )

    return flt(tax_amount / exchange_rate, get_party_account_precision(doc))
