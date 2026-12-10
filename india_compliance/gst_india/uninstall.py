import frappe
from frappe.custom.doctype.custom_field.custom_field import delete_custom_fields
from frappe.custom.doctype.property_setter.property_setter import bulk_delete_property_setters

from india_compliance.gst_india.setup import (
    EDUCATION_CUSTOM_FIELDS,
    HEALTHCARE_CUSTOM_FIELDS,
    HRMS_CUSTOM_FIELDS,
    ITEM_VARIANT_FIELDNAMES,
    get_all_custom_fields,
    get_property_setters,
)


def _delete_custom_fields(custom_fields):
    # Core's delete_custom_fields does not expand tuple doctype keys (used throughout
    # CUSTOM_FIELDS); expand them to single-doctype keys first, as IC's wrapper did
    expanded = {
        doctype: fields
        for doctypes, fields in custom_fields.items()
        for doctype in (doctypes if isinstance(doctypes, tuple) else (doctypes,))
    }
    delete_custom_fields(expanded, bypass_hooks=True)


def before_uninstall():
    _delete_custom_fields(get_all_custom_fields())
    delete_hrms_custom_fields()
    delete_education_custom_fields()
    delete_healthcare_custom_fields()
    delete_property_setters()
    delete_accounting_dimension_fields()
    remove_fields_from_item_variant_settings()


def delete_hrms_custom_fields():
    _delete_custom_fields(HRMS_CUSTOM_FIELDS)


def delete_education_custom_fields():
    _delete_custom_fields(EDUCATION_CUSTOM_FIELDS)


def delete_healthcare_custom_fields():
    _delete_custom_fields(HEALTHCARE_CUSTOM_FIELDS)


def delete_property_setters():
    property_setters = get_property_setters(include_defaults=True)

    bulk_delete_property_setters([ps for ps in property_setters if ps.get("fieldname")], bypass_hooks=True)

    # DocType-level setters have no fieldname, which the bulk helper requires;
    # delete those by exact filter, as before
    for property_setter in property_setters:
        if not property_setter.get("fieldname"):
            filters = {**property_setter, "doc_type": property_setter["doctype"]}
            del filters["doctype"]
            frappe.db.delete("Property Setter", filters)


def delete_accounting_dimension_fields():
    doctypes = frappe.get_hooks(
        "accounting_dimension_doctypes",
        app_name="india_compliance",
    )

    fieldnames = frappe.get_all("Accounting Dimension", fields=["fieldname"])
    _delete_custom_fields({doctype: fieldnames for doctype in doctypes})


def remove_fields_from_item_variant_settings():
    settings = frappe.get_doc("Item Variant Settings")
    settings.fields = [row for row in settings.fields if row.field_name not in ITEM_VARIANT_FIELDNAMES]
    settings.save()
