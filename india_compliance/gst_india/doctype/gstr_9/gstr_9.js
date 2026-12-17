// Copyright (c) 2026, Resilient Tech and contributors
// For license information, please see license.txt

const DOCTYPE = "GSTR-9";
const EXPORT_PATH = "india_compliance.gst_india.doctype.gstr_9.gstr_9_export";
const MONTHS = 12;
const PROGRESS_TITLE = __("Preparing GSTR-9");

const ALL_DOCUMENTS = "All Documents";
const HSN_KEYS = ["17", "18"];

// in the order of the GSTR-9 form
const AMOUNT_COLUMNS = [
    { fieldname: "taxable_value", label: __("Taxable Value") },
    { fieldname: "cgst_amount", label: __("Central Tax") },
    { fieldname: "sgst_amount", label: __("State/UT Tax") },
    { fieldname: "igst_amount", label: __("Integrated Tax") },
    { fieldname: "cess_amount", label: __("Cess") },
];

// the tables of the offline tool and its upload JSON, to download some of them as GSTR-1 downloads sections
const TABLE_OPTIONS = [
    { value: "table4", label: __("Table 4: Supplies on which tax is payable") },
    { value: "table5", label: __("Table 5: Supplies on which tax is not payable") },
    { value: "table6", label: __("Table 6: ITC availed") },
    { value: "table7", label: __("Table 7: ITC reversed and ineligible") },
    { value: "table8", label: __("Table 8: Other ITC information") },
    { value: "table10", label: __("Tables 10 to 13: Last year declared this year") },
    { value: "table16", label: __("Table 16: Composition, deemed and approval supplies") },
    { value: "table17", label: __("Table 17: HSN of outward supplies") },
    { value: "table18", label: __("Table 18: HSN of inward supplies") },
];
const TABLES_KEY = "gstr9_download_tables";

const VOUCHER_TYPES = [
    "Sales Invoice",
    "Purchase Invoice",
    "Bill of Entry",
    "Journal Entry",
    "Payment Entry",
    "ISD Recipient Invoice",
];

frappe.ui.form.on(DOCTYPE, {
    async setup(frm) {
        frm.doc.company = frappe.defaults.get_user_default("Company");
        set_options_for_year(frm);
        frm.trigger("company");

        await frappe.require(["gstr1.bundle.js", "india_compliance.bundle.css"]);
        frm.gstr9 = new GSTR9(frm);

        frappe.realtime.on("gstr9_progress", (message) => {
            if (is_shown(frm, message)) frm.gstr9.show_progress(message.completed);
        });

        frappe.realtime.on("gstr9_generated", (message) => {
            if (!is_shown(frm, message)) return;

            frm.gstr9.runs_ended++;
            frm.gstr9.hide_progress();
            frappe.show_alert({ message: __("GSTR-9 generated"), indicator: "green" });
            frm.gstr9.load();
        });

        frappe.realtime.on("gstr9_failed", (message) => {
            if (!is_shown(frm, message)) return;

            frm.gstr9.runs_ended++;
            frm.gstr9.hide_progress();
            frm.gstr9.has_failed = true;
            frm.refresh();

            frappe.msgprint({
                title: __("GSTR-9 generation failed"),
                message: frappe.utils.escape_html(message.error || ""),
                indicator: "red",
            });
        });
    },

    async company(frm) {
        frm.gstr9?.clear();
        if (!frm.doc.company) return;

        const options = await india_compliance.set_gstin_options(frm, false, true);
        frm.set_value("company_gstin", options[0]);
    },

    company_gstin(frm) {
        frm.gstr9?.clear();
    },

    year(frm) {
        frm.gstr9?.clear();
    },

    filter_by(frm) {
        frm.gstr9?.clear();
    },

    refresh(frm) {
        frm.disable_save();
        frm.page.clear_indicator();
        if (frm.gstr9?.in_progress) return;

        const can_regenerate = Boolean(frm.doc.__gstr9_summary || frm.gstr9?.has_failed);
        frm.page.set_primary_action(can_regenerate ? __("Regenerate") : __("Generate"), () =>
            frm.gstr9.load(can_regenerate),
        );
        frm.page.btn_primary.prop("disabled", false);
    },
});

class GSTR9 extends india_compliance.ReturnTabs {
    TABS = [{ label: __("Books"), name: "books", is_active: true, _TabManager: BooksTab }];

