// Copyright (c) 2024, Resilient Tech and contributors
// For license information, please see license.txt
const INVOICE_TYPE = {
    "B2B, SEZ, DE": [
        "B2B Regular",
        "B2B Reverse Charge",
        "SEZ With Payment of Tax",
        "SEZ Without Payment of Tax",
        "Deemed Exports",
    ],
    "B2C (Large)": ["B2C (Large)"],
    Exports: ["Export With Payment of Tax", "Export Without Payment of Tax"],
    "B2C (Others)": ["B2C (Others)"],
    "Nil-Rated, Exempted, Non-GST": ["Nil-Rated, Exempted, Non-GST"],
    "Credit/Debit Notes (Registered)": ["Credit/Debit Notes (Registered)"],
    "Credit/Debit Notes (Unregistered)": ["Credit/Debit Notes (Unregistered)"],
};

if (gst_settings.enable_sales_through_ecommerce_operators) {
    INVOICE_TYPE["Supplies made through E-commerce Operators"] = [
        "Liable to pay tax u/s 9(5)",
        "Liable to collect tax u/s 52(TCS)",
    ];
}

frappe.query_reports["GST Sales Register Beta"] = {
    onload(report) {
        set_sub_category_options(report);
    },

    filters: [
        {
            fieldname: "company",
            label: __("Company"),
            fieldtype: "Link",
            options: "Company",
            default: frappe.defaults.get_user_default("Company"),
            on_change: (report) => india_compliance.set_filter_or_refresh(report, { company_gstin: "" }),
            get_query: function () {
                return {
                    filters: {
                        country: "India",
                    },
                };
            },
            reqd: 1,
        },
        {
            fieldname: "company_gstin",
            label: __("Company GSTIN"),
            fieldtype: "Autocomplete",
            get_query() {
                const company = frappe.query_report.get_filter_value("company");
                return india_compliance.get_gstin_query(company, "Company", true);
            },
        },
        {
            fieldname: "date_range",
            label: __("Date Range"),
            fieldtype: "DateRange",
            default: [india_compliance.last_month_start(), india_compliance.last_month_end()],
            width: "80",
            reqd: 1,
        },
        {
            fieldtype: "Select",
            fieldname: "summary_by",
            label: __("Summary By"),
            options: "Overview\nSummary by HSN\nSummary by Item",
            default: "Summary by Item",
        },
        {
            fieldtype: "Autocomplete",
            fieldname: "invoice_category",
            label: __("Invoice Category"),
            options: Object.keys(INVOICE_TYPE),
            on_change: (report) => {
                const options = set_sub_category_options(report);
                india_compliance.set_filter_or_refresh(report, {
                    invoice_sub_category: options.length === 1 ? options[0] : "",
                });
            },
            depends_on: 'eval:doc.summary_by=="Summary by HSN" || doc.summary_by=="Summary by Item"',
        },
        {
            fieldtype: "Autocomplete",
            fieldname: "invoice_sub_category",
            label: __("Invoice Sub Category"),
            depends_on: 'eval:doc.summary_by=="Summary by HSN" || doc.summary_by=="Summary by Item"',
        },
    ],

    formatter: (value, row, column, data, default_formatter) => {
        value = default_formatter(value, row, column, data);
        if (data && data.indent === 0) {
            let $value = $(`<span>${value}</span>`).css("font-weight", "bold");
            value = $value.wrap("<p></p>").parent().html();
        }

        return value;
    },

    // Override datatable hook for column total calculation
    get_datatable_options(datatable_options) {
        datatable_options.hooks = {
            columnTotal: custom_report_column_total,
        };

        return datatable_options;
    },
};

function set_sub_category_options(report) {
    const options = INVOICE_TYPE[report.get_filter_value("invoice_category")] || [];
    report.get_filter("invoice_sub_category").set_data(options);

    return options;
}

const SUPECOM_CATEGORY = "Supplies made through E-commerce Operators";
const SUPECOM_9_5 = "Liable to pay tax u/s 9(5)";

function custom_report_column_total(...args) {
    const summary_by = frappe.query_report.get_filter_value("summary_by");
    if (summary_by !== "Overview") return frappe.utils.report_column_total.apply(this, args);

    const column_field = args[1].column.fieldname;
    if (column_field === "description") return;

    const { data } = this.datamanager;
    return this.datamanager.getFilteredRowIndices().reduce((acc, index) => {
        const row = data[index];

        if (row.indent === 1) {
            if (row.description === SUPECOM_9_5 && column_field === "taxable_value")
                return acc + (row[column_field] || 0);
            return acc;
        }

        if (row.description === SUPECOM_CATEGORY) return acc;

        return acc + (row[column_field] || 0);
    }, 0);
}
