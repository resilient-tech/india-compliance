const CATEGORY = {
    REVERSAL_REQUIRED: "Reversal Required",
    ALREADY_REVERSED: "Already Reversed",
    RECLAIM_AVAILABLE: "Reclaim Available",
    ALREADY_RECLAIMED: "Already Reclaimed",
};

const CATEGORY_LABEL = {
    [CATEGORY.REVERSAL_REQUIRED]: __("Reversal Required"),
    [CATEGORY.ALREADY_REVERSED]: __("Reversed"),
    [CATEGORY.RECLAIM_AVAILABLE]: __("Reclaim Available"),
    [CATEGORY.ALREADY_RECLAIMED]: __("Reclaimed"),
};

const SUMMARY_GROUPS = [
    [__("Reversal"), [CATEGORY.REVERSAL_REQUIRED, CATEGORY.ALREADY_REVERSED]],
    [__("Reclaim"), [CATEGORY.RECLAIM_AVAILABLE, CATEGORY.ALREADY_RECLAIMED]],
];

const DETAILED_TOTALS = {
    [CATEGORY.REVERSAL_REQUIRED]: [CATEGORY.REVERSAL_REQUIRED],
    [CATEGORY.ALREADY_REVERSED]: [CATEGORY.ALREADY_REVERSED],
    [CATEGORY.RECLAIM_AVAILABLE]: [CATEGORY.RECLAIM_AVAILABLE, CATEGORY.ALREADY_RECLAIMED],
    [CATEGORY.ALREADY_RECLAIMED]: [CATEGORY.ALREADY_RECLAIMED],
};

const ACTIONS = {
    [CATEGORY.REVERSAL_REQUIRED]: { all: __("Reverse All"), selected: __("Reverse Selected") },
    [CATEGORY.RECLAIM_AVAILABLE]: { all: __("Reclaim All"), selected: __("Reclaim Selected") },
};

const TAX_FIELDS = [
    ["igst", __("IGST")],
    ["cgst", __("CGST")],
    ["sgst", __("SGST")],
    ["cess", __("CESS")],
];

const FILTER_FIELDS = [
    {
        label: __("Supplier GSTIN"),
        fieldname: "supplier_gstin",
        fieldtype: "Data",
        parent: "ITC Reversal and Reclaim",
    },
    { label: __("Supplier"), fieldname: "supplier", fieldtype: "Data", parent: "ITC Reversal and Reclaim" },
    {
        label: __("Purchase Invoice"),
        fieldname: "purchase_invoice",
        fieldtype: "Data",
        parent: "ITC Reversal and Reclaim",
    },
    { label: __("Bill No"), fieldname: "bill_no", fieldtype: "Data", parent: "ITC Reversal and Reclaim" },
    {
        label: __("Invoice Date"),
        fieldname: "invoice_date",
        fieldtype: "Date",
        parent: "ITC Reversal and Reclaim",
    },
    {
        label: __("ITC Due Date"),
        fieldname: "day_180",
        fieldtype: "Date",
        parent: "ITC Reversal and Reclaim",
    },
    {
        label: __("Eligible ITC"),
        fieldname: "eligible_itc",
        fieldtype: "Currency",
        parent: "ITC Reversal and Reclaim",
    },
    {
        label: __("Unpaid as on Report Date"),
        fieldname: "unpaid_now",
        fieldtype: "Currency",
        parent: "ITC Reversal and Reclaim",
    },
];