    constructor(frm) {
        super(frm, frm.get_field("summary_html").$wrapper);
        this.runs_ended = 0;
        this.render();
    }

    async load(regenerate = false) {
        const { company_gstin, year, filter_by } = this.frm.doc;
        if (!company_gstin || !year || !filter_by) {
            frappe.throw(__("Select Company GSTIN, Year and Filter By"));
        }

        // the reply syncs the doc, which drops the summary kept on it: it is set again below
        const runs_ended = this.runs_ended;
        const { message } = await this.frm.call("generate", { company_gstin, year, filter_by, regenerate });
        if (!message || !is_shown(this.frm, { company_gstin, year, filter_by })) return;
        // a short run can end before this reply arrives; its end has already loaded the year
        if (message.in_progress && message.filter_by === filter_by)
            return runs_ended === this.runs_ended && this.show_progress(0);

        // a run by the other Filter By: this page hears neither its progress nor its end
        if (message.in_progress)
            return frappe.msgprint(
                __("GSTR-9 for {0} is being generated by {1}. Generate it by {2} once that run ends.", [
                    year,
                    __(message.filter_by),
                    __(filter_by),
                ]),
            );

        if (message.saved_filter_by)
            return frappe.confirm(
                __("GSTR-9 for {0} was generated by {1}. Regenerate it by {2}?", [
                    year,
                    __(message.saved_filter_by),
                    __(filter_by),
                ]),
                () => this.load(true),
            );

        // a total opens the documents of its rows the books fill (4N's 4G1 has none, and is no Table to filter by)
        const filled = new Set(message.rows.filter((row) => row.is_books_row).map((row) => row.key));
        for (const [key, parts] of Object.entries(message.parts))
            message.parts[key] = parts.filter(([part]) => filled.has(part));

        this.frm.doc.__gstr9_summary = message;
        this.frm.refresh();

        if (message.rows.some((row) => row.no_of_records)) this.frm.set_intro();
        else
            this.frm.set_intro(
                __("No documents found for GSTIN {0} in {1}. Check the GSTIN and the Year.", [
                    company_gstin,
                    year,
                ]),
                "orange",
            );

        this.refresh_data({ books: message });
    }

    refresh_data(data) {
        this.data = data;
        this.active_view = "Summary";
        // before a row is picked, the Detailed view lists every document
        this.filter_category = ALL_DOCUMENTS;
        this.refresh_filter_options();
        this.filter_group.filter_x_button.click();
        this.viewgroup.enable_view("Detailed");

        this.TABS.forEach((_tab) => {
            const tab = this.tabs[`${_tab.name}_tab`];
            // frappe hides a form's only tab; GSTR-1 always shows its tab names
            tab.toggle(true);
            _tab.shown = true;
            tab.tabmanager.refresh_data(this.data[_tab.name], this.data[_tab.name].rows);
        });
    }

    // a summary row opens its documents as a filter the user can see, change or remove; HSN rows have their own view
    show_filtered_category = async (key) => {
        this.shown_key = key;
        const category = HSN_KEYS.includes(key) ? key : ALL_DOCUMENTS;
        this.is_category_changed = category !== this.filter_category;
        this.filter_category = category;
        this.active_view = "Detailed";
        this.viewgroup.enable_view("Detailed");
        this.refresh_filter_options();

        if (category !== ALL_DOCUMENTS) return this.refresh_view();

        this.filter_group.clear_filters();
        // add_filter would refuse these fields: they belong to the page's rows, not to the GSTR-9 doctype
        await this.filter_group.push_new_filter(this.get_row_filter(key));
        this.filter_group.toggle_empty_filters(false);
        this.filter_group.apply();
    };

    get_row_filter(key) {
        const { rows, parts } = this.data.books;
        if (rows.find((row) => row.key === key)?.indent === 0) return [DOCTYPE, "section", "=", key];
        if (!parts[key]) return [DOCTYPE, "key", "=", key];

        return [DOCTYPE, "key", "in", parts[key].map(([part]) => part)];
    }

