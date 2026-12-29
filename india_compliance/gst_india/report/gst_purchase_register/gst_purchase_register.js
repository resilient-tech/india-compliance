// Copyright (c) 2016, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

<<<<<<< HEAD
{% include "erpnext/accounts/report/purchase_register/purchase_register.js" %}
=======
const AMOUNT_FIELDS = [
    "taxable_value",
    "total_amount",
    "total_tax",
    "igst_amount",
    "cgst_amount",
    "sgst_amount",
    "total_cess_amount",
];
>>>>>>> ef218dc (fix(gst): show cess in HSN-wise Summary of Inward Supplies)

frappe.query_reports["GST Purchase Register"] = frappe.query_reports["Purchase Register"]
india_compliance.set_last_month_as_default_period(frappe.query_reports["GST Purchase Register"]);
