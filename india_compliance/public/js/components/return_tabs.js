frappe.provide("india_compliance");

india_compliance.ReturnTabs = class ReturnTabs {
    // subclasses set TABS, then call render() after super(): class fields exist only once super returns
    constructor(frm, $wrapper) {
        this.frm = frm;
        this.data = null;
        this.filters = [];
        this.$wrapper = $wrapper.addClass("gst-return-tabs");
        frm.$wrapper.addClass("gst-return-tool");
    }

    async refresh_view() {
        // for change in view (Summary/Detailed)
        this.viewgroup.set_active_view(this.active_view);

        this.toggle_filter_selector();

        let detailed_view_filters = [];
        if (this.active_view === "Detailed") {
            detailed_view_filters = this.filter_group.get_filters();
        }

        // refresh tabs
        this.TABS.forEach((tab) => {
            if (!tab.shown) return;
            this.tabs[`${tab.name}_tab`].tabmanager.refresh_view(
                this.active_view,
                this.filter_category,
                detailed_view_filters,
            );
        });
    }

    // RENDER

    render() {
        this.render_tab_group();
        this.setup_filter_button();
        this.render_view_groups();
        this.render_tabs();
    }

    render_tab_group() {
        const tab_fields = this.TABS.reduce(
            (acc, tab) => [
                ...acc,
                {
                    fieldtype: "Tab Break",
                    fieldname: `${tab.name}_tab`,
                    label: __(tab.label),
                    active: tab.is_active ? 1 : 0,
                    depends_on: tab.depends_on,
                },
                {
                    fieldtype: "HTML",
                    fieldname: `${tab.name}_html`,
                },
            ],
            [],
        );

        this.tab_group = new frappe.ui.FieldGroup({
            fields: [
                {
                    //hack: for the FieldGroup(Layout) to avoid rendering default "Detailed" tab
                    fieldtype: "Section Break",
                },
                ...tab_fields,
            ],
            body: this.$wrapper,
            frm: this.frm,
        });
        this.tab_group.make();

        // make tabs_dict for easy access
        this.tabs = Object.fromEntries(this.tab_group.tabs.map((tab) => [tab.df.fieldname, tab]));

        // Fix css
        this.$wrapper.find(".form-tabs-list").append(`<div class="tab-actions"></div>`);

        // Remove padding around data table
        this.$wrapper.closest(".form-column").css("padding", "0px");
        this.$wrapper.closest(".row.form-section").css("padding", "0px");
    }

    render_view_groups() {
        this.active_view = "Summary";
        const wrapper = this.$wrapper.find(".tab-actions").find(".custom-button-group");

        this.viewgroup = new india_compliance.ViewGroup({
            $wrapper: wrapper,
            view_names: ["Summary", "Detailed"],
            active_view: this.active_view,
            parent: this,
            callback: this.change_view,
        });

        this.viewgroup.disable_view("Detailed", "Click on a category from summary to view details");
    }

    render_tabs() {
        this.TABS.forEach((tab) => {
            const wrapper = this.tab_group.get_field(`${tab.name}_html`).$wrapper;
            this.tabs[`${tab.name}_tab`].tabmanager = new tab._TabManager(
                this,
                wrapper,
                this.show_filtered_category,
                this.filter_detailed_view,
            );
        });
    }

    // SETUP

    setup_filter_button() {
        this.filter_group = new india_compliance.FilterGroup({
            doctype: this.frm.doctype,
            parent: this.$wrapper.find(".tab-actions"),
            filter_options: {
                fieldname: "description",
                filter_fields: this.get_category_filter_fields(),
            },
            on_change: () => {
                if (this.is_category_changed) {
                    this.is_category_changed = false;
                    return;
                }

                this.refresh_view();
            },
        });

        this.toggle_filter_selector();
    }

    // UTILS

    show_filtered_category = (category) => {
        category = category.trim();

        if (category != this.filter_category) {
            this.is_category_changed = true;
        }

        this.filter_category = category;

        if (this.filter_category) this.active_view = "Detailed";
        else this.active_view = "Summary";

        this.viewgroup.enable_view("Detailed");

        this.refresh_filter_options();
        this.refresh_view();
    };

    refresh_filter_options() {
        const filter_options = this.filter_group.filter_options;
        this.filter_fields = this.get_category_filter_fields();

        if (!this.filter_fields.length) return;

        filter_options.fieldname = this.filter_fields[0].fieldname;
        filter_options.filter_fields = this.filter_fields;

        if (this.is_category_changed) {
            this.filter_group.filter_x_button.click();
        }
    }

    get_category_filter_fields() {
        return [];
    }

    filter_detailed_view = async (fieldname, value) => {
        await this.filter_group.add_or_remove_filter([this.frm.doctype, fieldname, "=", value.trim()]);
        this.filter_group.apply();
    };

    show_summary_view = () => {
        this.viewgroup.set_active_view("Summary");
        this.change_view("Summary");
    };

    change_view = (target_view) => {
        const current_view = this.active_view;

        if (!this.filter_category && current_view === "Summary") return;

        this.active_view = target_view;
        this.refresh_view();
    };

    toggle_filter_selector() {
        if (this.active_view === "Detailed" && this.filter_fields.length)
            this.$wrapper.find(".filter-selector").show();
        else this.$wrapper.find(".filter-selector").hide();
    }
};