frappe.ui.form.on("ITC Reversal and Reclaim", {
    async setup(frm) {
        await frappe.require(["itc_reversal_and_reclaim.bundle.js", "india_compliance.bundle.css"]);
        frm.itc_reversal = new ITCReversalAndReclaim(frm);

        const { options, current_year } = india_compliance.get_options_for_year("Monthly");
        frm.get_field("year").set_data(options);
        frm.doc.company = frappe.defaults.get_user_default("Company");
        frm.doc.year = current_year;
        frm.doc.month = india_compliance.last_month_name();
        if (!apply_route_options(frm)) frm.trigger("company");

        frappe.realtime.on("itc_reversal_and_reclaim_generated", (filters) => {
            const is_current = ["company_gstin", "month", "year"].every(
                (key) => frm.doc[key] == filters[key],
            );
            const period = `${__(filters.month)} ${filters.year} (${filters.company_gstin})`;

            if (filters.posting_error) {
                frappe.msgprint({
                    title: __("Journal Entries Not Created"),
                    message: __(
                        "Creating Journal Entries for {0} failed: {1}. Regenerate the report to see the invoices still left.",
                        [period, filters.posting_error],
                    ),
                    indicator: "red",
                });
            } else if (filters.failed_invoices) {
                frappe.msgprint({
                    title: __("Some Journal Entries Not Created"),
                    message: __(
                        "{0} Journal Entries created for {1}. {2} invoice(s) failed and are still shown in the report.",
                        [filters.journal_entries, period, filters.failed_invoices],
                    ),
                    indicator: "orange",
                });
            } else if (filters.is_failed) {
                frappe.show_alert({
                    message: __("Report generation failed for {0}. Please try regenerating.", [period]),
                    indicator: "red",
                });
            } else if (filters.journal_entries) {
                frappe.show_alert({
                    message: __("{0} Journal Entries created and the report for {1} is regenerated", [
                        filters.journal_entries,
                        period,
                    ]),
                    indicator: "green",
                });
            } else {
                frappe.show_alert({ message: __("Report for {0} is ready", [period]), indicator: "green" });
            }

            if (is_current) load_report(frm, { ignore_running: true });
        });

        frappe.realtime.on("itc_reversal_and_reclaim_posting", ({ done, total, ...filters }) => {
            if (!["company_gstin", "month", "year"].every((key) => frm.doc[key] == filters[key])) return;

            frm.dashboard.show_progress(
                __("Creating Journal Entries"),
                (done / total) * 100,
                __("{0} of {1} created", [done, total]),
            );
        });
    },

    refresh(frm) {
        frm.disable_save();
        if (frm.itc_reversal) apply_route_options(frm);
        render_form_actions(frm);
    },

    async company(frm) {
        if (!frm.doc.company) return frm.set_value("company_gstin", "");

        const options = await india_compliance.set_gstin_options(frm, false, true);
        const company_gstin = options.includes(frm.route_gstin) ? frm.route_gstin : options[0];
        frm.route_gstin = null;

        if (frm.doc.company_gstin === company_gstin) load_report(frm);
        else frm.set_value("company_gstin", company_gstin);
    },

    company_gstin: load_report,
    year: load_report,
    month: load_report,
    period_basis: load_report,
    include_ignored_invoices: load_report,
});

function apply_route_options(frm) {
    const { company, company_gstin, month, year, period_basis } = frappe.route_options || {};
    if (!company_gstin) return false;

    Object.assign(frm.doc, { company, month, year, period_basis: period_basis || frm.doc.period_basis });
    frm.route_gstin = company_gstin;
    frappe.route_options = null;
    frm.trigger("company");
    return true;
}

async function load_report(frm, { ignore_running = false } = {}) {
    const { company, company_gstin, month, year, period_basis } = frm.doc;
    frm.doc.__itc_data = null;
    frm.__report = null;

    try {
        if (company && company_gstin && month && year && period_basis) {
            const { message } = await frappe.call({
                method: "india_compliance.gst_india.doctype.itc_reversal_and_reclaim.itc_reversal_and_reclaim.get_report",
                args: {
                    company,
                    company_gstin,
                    month,
                    year,
                    period_basis,
                    ignore_running: ignore_running ? 1 : 0,
                    include_ignored: frm.doc.include_ignored_invoices ? 1 : 0,
                },
            });
            frm.__report = message;
            frm.doc.__itc_data = message.data || null;
        }
    } finally {
        frm.refresh();
        frm.render_fields();
        frm.itc_reversal?.refresh_data();
    }
}

function show_generation_in_process(frm) {
    frm.doc.__itc_data = null;
    frm.__report = { ...frm.__report, generation_status: "In Process" };
    frm.refresh();
    frm.itc_reversal.refresh_data();
}

function render_form_actions(frm) {
    const report = frm.__report || {};
    const is_filed = report.filing_status === "Filed";

    frm.page.clear_indicator();
    frm.set_intro("");
    frm.set_df_property("month", "description", is_filed ? __("This period's GSTR-3B is filed") : "");

    frm.add_custom_button(__("GSTR-3B Report"), () => open_gstr3b_report(frm));

    if (report.posting_status === "In Process") {
        frm.set_intro(
            __(
                "Journal Entries are being created in the background. The report will be regenerated and this page will refresh once they are done.",
            ),
            "blue",
        );
        frm.page.clear_primary_action();
        return;
    }

    if (report.generation_status === "In Process") {
        frm.set_intro(__("Report generation is in progress. This page will refresh automatically."), "blue");
    }

    frm.page.set_primary_action(frm.doc.__itc_data ? __("Regenerate") : __("Generate"), () =>
        generate_report(frm),
    );
}