    get_category_filter_fields() {
        if (HSN_KEYS.includes(this.filter_category))
            return [
                { label: __("HSN"), fieldname: "hsn_code", fieldtype: "Data" },
                { label: __("UQC"), fieldname: "uom", fieldtype: "Data" },
                { label: __("Rate"), fieldname: "tax_rate", fieldtype: "Float" },
            ].map((field) => ({ ...field, parent: DOCTYPE }));

        const { rows = [], parts = {} } = this.data?.books || {};
        const sections = rows
            .filter((row) => row.indent === 0 && !HSN_KEYS.includes(row.key))
            .map((row) => row.key);
        // documents carry the key of a row filled from books: never a heading or a total
        const tables = rows
            .filter(
                (row, idx) =>
                    !(row.indent === 0 && rows[idx + 1]?.indent > 0) &&
                    !parts[row.key] &&
                    row.is_books_row &&
                    !HSN_KEYS.includes(row.key),
            )
            .map((row) => row.key);

        return [
            { label: __("Section"), fieldname: "section", fieldtype: "Select", options: sections },
            { label: __("Table"), fieldname: "key", fieldtype: "Select", options: tables },
            {
                label: __("Voucher Type"),
                fieldname: "voucher_type",
                fieldtype: "Select",
                options: VOUCHER_TYPES,
            },
            { label: __("Voucher No"), fieldname: "voucher_no", fieldtype: "Data" },
            { label: __("Posting Date"), fieldname: "posting_date", fieldtype: "Date" },
            { label: __("ITC Claim Period"), fieldname: "itc_claim_period", fieldtype: "Data" },
            { label: __("Party GSTIN"), fieldname: "party_gstin", fieldtype: "Data" },
            { label: __("Party Name"), fieldname: "party_name", fieldtype: "Data" },
        ].map((field) => ({ ...field, parent: DOCTYPE }));
    }

    clear() {
        if (!this.frm.doc.__gstr9_summary && !this.has_failed && !this.in_progress) return;

        // a run of the old selection goes on, but its messages no longer reach this page
        this.hide_progress();
        this.has_failed = false;
        delete this.frm.doc.__gstr9_summary;
        this.frm.set_intro();
        this.frm.refresh();
    }

    show_progress(completed) {
        this.in_progress = true;
        this.frm.page.set_primary_action(__("Generating..."), () => {});
        this.frm.page.btn_primary.prop("disabled", true);
        this.frm.dashboard.show_progress(PROGRESS_TITLE, (completed / MONTHS) * 100);
    }

    hide_progress() {
        if (!this.in_progress) return;

        this.in_progress = false;
        this.frm.dashboard.hide_progress(PROGRESS_TITLE);
    }
}

class BooksTab extends india_compliance.ReturnTabManager {
    DEFAULT_TITLE = __("Summary of Books");

    refresh_data(data, summary_data, status) {
        // a row sits in the section of the last top-level row above it
        let section;
        this.section_of = {};
        this.sections_with_books = new Set();
        for (const row of summary_data) {
            if (row.indent === 0) section = row.key;
            this.section_of[row.key] = section;
            if (row.is_books_row) this.sections_with_books.add(section);
        }

        super.refresh_data(data, summary_data, status);
    }

    setup_actions() {
        this.add_tab_custom_button(__("Download Excel"), () => this.download_excel());
        this.add_tab_custom_button(__("Download JSON"), () => this.download_json());
    }

    // ACTIONS

    download_excel() {
        const dialog = new frappe.ui.Dialog({
            title: __("Download Excel"),
            size: "large",
            fields: [
                {
                    fieldname: "method",
                    label: __("Excel"),
                    fieldtype: "Select",
                    options: [
                        { label: __("GSTR-9 Report"), value: "download_offline_tool_excel" },
                        { label: __("Details View"), value: "download_details_excel" },
                    ],
                    default: "download_offline_tool_excel",
                    reqd: 1,
                    description: __(
                        "GSTR-9 Report opens in the GSTN offline tool. Details View lists the documents behind every row.",
                    ),
                },
                ...this.get_table_fields("eval:doc.method === 'download_offline_tool_excel'"),
            ],
            primary_action_label: __("Download"),
            primary_action: (values) => {
                const { company_gstin, year } = this.instance.frm.doc;
                const args = { company_gstin, year };
                if (values.method === "download_offline_tool_excel") {
                    const tables = this.read_tables(values);
                    if (tables === undefined) return;
                    // open_url_post sends a form: the server parses the list from JSON
                    if (tables) args.tables = JSON.stringify(tables);
                }

                open_url_post(`/api/method/${EXPORT_PATH}.${values.method}`, args);
                dialog.hide();
            },
        });

        dialog.show();
    }

