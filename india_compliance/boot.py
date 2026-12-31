import frappe
from erpnext.stock.get_item_details import purchase_doctypes, sales_doctypes

from india_compliance.gst_india.constants import (
    GST_PARTY_TYPES,
    GST_TAX_TYPES,
    IMPORT_GST_CATEGORIES,
    INDIAN_STATES,
)


def set_bootinfo(bootinfo):
    bootinfo["sales_doctypes"] = sales_doctypes
    bootinfo["purchase_doctypes"] = purchase_doctypes
    bootinfo["gst_party_types"] = GST_PARTY_TYPES
    bootinfo["gst_tax_types"] = GST_TAX_TYPES
    bootinfo["import_gst_categories"] = IMPORT_GST_CATEGORIES

    gst_settings = frappe.get_cached_doc("GST Settings").as_dict()
    gst_settings.api_secret = "***" if gst_settings.api_secret else ""

    for key in (
        "gst_accounts",
        "credentials",
        "e_waybill_threshold_for_intrastate",
    ):
        gst_settings.pop(key, None)

    bootinfo["gst_settings"] = gst_settings
    bootinfo["india_state_options"] = list(INDIAN_STATES)
    bootinfo["gst_state_by_number"] = {number: state for state, number in INDIAN_STATES.items()}
    bootinfo["ic_api_enabled_from_conf"] = bool(frappe.conf.ic_api_secret)

    set_indian_registered_companies(bootinfo)


def set_indian_registered_companies(bootinfo):
    companies = frappe.get_all(
        "Company",
        filters={
            "country": "India",
            "gst_category": ("!=", "Unregistered"),
        },
        pluck="name",
    )

    bootinfo["indian_registered_companies"] = companies
