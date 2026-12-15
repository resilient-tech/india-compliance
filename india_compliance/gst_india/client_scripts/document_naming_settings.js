frappe.ui.form.on("Document Naming Settings", {
    transaction_type(frm) {
        india_compliance.show_gst_invoice_no_banner(frm);
    },
});