async function generate_report(frm) {
    if (!frappe.ui.form.check_mandatory(frm)) return;

    const { company, company_gstin, month, year } = frm.doc;
    await frappe.call({
        method: "india_compliance.gst_india.doctype.itc_reversal_and_reclaim.itc_reversal_and_reclaim.generate_report",
        args: { company, company_gstin, month, year },
        freeze: true,
    });

    frappe.show_alert({
        message: __("Generating ITC Reversal and Reclaim in the background"),
        indicator: "blue",
    });
    show_generation_in_process(frm);
}

class ITCReversalAndReclaim {
    constructor(frm) {
        this.frm = frm;
        this.$tab = frm.fields_dict.tabs_html.$wrapper;
        frm.$wrapper.addClass("gst-return-tool");
        this.$tab.closest(".form-column").css("padding", "0px");
        this.$tab.closest(".row.form-section").css("padding", "0px");

        this.setup_tab();
        this.setup_filter_button();
        this.render_view_group();
    }

    refresh_data() {
        this.data = this.frm.doc.__itc_data;

        const { company_gstin, month, year } = this.frm.doc;
        const period = `${company_gstin}-${month}-${year}`;
        if (period !== this.period) {
            this.period = period;
            this.category = null;
            this.active_view = "Summary";
            this.filter_group.filter_x_button.click();
        }

        if (!this.data) return;

        if (this.active_view === "Detailed") this.show_detailed_view(this.category);
        else this.show_summary_view();
    }

    setup_filter_button() {
        this.filter_group = new india_compliance.FilterGroup({
            doctype: "ITC Reversal and Reclaim",
            parent: this.$tab.find(".filter-actions"),
            filter_options: { fieldname: "supplier_gstin", filter_fields: FILTER_FIELDS },
            on_change: () => this.active_view === "Detailed" && this.show_detailed_view(this.category),
        });
    }

    render_view_group() {
        this.viewgroup = new india_compliance.ViewGroup({
            $wrapper: this.$tab.find(".view-actions"),
            view_names: ["Summary", "Detailed"],
            active_view: "Summary",
            parent: this,
            callback: (view) => {
                if (view === "Summary") this.show_summary_view();
                else if (this.category) this.show_detailed_view(this.category);
            },
        });
    }

    setup_tab() {
        this.$tab.append(`
            <div class="tab-content-area">
                <div class="m-3 flex justify-between items-center">
                    <div class="flex items-center">
                        <div class="tab-back-button mr-4">
                            <a>${frappe.utils.icon("arrow-left", "md")}</a>
                        </div>
                        <div>
                            <div class="tab-title-text">&nbsp</div>
                            <div class="tab-subtitle-text"></div>
                        </div>
                    </div>
                    <div class="flex items-center">
                        <div class="filter-actions"></div>
                        <div class="report-actions page-actions custom-actions hidden-xs hidden-md flex"></div>
                        <div class="view-actions ml-2"></div>
                    </div>
                </div>
                <div class="data-table"></div>
                <div class="report-footer my-1 flex justify-between items-center"
                    style="padding: var(--padding-sm)">
                    <div>
                        <button class="btn btn-xs btn-default expand" data-action="expand_all_rows">
                            ${__("Expand All")}</button>
                        <button class="btn btn-xs btn-default collapse" data-action="collapse_all_rows">
                            ${__("Collapse All")}</button>
                    </div>
                    <div class="creation-time text-muted"></div>
                </div>
            </div>
        `);

        this.$tab.find(".tab-back-button").on("click", () => this.show_summary_view());

        ["expand", "collapse"].forEach((action) => {
            this.$tab.on("click", `.${action}`, (e) => {
                e.preventDefault();
                this.datatable.datatable.rowmanager[`${action}AllNodes`]();
                this.$tab.find("[data-action=collapse_all_rows], [data-action=expand_all_rows]").toggle();
            });
        });
    }

