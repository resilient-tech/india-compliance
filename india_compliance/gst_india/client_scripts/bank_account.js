frappe.ui.form.on("Bank Account", {
    validate(frm) {
        if (!frm.doc.ifsc_code) return;

        frm.doc.ifsc_code = frm.doc.ifsc_code.trim().toUpperCase();

        if (!/^[A-Z]{4}0[A-Z0-9]{6}$/.test(frm.doc.ifsc_code)) {
            frappe.throw(
                __(
                    "IFSC Code {0} is invalid. It should be 11 characters: 4 letters, 0, then 6 alphanumeric characters.",
                    [frm.doc.ifsc_code],
                )
            );
        }
    },
});