    download_json() {
        const dialog = new frappe.ui.Dialog({
            title: __("Download JSON"),
            size: "large",
            fields: this.get_table_fields(),
            primary_action_label: __("Download"),
            primary_action: (values) => {
                const tables = this.read_tables(values);
                if (tables === undefined) return;

                const { company_gstin, year } = this.instance.frm.doc;
                frappe.call({
                    method: `${EXPORT_PATH}.get_upload_json`,
                    args: { company_gstin, year, tables },
                    callback: ({ message }) => {
                        india_compliance.trigger_file_download(
                            JSON.stringify(message.data, null, 2),
                            message.filename,
                        );
                        dialog.hide();
                    },
                });
            },
        });

        dialog.show();
    }

    get_table_fields(depends_on) {
        const saved = india_compliance.get_user_default_json(TABLES_KEY);
        return [
            {
                fieldname: "tables",
                fieldtype: "MultiCheck",
                label: __("Tables"),
                select_all: true,
                columns: 2,
                sort_options: false,
                depends_on,
                options: TABLE_OPTIONS.map(({ value, label }) => ({
                    value,
                    label,
                    checked: saved ? saved.includes(value) : true,
                })),
            },
        ];
    }

    read_tables(values) {
        // undefined: none chosen, the download stops; null: all, the server sends every table
        const tables = values.tables || [];
        if (!tables.length) {
            frappe.msgprint(__("Choose at least one table to download."));
            return;
        }

        const serialized = JSON.stringify(tables);
        frappe.defaults.set_user_default_local(TABLES_KEY, serialized);
        frappe.call({ method: `${EXPORT_PATH}.set_table_preference`, args: { tables: serialized } });

        return tables.length === TABLE_OPTIONS.length ? null : tables;
    }

    refresh_view(view, category, filters) {
        super.refresh_view(view, category, filters);
        if (view !== "Detailed" || !category) return;

        const row = this.data.rows.find((row) => row.key === this.get_shown_key(category, filters));
        if (!row) return this.set_title(__("All Documents"), null, true);

        const source = this.data.sources[row.key];
        this.set_title(`${row.table}: ${row.description}`, source && __("Source: {0}", [source]), true);
    }

    get_shown_key(category, filters = []) {
        if (HSN_KEYS.includes(category)) return category;
        if (filters.length !== 1) return;

        // the one filter a summary row sets: its table, its section, or the rows a total adds up
        const [, fieldname, condition, value] = filters[0];
        if (condition === "=" && ["key", "section"].includes(fieldname)) return value;
        if (condition !== "in" || fieldname !== "key") return;

        const shown = [...value].sort().join();
        const adds_up_shown = (key) =>
            this.data.parts[key]
                ?.map(([part]) => part)
                .sort()
                .join() === shown;

        // 8B adds up the same rows as 6B: the row clicked names the view
        if (adds_up_shown(this.instance.shown_key)) return this.instance.shown_key;
        return Object.keys(this.data.parts).find(adds_up_shown);
    }

    get_category_columns(category) {
        return HSN_KEYS.includes(category) ? this.get_hsn_columns() : this.get_document_columns();
    }

    get_category_data(category) {
        const { books } = this.data;
        if (HSN_KEYS.includes(category)) return books[category] || [];

        // every document under the row it landed in; the filters narrow it to a table or a section
        return (
            Object.entries(books)
                // the saved books also carry their creation time
                .filter(([key, documents]) => Array.isArray(documents) && !HSN_KEYS.includes(key))
                .flatMap(([key, documents]) =>
                    documents.map((document) => ({ ...document, key, section: this.section_of[key] })),
                )
        );
    }

    get_datatable_options(treeView) {
        // GSTR-9 rows do not add up to one total
        return { ...super.get_datatable_options(treeView), showTotalRow: !treeView };
    }

    format_summary_table_cell(args) {
        const [value, column, row] = args;
        // a check subtracts rows, which a filter cannot show
        const is_clickable =
            row?.indent === 0
                ? this.sections_with_books?.has(row.key)
                : row?.is_books_row && (this.data.parts?.[row.key] || []).every(([, sign]) => sign > 0);

        if (column?.id === "description" && !is_clickable)
            return row?.indent === 0
                ? super.format_summary_table_cell(args)
                : `<p class="${
                      row?.is_books_row ? "" : "text-muted"
                  }" style="padding-left: 15px">${value}</p>`;

        // a section heading opens every document of its section
        if (column?.id === "description" && row?.indent === 0)
            return `<a href="#" class="description">${super.format_summary_table_cell(args)}</a>`;

        return super.format_summary_table_cell(args);
    }

