const ITC_VOUCHER_TYPES = ["Reversal Of ITC", "Reclaim of ITC Reversal"];

frappe.ui.form.on("Journal Entry", {
    setup: () => {
        erpnext.journal_entry.is_link_used_as_reference_only = is_itc_invoice_link;
    },
    onload: (frm) => set_gstin_options(frm, frm.is_new()),
    refresh(frm) {
        set_reference_name_query(frm);
        if (ITC_VOUCHER_TYPES.includes(frm.doc.voucher_type)) {
            frm.remove_custom_button(__("Reverse Journal Entry"), __("Actions"));
        }
    },
    company: (frm) => set_gstin_options(frm, true),
});

function is_itc_invoice_link(doc, row) {
    return (
        ITC_VOUCHER_TYPES.includes(doc.voucher_type) &&
        row.reference_type === "Purchase Invoice" &&
        !row.party_type &&
        india_compliance.is_indian_registered_company(doc.company)
    );
}

function set_reference_name_query(frm) {
    frm.set_query("reference_name", "accounts", (doc, cdt, cdn) => {
        const row = frappe.get_doc(cdt, cdn);
        if (!is_itc_invoice_link(doc, row)) {
            return erpnext.journal_entry.reference_name_query(row);
        }

        const filters = [
            ["Purchase Invoice", "docstatus", "=", 1],
            ["Purchase Invoice", "company", "=", doc.company],
            ["Purchase Invoice", "is_return", "=", 0],
        ];
        if (doc.company_gstin) {
            filters.push(["Purchase Invoice", "company_gstin", "=", doc.company_gstin]);
        }

        return { filters };
    });
}

async function set_gstin_options(frm, set_value) {
    const company = frm.doc.company;
    if (!company) return;

    const options = await india_compliance.get_gstin_options(company);
    frm.get_field("company_gstin").set_data(options);

    if (set_value) {
        if (options.includes(frm.doc.company_gstin)) return;
        frm.set_value("company_gstin", options.length === 1 ? options[0] : "");
    }
}

frappe.ui.form.on("Journal Entry Account", {
    account: toggle_gstin_for_journal_entry,
    accounts_remove: toggle_gstin_for_journal_entry,
});

function toggle_gstin_for_journal_entry(frm) {
    toggle_company_gstin(frm, "accounts", "account");
}

async function toggle_company_gstin(frm, taxes_table, account_head) {
    _toggle_company_gstin(frm, await contains_gst_account(frm, taxes_table, account_head));
}

async function contains_gst_account(frm, taxes_table, account_field) {
    if (!frm.gst_accounts || frm.company !== frm.doc.company) {
        frm.gst_accounts = await india_compliance.get_account_options(frm.doc.company);
        frm.company = frm.doc.company;
    }

    return frm.doc[taxes_table].some((row) => frm.gst_accounts.includes(row[account_field]));
}

function _toggle_company_gstin(frm, reqd) {
    if (frm.get_field("company_gstin").df.reqd !== reqd) {
        frm.set_df_property("company_gstin", "reqd", reqd);
        frm.refresh_field("company_gstin");
    }
}