    show_summary_view() {
        this.active_view = "Summary";
        this.viewgroup.set_active_view("Summary");
        if (!this.category) {
            this.viewgroup.disable_view("Detailed", __("Click on a category from summary to view details"));
        }

        this.$tab.find(".filter-selector").hide();
        this.set_title(__("Summary"), null, false);
        this.setup_datatable(this.get_summary_rows(), this.get_summary_columns(), true);

        this.datatable.$datatable.on("click", ".summary-category", (e) => {
            e.preventDefault();
            this.show_detailed_view($(e.currentTarget).data("category"));
        });

        this.set_actions(Object.keys(ACTIONS), (category) => this.get_category_rows(category), "all");
        this.setup_footer(true);
    }

    show_detailed_view(category) {
        this.category = category;
        this.active_view = "Detailed";
        this.viewgroup.enable_view("Detailed");
        this.viewgroup.set_active_view("Detailed");

        this.$tab.find(".filter-selector").show();
        this.set_title(CATEGORY_LABEL[category], null, true);

        const rows = filter_data(this.get_category_rows(category), this.filter_group.get_filters());
        this.setup_datatable(rows, this.get_detailed_columns(category), false, this.can_act_on(category));

        this.set_actions([category], () => this.datatable.get_checked_items(), "selected");
        if (category === CATEGORY.REVERSAL_REQUIRED) {
            this.add_action(
                __("Ignore Selected"),
                () => this.datatable.get_checked_items(),
                (rows) => this.ignore_invoices(rows),
            );
        }
        this.setup_footer(false);
    }

    get_summary_rows() {
        const summary = Object.fromEntries(this.data.summary.map((row) => [row.description, row]));

        return SUMMARY_GROUPS.flatMap(([group, categories]) => [
            { description: group, indent: 0 },
            ...categories.map((category) => ({
                ...summary[category],
                cess: (summary[category].cess || 0) + (summary[category].cess_non_advol || 0),
                ignored_invoices: this.can_act_on(category)
                    ? this.data.rows.filter((row) => row.is_ignored && row.totals[category]).length
                    : "",
                indent: 1,
            })),
        ]);
    }

    get_category_rows(category) {
        return this.data.rows
            .filter((row) => Object.values(row.amounts[category]).some(Boolean))
            .map((row) => {
                const amounts = row.amounts[category];
                return {
                    ...row,
                    ...amounts,
                    cess: (amounts.cess || 0) + (amounts.cess_non_advol || 0),
                    total: row.totals[category],
                    ...Object.fromEntries(
                        Object.entries(row.totals).map(([name, value]) => [frappe.scrub(name), value]),
                    ),
                };
            });
    }

    can_act_on(category) {
        return !!ACTIONS[category];
    }

    set_actions(categories, get_rows, scope) {
        this.$tab.find(".report-actions").empty();

        categories
            .filter(
                (category) =>
                    this.can_act_on(category) &&
                    this.get_category_rows(category).some((row) => !row.is_ignored),
            )
            .forEach((category) =>
                this.add_action(
                    ACTIONS[category][scope],
                    () => get_rows(category),
                    (rows, ignored_count) => this.show_action_dialog(category, rows, ignored_count),
                ),
            );
    }

    add_action(label, get_rows, action) {
        $(`<button class="btn btn-default ellipsis ml-2">${label}</button>`)
            .appendTo(this.$tab.find(".report-actions"))
            .on("click", () => {
                const rows = get_rows();
                if (!rows.length) {
                    frappe.msgprint(__("Please select at least one invoice"));
                    return;
                }

                const postable_rows = rows.filter((row) => !row.is_ignored);
                if (!postable_rows.length) {
                    frappe.msgprint(__("Select one or more invoices that aren't ignored"));
                    return;
                }

                action(postable_rows, rows.length - postable_rows.length);
            });
    }

    ignore_invoices(rows) {
        const { frm } = this;
        const { company, company_gstin, month, year } = frm.doc;

        frappe.confirm(
            __(
                "Ignore {0} invoice(s) for ITC reversal? They will no longer show under Reversal Required. To bring one back, untick Ignore for ITC Reversal on the Purchase Invoice and regenerate the report.",
                [rows.length],
            ),
            async () => {
                await frappe.call({
                    method: "india_compliance.gst_india.doctype.itc_reversal_and_reclaim.itc_reversal_and_reclaim.ignore_invoices",
                    args: {
                        company,
                        company_gstin,
                        month,
                        year,
                        invoices: rows.map((row) => row.purchase_invoice),
                    },
                    freeze: true,
                });

                frappe.show_alert({
                    message: __("Invoices ignored. Regenerating the report in the background."),
                    indicator: "blue",
                });
                show_generation_in_process(frm);
            },
        );
    }

