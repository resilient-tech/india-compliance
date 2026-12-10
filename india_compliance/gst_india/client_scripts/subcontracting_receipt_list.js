const DOCTYPE = "Subcontracting Receipt";

frappe.listview_settings[DOCTYPE] = frappe.listview_settings[DOCTYPE] || {};
const erpnext_onload = frappe.listview_settings[DOCTYPE].onload;
frappe.listview_settings[DOCTYPE].onload = function (list_view) {
    if (erpnext_onload) {
        erpnext_onload(list_view);
    }

    add_bulk_transporter_update_action(list_view, DOCTYPE);
};
