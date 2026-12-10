// Copyright (c) 2017, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

const NIL_EXEMPT_E_INVOICE_DESCRIPTIONS = {
    "Do Not Generate": __(
        "Skip e-Invoice if all items are non-taxable. In mixed invoices, such items are reported as Other Charges (Taxable Amount = 0).",
    ),
    "Generate with Other Charges": __(
        "Non-taxable items are reported as Other Charges (Taxable Amount = 0) in the e-Invoice.",
    ),
    "Generate with Taxable Values": __(
        "Non-taxable items are reported as taxable in the e-Invoice. Not recommended: Auto populated in GSTR-1 as Zero-Rated, causing inconsistencies.",
    ),
};

frappe.ui.form.on("GST Settings", {
    setup(frm) {
        ["cgst_account", "sgst_account", "igst_account", "cess_account", "cess_non_advol_account"].forEach(
            (field) => filter_accounts(frm, field),
        );

        const company_query = {
            filters: {
                country: "India",
            },
        };

        frm.set_query("company", "gst_accounts", company_query);
        frm.set_query("company", "credentials", company_query);
        frm.set_query("gstin", "credentials", (_, cdt, cdn) => {
            const row = frappe.get_doc(cdt, cdn);
            return india_compliance.get_gstin_query(row.company);
        });
    },
    onload: show_ic_api_promo,
    refresh(frm) {
        show_update_gst_category_button(frm);
        set_state_options_for_e_waybill_threshold(frm);
        update_nil_exempt_e_invoice_description(frm);
    },
    attach_e_waybill_print(frm) {
        if (!frm.doc.attach_e_waybill_print || frm.doc.fetch_e_waybill_data) return;
        frm.set_value("fetch_e_waybill_data", 1);
    },
    enable_auto_reconciliation(frm) {
        if (!frm.doc.enable_auto_reconciliation || frm.doc.keep_gst_login_till_api_access_ends) return;
        frm.set_value("keep_gst_login_till_api_access_ends", 1);
    },
    enable_e_invoice: set_auto_generate_e_waybill,
    auto_generate_e_invoice: set_auto_generate_e_waybill,
    generate_e_waybill_with_e_invoice: set_auto_generate_e_waybill,
    auto_cancel_e_invoice: auto_cancel_e_invoice,
    reason_for_e_invoice_cancellation: reason_for_e_invoice_cancellation,
    nil_exempt_e_invoice_treatment: update_nil_exempt_e_invoice_description,
    after_save(frm) {
        // sets latest values in frappe.boot for current user
        // other users will still need to refresh page
        Object.assign(gst_settings, frm.doc);
    },
});

function update_nil_exempt_e_invoice_description(frm) {
    const description = NIL_EXEMPT_E_INVOICE_DESCRIPTIONS[frm.doc.nil_exempt_e_invoice_treatment] || "";
    frm.set_df_property("nil_exempt_e_invoice_treatment", "description", description);
    frm.refresh_field("nil_exempt_e_invoice_treatment");
}

function filter_accounts(frm, account_field) {
    frm.set_query(account_field, "gst_accounts", (_, cdt, cdn) => {
        const row = frappe.get_doc(cdt, cdn);
        return {
            filters: {
                company: row.company,
                account_type: "Tax",
                is_group: 0,
            },
        };
    });
}

function show_ic_api_promo(frm) {
    if (!frm.doc.__onload?.can_show_promo) return;
    const alert_message = `
    Looking for API Features?
    <a href="${frappe.utils.generate_route({
        type: "Page",
        name: "india-compliance-account",
    })}" class="alert-link">
        Get started with the India Compliance API!
    </a>`;

    india_compliance.show_dismissable_alert(frm.layout.wrapper, alert_message, "primary", () => {
        frappe.xcall("india_compliance.gst_india.doctype.gst_settings.gst_settings.disable_api_promo");
    });
}

function show_update_gst_category_button(frm) {
    if (
        !frappe.perm.has_perm(frm.doctype, 0, "write", frm.doc.name) ||
        !frm.doc.__onload?.has_missing_gst_category ||
        !india_compliance.is_api_enabled() ||
        !frm.doc.autofill_party_info
    )
        return;

    frm.add_custom_button(__("Update GST Category"), () => {
        frappe.msgprint({
            title: __("Update GST Category"),
            message: __(
                "Confirm to update GST Category for all Addresses where it is missing using API. It is missing for these <a><span class='custom-link' data-fieldtype='Link' data-doctype='Address'>Addresses</span><a>.",
            ),
            primary_action: {
                label: __("Update"),
                server_action:
                    "india_compliance.gst_india.doctype.gst_settings.gst_settings.enqueue_update_gst_category",
                hide_on_success: true,
            },
        });

        $(document).on("click", ".custom-link", function () {
            const doctype = $(this).attr("data-doctype");

            frappe.route_options = {
                gst_category: ["is", "not set"],
            };

            frappe.set_route("List", doctype);
        });
    });
}

function set_auto_generate_e_waybill(frm) {
    if (!frm.doc.enable_e_invoice) return;

    frm.set_value(
        "auto_generate_e_waybill",
        frm.doc.auto_generate_e_invoice && frm.doc.generate_e_waybill_with_e_invoice,
    );

    frm.set_value("auto_cancel_e_waybill", frm.doc.auto_cancel_e_invoice);
}

function auto_cancel_e_invoice(frm) {
    frm.set_value("auto_cancel_e_waybill", frm.doc.auto_cancel_e_invoice);
}

function reason_for_e_invoice_cancellation(frm) {
    frm.set_value("reason_for_e_waybill_cancellation", frm.doc.reason_for_e_invoice_cancellation);
}

function set_state_options_for_e_waybill_threshold(frm) {
    frm.fields_dict.e_waybill_threshold_for_intrastate.grid.fields_map.state.options =
        frappe.boot.india_state_options;
}