    async show_action_dialog(category, rows, ignored_count = 0) {
        const { frm } = this;
        const gst_accounts = await india_compliance.get_account_options(frm.doc.company);
        const period_end = this.data.as_on;
        const today = frappe.datetime.get_today();
        const is_filed = frm.__report?.filing_status === "Filed";
        const posting_note = __("A submitted Journal Entry will be created for each of the {0} invoice(s).", [
            rows.length,
        ]);
        const ignored_note = ignored_count
            ? " " + __("{0} ignored invoice(s) are left out.", [ignored_count])
            : "";
        const filed_warning = __("GSTR-3B for {0} {1} is already filed. Do you still want to proceed?", [
            __(frm.doc.month),
            frm.doc.year,
        ]);

        const dialog = new frappe.ui.Dialog({
            title: CATEGORY_LABEL[category],
            fields: [
                {
                    fieldtype: "HTML",
                    hidden: !is_filed,
                    options: `<div class="alert itc-filed-warning">${filed_warning}</div>`,
                },
                {
                    fieldname: "reversal_account",
                    label: __("Reversal Account"),
                    fieldtype: "Link",
                    options: "Account",
                    reqd: 1,
                    get_query: () => ({
                        filters: {
                            company: frm.doc.company,
                            is_group: 0,
                            name: ["not in", gst_accounts],
                            account_currency: ["in", [erpnext.get_currency(frm.doc.company), ""]],
                            account_type: ["not in", ["Receivable", "Payable"]],
                        },
                    }),
                },
                {
                    fieldname: "posting_date",
                    label: __("Posting Date"),
                    fieldtype: "Date",
                    reqd: 1,
                    default: today < period_end ? today : period_end,
                },
                {
                    fieldtype: "HTML",
                    options: `<p class="text-muted">${posting_note}${ignored_note}</p>`,
                },
            ],
            primary_action_label: __("Create Journal Entry"),
            primary_action: async (values) => {
                const { message } = await frappe.call({
                    method: "india_compliance.gst_india.doctype.itc_reversal_and_reclaim.itc_reversal_and_reclaim.create_journal_entry",
                    args: {
                        company: frm.doc.company,
                        company_gstin: frm.doc.company_gstin,
                        month: frm.doc.month,
                        year: frm.doc.year,
                        period_basis: frm.doc.period_basis,
                        category,
                        invoices: rows.map((row) => row.purchase_invoice),
                        ...values,
                    },
                    freeze: true,
                    freeze_message: __("Creating {0} Journal Entries...", [rows.length]),
                });

                dialog.hide();
                if (message.is_enqueued) {
                    frappe.show_alert({
                        message: __("Creating {0} Journal Entries in the background", [rows.length]),
                        indicator: "blue",
                    });
                    load_report(frm);
                    return;
                }

                let message_text = __("{0} Journal Entry(s) created.", [message.journal_entries.length]);
                message_text +=
                    " " +
                    __(
                        "This report is being regenerated in the background. Regenerate the GSTR 3B Report for {0} {1} to see the latest figures.",
                        [frm.doc.month, frm.doc.year],
                    );

                frappe.msgprint({
                    title: __("Journal Entries Created"),
                    message: message_text,
                    indicator: "green",
                });
                show_generation_in_process(frm);
            },
        });

        dialog.show();
    }

    setup_datatable(data, columns, is_summary, with_checkbox = false) {
        this.datatable = new india_compliance.DataTableManager({
            $wrapper: this.$tab.find(".data-table").empty(),
            columns,
            data,
            options: {
                checkboxColumn: with_checkbox,
                checkedRowStatus: false,
                treeView: is_summary,
                showTotalRow: !is_summary,
                noDataMessage: __("No Data"),
            },
        });
    }

    setup_footer(is_summary) {
        this.$tab.find("[data-action=expand_all_rows]").hide();
        this.$tab.find("[data-action=collapse_all_rows]").toggle(is_summary);
        this.$tab
            .find(".creation-time")
            .text(
                __("Data as on {0}. Created {1}", [
                    frappe.datetime.str_to_user(this.data.as_on),
                    frappe.utils.to_title_case(frappe.datetime.prettyDate(this.data.generated_on)),
                ]),
            );
    }

    set_title(title, subtitle, with_back_button) {
        this.$tab.find(".tab-title-text").text(title);
        this.$tab.find(".tab-subtitle-text").text(subtitle || "");
        this.$tab.find(".tab-back-button").toggle(with_back_button);
    }

