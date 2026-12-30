// Copyright (c) 2023, Resilient Tech and contributors
// For license information, please see license.txt

frappe.ui.form.on("Bill of Entry", {
    setup(frm) {
        india_compliance.setup_itc_claim_period_query(frm);
        india_compliance.set_hsn_code_autocomplete(frm);
    },

    onload(frm) {
        frm.fields_dict.items.grid.cannot_add_rows = true;
        frm.bill_of_entry_controller = new BillOfEntryController(frm);
    },

    posting_date(frm) {
        india_compliance.update_itc_claim_period(frm);
    },

    refresh(frm) {
        india_compliance.set_reconciliation_status(frm, "bill_of_entry_no");

        if (frm.doc.docstatus === 0) return;

        if (frm.doc.docstatus === 1 && frm.doc.__onload?.outstanding_amount > 0) {
            frm.add_custom_button(
                __("Journal Entry for Payment"),
                () => {
                    frappe.model.open_mapped_doc({
                        method: "india_compliance.gst_india.doctype.bill_of_entry.bill_of_entry.make_journal_entry_for_payment",
                        frm: frm,
                    });
                },
                __("Create"),
            );
        }

        const has_ineligible_items = frm.doc.items.some((item) => item.is_ineligible_for_itc);

        if ((frm.doc.docstatus === 1 && frm.doc.total_customs_duty > 0) || has_ineligible_items) {
            frm.add_custom_button(
                __("Landed Cost Voucher"),
                () => {
                    frappe.model.open_mapped_doc({
                        method: "india_compliance.gst_india.doctype.bill_of_entry.bill_of_entry.make_landed_cost_voucher",
                        frm: frm,
                    });
                },
                __("Create"),
            );
        }

        frm.add_custom_button(
            __("Accounting Ledger"),
            () => {
                frappe.route_options = {
                    voucher_no: frm.doc.name,
                    from_date: frm.doc.posting_date,
                    to_date: frm.doc.posting_date,
                    company: frm.doc.company,
                    group_by: "Group by Voucher (Consolidated)",
                    show_cancelled_entries: frm.doc.docstatus === 2,
                };
                frappe.set_route("query-report", "General Ledger");
            },
            __("View"),
        );
    },

    async company(frm) {
        if (!frm.doc.company) {
            frm.set_value("company_gstin", "");
            return;
        }

        const options = await india_compliance.set_gstin_options(frm, false, true);
        frm.set_value("company_gstin", options[0]);

        const get_default_account = (purpose) =>
            erpnext.utils.get_default_account(frm.doc.company, purpose) || null;

        frm.set_value({
            customs_payable_account: get_default_account("IC_CUSTOMS_DUTY_PAYABLE"),
            customs_expense_account: get_default_account("IC_CUSTOMS_DUTY_EXPENSE"),
        });
    },

    get_items_from_purchase_invoice(frm) {
        if (!(frm.doc.company && frm.doc.company_gstin)) {
            frappe.msgprint(__("Please Select Company and Company GSTIN First"));
            return;
        }

        const d = new frappe.ui.form.MultiSelectDialog({
            doctype: "Purchase Invoice",
            target: frm,
            setters: {
                company: frm.doc.company,
                company_gstin: frm.doc.company_gstin,
            },
            read_only_setters: ["company", "company_gstin"],
            get_query() {
                return {
                    query: "india_compliance.gst_india.doctype.bill_of_entry.bill_of_entry.fetch_pending_boe_invoices",
                };
            },
            add_filters_group: 1,
            action: function (selections, args) {
                if (selections.length === 0) {
                    frappe.msgprint(__("Please select at least one Purchase Invoice"), __("No Selection"));
                    return;
                }

                frm.call("get_items_from_purchase_invoice", {
                    purchase_invoices: selections,
                }).then(() => frm.dirty());

                d.dialog.hide();
            },
        });
    },

    total_taxable_value(frm) {
        frm.taxes_controller.update_tax_amount();
    },

    total_customs_duty(frm) {
        frm.bill_of_entry_controller.update_total_amount_payable();
    },

    total_taxes(frm) {
        frm.bill_of_entry_controller.update_total_amount_payable();
    },
});

frappe.ui.form.on("Bill of Entry Item", {
    assessable_value(frm, cdt, cdn) {
        frm.bill_of_entry_controller.update_item_taxable_value(cdt, cdn);
    },

    customs_duty(frm, cdt, cdn) {
        frm.bill_of_entry_controller.update_item_taxable_value(cdt, cdn);
        frm.bill_of_entry_controller.update_total_customs_duty();
    },

    async item_tax_template(frm, cdt, cdn) {
        const row = locals[cdt][cdn];
        if (!row.item_tax_template) frm.taxes_controller.update_item_wise_tax_rates();
        else await frm.taxes_controller.set_item_wise_tax_rates(cdn);

        frm.taxes_controller.update_tax_amount();
    },

    items_remove(frm) {
        frm.bill_of_entry_controller.update_total_taxable_value();
    },
});

frappe.ui.form.on("India Compliance Taxes and Charges", {
    async account_head(frm, cdt, cdn) {
        if (frm.doctype !== "Bill of Entry") return;
        await frm.bill_of_entry_controller.set_charge_type(cdt, cdn);
    },
});

class BillOfEntryController {
    constructor(frm) {
        this.frm = frm;
        this.frm.taxes_controller = new india_compliance.taxes_controller(frm);
        this.setup();
    }

    setup() {
        this.set_account_query();
    }

    set_account_query() {
        [
            {
                name: "customs_payable_account",
                filters: { root_type: "Liability", account_type: ["!=", "Payable"] },
            },
            { name: "customs_expense_account", filters: { root_type: "Expense" } },
            { name: "cost_center" },
        ].forEach((row) => {
            this.frm.set_query(row.name, () => {
                return {
                    filters: {
                        ...row.filters,
                        company: this.frm.doc.company,
                        is_group: 0,
                    },
                };
            });
        });
    }

    async set_charge_type(cdt, cdn) {
        const row = locals[cdt][cdn];
        if (!row.account_head) return;

        const gst_accounts = await india_compliance.get_account_options(this.frm.doc.company);
        if (!gst_accounts) return;

        const is_gst_account = gst_accounts.includes(row.account_head);
        if (is_gst_account ? row.charge_type !== "Actual" : row.charge_type === "Actual") return;

        row.charge_type = is_gst_account ? "On Net Total" : "Actual";
        row.rate = 0;
        row.tax_amount = 0;
        row.item_wise_tax_rates = "{}";
        if (is_gst_account) await this.frm.taxes_controller.set_item_wise_tax_rates(null, cdn);
        this.frm.taxes_controller.update_tax_amount();
    }

    async update_item_taxable_value(cdt, cdn) {
        const row = locals[cdt][cdn];
        await frappe.model.set_value(cdt, cdn, "taxable_value", row.assessable_value + row.customs_duty);
        this.update_total_taxable_value();
    }

    update_total_taxable_value() {
        this.frm.set_value(
            "total_taxable_value",
            this.frm.doc.items.reduce((total, row) => {
                return total + row.taxable_value;
            }, 0),
        );
    }

    update_total_customs_duty() {
        this.frm.set_value(
            "total_customs_duty",
            this.frm.doc.items.reduce((total, row) => {
                return total + row.customs_duty;
            }, 0),
        );
    }

    update_total_amount_payable() {
        this.frm.set_value(
            "total_amount_payable",
            this.frm.doc.total_customs_duty + this.frm.doc.total_taxes,
        );
    }
}
