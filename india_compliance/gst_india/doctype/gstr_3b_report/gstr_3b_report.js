// Copyright (c) 2019, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

const REPORT_METHOD = "india_compliance.gst_india.doctype.gstr_3b_report.gstr_3b_report";

frappe.ui.form.on("GSTR 3B Report", {
    setup: function (frm) {
        frappe.require("assets/india_compliance/js/gstr_2b.js");

        frappe.realtime.on("gstr3b_report_generation", () => frm.reload_doc());
    },

    onload: function (frm) {
        set_options_for_year_month(frm);

        if (frm.doc.company && frm.is_new()) {
            india_compliance.set_gstin_options(frm, false, true).then((options) => {
                if (options && options.length) frm.set_value("company_gstin", options[0]);
            });
        }
    },

    refresh: function (frm) {
        frm.toggle_display("json_output", 0);
        set_primary_action_label(frm);

        if (frm.is_new()) return;

        const is_filed = frm.doc.filing_status === "Filed";
        frm.page.set_indicator(is_filed ? __("Filed") : __("Not Filed"), is_filed ? "green" : "orange");

        // Marked dirty without UI changes so Regenerate actually re-saves:
        frm.doc.__unsaved = 1;

        append_form(frm);

        // Download Buttons
        const docname = encodeURIComponent(frm.doc.name);
        const download_group = __("Download");

        if (frappe.model.can_read(frm.doctype) && frm.doc.json_output) {
            frm.add_custom_button(
                __("JSON"),
                () => open_download(`${REPORT_METHOD}.make_json?name=${docname}`),
                download_group,
            );

            frm.add_custom_button(
                __("Excel"),
                () => open_download(`${REPORT_METHOD}.download_gstr3b_as_excel?name=${docname}`),
                download_group,
            );

            frm.add_custom_button(
                __("PDF"),
                () => open_download(`${REPORT_METHOD}.download_gstr3b_as_pdf?name=${docname}`),
                download_group,
            );
        }

        // Regenerate Button
        frm.add_custom_button(__("Regenerate 2B"), function () {
            frappe.show_alert(__("Regenerating GSTR-2B"));

            gstr_2b.regenerate({
                gstin: frm.doc.company_gstin,
                return_period: india_compliance.get_period(frm.doc.month_or_quarter, frm.doc.year),
                doctype: frm.doc.doctype,
                callback: function (regeneration_status) {
                    if (regeneration_status.status === "ER") {
                        frappe.throw(__(regeneration_status.error));
                    } else if (regeneration_status.status === "P") {
                        frappe.show_alert({
                            message: __("Successfully Regenerated GSTR-2B"),
                            indicator: "green",
                        });
                    }
                },
            });
        });
    },

    company: async function (frm) {
        if (!frm.doc.company) {
            frm.set_value("company_gstin", "");
            return;
        }

        const options = await india_compliance.set_gstin_options(frm, false, true);
        frm.set_value("company_gstin", options[0]);
    },
});

function open_download(method) {
    if (!window.open(frappe.urllib.get_full_url(`/api/method/${method}`))) {
        frappe.msgprint(__("Please enable pop-ups"));
    }
}

function set_primary_action_label(frm) {
    const apply = () =>
        frm.page.set_primary_action(frm.is_new() ? __("Generate") : __("Regenerate"), () => frm.save());

    apply();

    // Re-applied on "dirty" because the framework resets it to "Save" on any edit.
    $(frm.wrapper).off("dirty.gstr3b").on("dirty.gstr3b", apply);
}

function append_form(frm) {
    const wrapper = $(frm.fields_dict.gstr3b_form.wrapper).empty();

    if (!frm.doc.json_output) {
        const message = {
            "In Process": __("Report generation is in progress. This page will refresh automatically."),
            Failed: __("Report generation failed. Please try regenerating."),
        }[frm.doc.generation_status];

        if (message) wrapper.append($("<div class='text-muted'>").text(message));

        return;
    }

    $(
        frappe.render_template("gstr_3b_report", {
            data: JSON.parse(frm.doc.json_output),
        }),
    ).appendTo(wrapper);

    set_input_gst_balances(frm);
}

async function set_input_gst_balances(frm) {
    const placeholder = $(frm.fields_dict.gstr3b_form.wrapper).find(".gst-input-ledger-balance");
    if (!placeholder.length) return;

    const { month_or_quarter, year, company, company_gstin } = frm.doc;

    const response = await frappe.call({
        method: "india_compliance.gst_india.doctype.gstr_1.gstr_1.get_net_gst_liability",
        args: {
            company,
            company_gstin,
            month_or_quarter,
            year,
            account_type: "Input",
        },
    });

    const gst_balance = response?.message;
    if (!gst_balance) {
        placeholder.html(`
            <div class="m-3 text-center text-muted">
                ${__("Net Input GST Balance is not available for this company.")}
            </div>`);
        return;
    }

    const net_transactions = {
        IGST: gst_balance["total_igst_amount"] || 0,
        CGST: gst_balance["total_cgst_amount"] || 0,
        SGST: gst_balance["total_sgst_amount"] || 0,
        CESS: gst_balance["total_cess_amount"] || 0,
    };

    const currency = erpnext.get_currency(company);

    const ledger_balance_cards = Object.entries(net_transactions)
        .map(
            ([type, net_amount]) => `
            <div>
                <h5>${__("{0} Account", [type])}</h5>
                <h4 class="text-center">
                    ${format_currency(net_amount, currency)}</h4>
            </div>`,
        )
        .join("");

    placeholder.html(`
        <div class="m-2 text-center" style="font-size: 13px">
            <span>${__("Net Input GST Balance (Debit - Credit) as per ledger")}</span>
            <span class="text-muted">${__("(includes set-off and reversal entries, so it may differ from Table 4 ITC)")}</span>
        </div>
        <div class="m-3 d-flex justify-content-around align-items-center">
            ${ledger_balance_cards}
        </div>`);
}

function set_options_for_year_month(frm) {
    const { options, current_year } = india_compliance.get_options_for_year("Monthly");
    frm.set_df_property("year", "options", options.slice(0, 3));

    if (!frm.is_new()) return;

    const last_month_name = india_compliance.last_month_name();

    frm.set_value("year", current_year);
    frm.set_value("month_or_quarter", last_month_name);
}