india_compliance.ReturnTabManager = class ReturnTabManager {
    DEFAULT_NO_DATA_MESSAGE = __("No Data");
    CATEGORY_COLUMNS = {};

    constructor(instance, wrapper, summary_view_callback, detailed_view_callback) {
        this.DEFAULT_TITLE = "";
        this.DEFAULT_SUBTITLE = "";
        this.creation_time_string = "";

        this.instance = instance;
        this.wrapper = wrapper;
        this.summary_view_callback = summary_view_callback;
        this.detailed_view_callback = detailed_view_callback;

        this.reset_data();
        this.setup_wrapper();
        this.setup_datatable(wrapper);
        this.setup_footer(wrapper);
    }

    reset_data() {
        this.data = {}; // Raw Data
        this.filtered_data = {}; // Filtered Data / Detailed View
        this.summary = {};
    }

    refresh_data(data, summary_data, status) {
        this.data = data;
        this.summary = summary_data;
        this.status = status;
        this.rounding_difference = this.data?.rounding_difference?.[0];
        this.remove_tab_custom_buttons();
        this.setup_actions();
        this.datatable.refresh(this.summary, null, this.get_no_data_message());
        this.set_default_title();
        this.set_creation_time_string();
    }

    refresh_no_data_message() {
        // keep the rows on show: null data makes frappe-datatable fall back to its initial empty array
        this.datatable.refresh(this.datatable.data, null, this.get_no_data_message());
    }

    refresh_view(view, category, filters) {
        if (!category && view === "Detailed") return;

        this.filter_category = category;
        let subtitle = "";

        if (view === "Detailed") {
            this.filter_fieldnames = this.instance.filter_fields.map((filter) => filter.fieldname);

            const category_columns = this.get_category_columns(category);
            if (!category_columns) return;

            this.category_columns = category_columns;
            this.setup_datatable(
                this.wrapper,
                this.filter_data(this.get_category_data(category), filters),
                this.category_columns,
            );
            this.set_title(category, null, true);
        } else if (view === "Summary") {
            this.setup_datatable(this.wrapper, this.summary, this.get_summary_columns());
            subtitle = this.DEFAULT_SUBTITLE;
            this.set_title(this.DEFAULT_TITLE, subtitle);
        }

        this.setup_footer(this.wrapper);
        this.set_creation_time_string();
    }

    get_category_columns(category) {
        return this.CATEGORY_COLUMNS[category]?.call(this);
    }

    get_category_data(category) {
        return this.data[category];
    }

    filter_data(data, filters) {
        if (!data) return [];
        if (!filters || !filters.length) return data;

        return data.filter((row) => {
            return filters.every((filter) =>
                india_compliance.FILTER_OPERATORS[filter[2]](filter[3] || "", row[filter[1]] || ""),
            );
        });
    }

    // SETUP

    set_title(title, subtitle, with_back_button = false) {
        if (title) this.wrapper.find(".tab-title-text").text(title);
        else this.wrapper.find(".tab-title-text").html("&nbsp");

        if (subtitle) this.wrapper.find(".tab-subtitle-text").text(subtitle);
        else this.wrapper.find(".tab-subtitle-text").html("");

        if (with_back_button) this.wrapper.find(".tab-back-button").show();
        else this.wrapper.find(".tab-back-button").hide();
    }

    set_default_title() {
        this.set_title(this.DEFAULT_TITLE, this.DEFAULT_SUBTITLE);
    }

    setup_wrapper() {
        this.wrapper.append(`
            <div class="m-3 d-flex justify-content-between align-items-center">
                <div class="d-flex align-items-center">
                    <div class="tab-back-button mr-4">
                        <a>${frappe.utils.icon("arrow-left", "md")}</a>
                    </div>
                    <div>
                        <div class="tab-title-text">&nbsp</div>
                        <div class="tab-subtitle-text"></div>
                    </div>
                </div>
                <div class="custom-button-group page-actions custom-actions hidden-xs hidden-md"></div>
            </div>
            <div class="data-table"></div>
            <div class="report-footer" style="padding: var(--padding-sm)">
                <button class="btn btn-xs btn-default expand" data-action="expand_all_rows">
                    ${__("Expand All")}</button>
                <button class="btn btn-xs btn-default collapse" data-action="collapse_all_rows">
                    ${__("Collapse All")}</button>
            </div>
        `);

        this.setup_back_button_listener();
    }

    setup_back_button_listener() {
        this.wrapper.find(".tab-back-button").on("click", () => {
            this.instance.show_summary_view();
        });
    }

    setup_datatable(wrapper, data, columns) {
        const _columns = columns || this.get_summary_columns();
        const _data = data || [];
        const treeView = this.instance.active_view === "Summary";

        this.datatable = new india_compliance.DataTableManager({
            $wrapper: wrapper.find(".data-table"),
            columns: _columns,
            data: _data,
            options: this.get_datatable_options(treeView),
            ...this.get_additional_datatable_config(),
        });

        this.setup_datatable_listeners(treeView);
    }

    get_datatable_options(treeView) {
        return {
            showTotalRow: true,
            checkboxColumn: false,
            treeView: treeView,
            noDataMessage: this.get_no_data_message(),
            headerDropdown: [
                {
                    label: "Collapse All Node",
                    action: () => {
                        this.datatable.datatable.rowmanager.collapseAllNodes();
                    },
                },
                {
                    label: "Expand All Node",
                    action: () => {
                        this.datatable.datatable.rowmanager.expandAllNodes();
                    },
                },
            ],
        };
    }

    get_additional_datatable_config() {
        // Override this method in subclasses to provide additional configuration
        return {};
    }

    setup_datatable_listeners(isSummaryView) {
        const me = this;

        // Summary View
        if (isSummaryView) {
            this.datatable.$datatable.on("click", ".description", async function (e) {
                e.preventDefault();

                const summary_description = me.get_clicked_category(this);
                me.summary_view_callback && me.summary_view_callback(summary_description);
            });
            return;
        }

        // Detailed View
        this.instance.filter_fields.forEach((field) => {
            this.datatable.$datatable.on("click", `.${field.fieldname}`, function (e) {
                e.preventDefault();

                const fieldname = field.fieldname;
                const value = $(this).text();
                me.detailed_view_callback && me.detailed_view_callback(fieldname, value);
            });
        });
    }

    get_clicked_category(description) {
        return $(description).text();
    }

    setup_footer(wrapper) {
        const treeView = this.instance.active_view === "Summary";
        if (!treeView) {
            $(wrapper).find("[data-action=collapse_all_rows]").hide();
            $(wrapper).find("[data-action=expand_all_rows]").hide();
        } else {
            $(wrapper).find("[data-action=collapse_all_rows]").show();
            $(wrapper).find("[data-action=expand_all_rows]").hide();
        }

        this.setup_footer_actions(wrapper);
    }

    setup_footer_actions(wrapper) {
        const me = this;
        // runs on every render; without unbinding, one click would toggle once per earlier render
        $(wrapper).off("click.footer_actions");
        ["expand", "collapse"].forEach((action) => {
            $(wrapper).on("click.footer_actions", `.${action}`, function (e) {
                e.preventDefault();
                me.datatable.datatable.rowmanager[`${action}AllNodes`]();
                $(wrapper).find("[data-action=collapse_all_rows]").toggle();
                $(wrapper).find("[data-action=expand_all_rows]").toggle();
            });
        });
    }

    set_creation_time_string() {
        const creation_time_string = this.get_creation_time_string();
        if (!creation_time_string) return;

        if ($(this.wrapper).find(".creation-time").length) $(this.wrapper).find(".creation-time").remove();

        this.wrapper
            .find(".report-footer")
            .append(`<div class="creation-time text-muted float-right">${creation_time_string}</div>`);
    }

    get_creation_time_string() {
        if (!this.data.creation) return;

        const creation = frappe.utils.to_title_case(frappe.datetime.prettyDate(this.data.creation));

        return `Created ${creation}`;
    }

    // UTILS

    add_tab_custom_button(label, action) {
        let button = this.wrapper.find(`button[data-label="${encodeURIComponent(label)}"]`);
        if (button.length) return;

        $(`
            <button
            class="btn btn-default ellipsis"
            data-label="${encodeURIComponent(label)}">
                ${label}
            </button>
        `)
            .appendTo(this.wrapper.find(".custom-button-group"))
            .on("click", action);
    }

    remove_tab_custom_buttons() {
        this.wrapper.find(".custom-button-group").empty();
    }

    format_summary_table_cell(args) {
        const isDescriptionCell = args[1]?.id === "description";
        let value = args[0];

        if (args[1]?._fieldtype === "Currency") value = format_currency(value);
        else if (args[1]?._fieldtype === "Float") value = format_number(value);

        value =
            args[2]?.indent == 0
                ? `<strong>${value}</strong>`
                : isDescriptionCell
                  ? `<a href="#" class="description">
                    <p style="padding-left: 15px">${value}</p>
                    </a>`
                  : value;

        return value;
    }

    format_detailed_table_cell(args) {
        /**
         * Update fieldname as a class to the cell
         * and make it clickable.
         *
         * This is used to simplify filtering of data
         */
        let value = frappe.format(...args);

        if (this.filter_fieldnames.includes(args[1]?.id))
            value = `
                <a href="#" class="${args[1]?.id}">
                    ${value}
                </a>`;

        return value;
    }

    get_no_data_message() {
        return this.DEFAULT_NO_DATA_MESSAGE;
    }
};
