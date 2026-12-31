const erpnext_onload = frappe.listview_settings["Purchase Invoice"].onload;
frappe.listview_settings["Purchase Invoice"].onload = function (list_view) {
    if (erpnext_onload) {
        erpnext_onload(list_view);
    }

    if (!frappe.perm.has_perm("Purchase Invoice", 0, "submit")) return;

    india_compliance.add_bulk_e_invoice_action(list_view);
};
