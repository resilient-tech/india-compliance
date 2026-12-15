frappe.ui.form.on("Document Naming Rule", {
    document_type(frm) {
        india_compliance.show_gst_invoice_no_banner(frm);
    },
});