    get_clicked_category(description) {
        // descriptions repeat (6B Inputs, 6C Inputs), so the row's key names the category
        const row_index = $(description).closest(".dt-cell").attr("data-row-index");
        return this.datatable.datatable.datamanager.getData(row_index).key;
    }

    // COLUMNS

    get_summary_columns() {
        return [
            {
                name: __("Table"),
                fieldname: "table",
                width: 100,
                // codes such as 4 look like numbers, which the datatable right-aligns
                align: "left",
                _value: (...args) => this.format_summary_table_cell(args),
            },
            {
                name: __("Description"),
                fieldname: "description",
                width: 450,
                sticky: true,
                _value: (...args) => this.format_summary_table_cell(args),
            },
            ...AMOUNT_COLUMNS.map(({ fieldname, label }) => ({
                name: label,
                fieldname,
                _fieldtype: "Float",
                width: 150,
                // the first row decides alignment, and a row the books cannot fill has no numbers
                align: "right",
                // blank, not 0: a row books cannot fill, or an amount the row does not have (ITC has no taxable value)
                _value: (...args) => (args[0] == null ? "" : this.format_summary_table_cell(args)),
            })),
        ];
    }

    get_document_columns() {
        return [
            {
                name: __("Table"),
                fieldname: "key",
                width: 100,
                align: "left",
                _value: (...args) => this.format_detailed_table_cell(args),
            },
            {
                name: __("Voucher Type"),
                fieldname: "voucher_type",
                width: 150,
                _value: (...args) => this.format_detailed_table_cell(args),
            },
            {
                name: __("Voucher No"),
                fieldname: "voucher_no",
                fieldtype: "Dynamic Link",
                options: "voucher_type",
                width: 170,
            },
            { name: __("Posting Date"), fieldname: "posting_date", fieldtype: "Date", width: 120 },
            { name: __("ITC Claim Period"), fieldname: "itc_claim_period", width: 150, align: "left" },
            {
                name: __("Party GSTIN"),
                fieldname: "party_gstin",
                width: 160,
                align: "left",
                _value: (...args) => this.format_detailed_table_cell(args),
            },
            { name: __("Party Name"), fieldname: "party_name", width: 200 },
            ...AMOUNT_COLUMNS.map(({ fieldname, label }) => ({
                name: label,
                fieldname,
                fieldtype: "Float",
                width: 150,
            })),
        ];
    }

    get_hsn_columns() {
        return [
            {
                name: __("HSN"),
                fieldname: "hsn_code",
                width: 120,
                align: "left",
                _value: (...args) => this.format_detailed_table_cell(args),
            },
            { name: __("Description"), fieldname: "description", width: 250 },
            {
                name: __("UQC"),
                fieldname: "uom",
                width: 120,
                _value: (...args) => this.format_detailed_table_cell(args),
            },
            { name: __("Quantity"), fieldname: "quantity", fieldtype: "Float", width: 120 },
            {
                name: __("Rate"),
                fieldname: "tax_rate",
                width: 80,
                align: "right",
                _value: (...args) => this.format_detailed_table_cell(args),
            },
            // GSTR-1's HSN rows name the amounts as a document's totals
            ...AMOUNT_COLUMNS.map(({ fieldname, label }) => ({
                name: label,
                fieldname: `total_${fieldname}`,
                fieldtype: "Float",
                width: 150,
            })),
        ];
    }
}

// UTILS

function is_shown(frm, message) {
    return (
        frm.doc.company_gstin === message.company_gstin &&
        frm.doc.year === message.year &&
        frm.doc.filter_by === message.filter_by
    );
}

function set_options_for_year(frm) {
    // financial years that have started: January to March still belong to the year before
    const today = frappe.datetime.get_today();
    const years = india_compliance
        .get_options_for_year()
        .filter((year) => `${year}-04-01` <= today)
        .map((year) => `${year}-${String(Number(year) + 1).slice(-2)}`);

    frm.get_field("year").set_data(years);
    // the annual return is filed after its year ends
    frm.doc.year = years[1] || years[0];
}