    get_summary_columns() {
        const format = (value, column, row) => {
            if (row?.indent === 0)
                return column.fieldname === "description" ? `<strong>${value}</strong>` : "";
            if (column.fieldname === "description")
                return `<a href="#" class="summary-category" data-category="${row.description}">
                    <p style="padding-left: 15px">${CATEGORY_LABEL[value]}</p>
                </a>`;

            return column._fieldtype === "Currency" ? format_currency(value) : value;
        };

        return [
            { name: __("Description"), fieldname: "description", width: 300 },
            { name: __("No. of Invoices"), fieldname: "no_of_invoices", width: 130, align: "center" },
            ...(this.frm.doc.include_ignored_invoices
                ? [
                      {
                          name: __("Ignored Invoices"),
                          fieldname: "ignored_invoices",
                          width: 140,
                          align: "center",
                      },
                  ]
                : []),
            ...TAX_FIELDS.map(([fieldname, label]) => ({ name: label, fieldname, _fieldtype: "Currency" })),
            { name: __("Total"), fieldname: "total", _fieldtype: "Currency" },
        ].map((column) => ({ width: 150, ...column, _value: format }));
    }

    get_detailed_columns(category) {
        return [
            {
                name: __("Purchase Invoice"),
                fieldname: "purchase_invoice",
                fieldtype: "Link",
                options: "Purchase Invoice",
                width: 170,
            },
            {
                name: __("Supplier"),
                fieldname: "supplier",
                fieldtype: "Link",
                options: "Supplier",
                width: 170,
            },
            { name: __("Supplier GSTIN"), fieldname: "supplier_gstin", width: 160 },
            { name: __("Bill No"), fieldname: "bill_no", width: 120 },
            { name: __("Invoice Date"), fieldname: "invoice_date", fieldtype: "Date", width: 120 },
            { name: __("ITC Due Date"), fieldname: "day_180", fieldtype: "Date", width: 120 },
            { name: __("Invoice Value"), fieldname: "invoice_value", fieldtype: "Currency", width: 130 },
            { name: __("Eligible ITC"), fieldname: "eligible_itc", fieldtype: "Currency", width: 130 },
            {
                name: __("Unpaid as on {0}", [frappe.datetime.str_to_user(this.data.as_on)]),
                fieldname: "unpaid_now",
                fieldtype: "Currency",
                width: 180,
            },
            ...(this.frm.doc.include_ignored_invoices && this.can_act_on(category)
                ? [
                      {
                          name: __("Is Ignored"),
                          fieldname: "is_ignored",
                          width: 100,
                          _value: (value, column, row) => (row ? (value ? __("Yes") : __("No")) : ""),
                      },
                  ]
                : []),
            ...DETAILED_TOTALS[category].map((name) => ({
                name: CATEGORY_LABEL[name],
                fieldname: frappe.scrub(name),
                fieldtype: "Currency",
                width: 160,
            })),
            ...TAX_FIELDS.map(([fieldname, label]) => ({
                name: `${label} (${CATEGORY_LABEL[category]})`,
                fieldname,
                fieldtype: "Currency",
                width: 160,
            })),
        ];
    }
}

function filter_data(rows, filters) {
    if (!filters || !filters.length) return rows;
    return rows.filter((row) =>
        filters.every((filter) =>
            india_compliance.FILTER_OPERATORS[filter[2]](filter[3] || "", row[filter[1]] || ""),
        ),
    );
}

function open_gstr3b_report(frm) {
    const filters = {
        company_gstin: frm.doc.company_gstin,
        month_or_quarter: frm.doc.month,
        year: frm.doc.year,
    };

    frappe.db.get_value("GSTR 3B Report", filters, ["name", "filter_by"]).then(({ message }) => {
        if (message?.name) {
            frappe.set_route("Form", "GSTR 3B Report", message.name);
            if (message.filter_by !== frm.doc.period_basis) {
                frappe.show_alert({
                    message: __("This GSTR 3B Report uses {0} instead of {1}", [
                        __(message.filter_by),
                        __(frm.doc.period_basis),
                    ]),
                    indicator: "orange",
                });
            }
            return;
        }

        frappe.new_doc("GSTR 3B Report", {
            company: frm.doc.company,
            filter_by: frm.doc.period_basis,
            ...filters,
        });
    });
}
