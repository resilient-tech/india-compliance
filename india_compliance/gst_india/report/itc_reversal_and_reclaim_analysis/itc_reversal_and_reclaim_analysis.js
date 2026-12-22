// invoices past day 180, when their ITC must be reversed if unpaid
const DEFAULT_TO_DATE = frappe.datetime.add_days(frappe.datetime.get_today(), -181);

frappe.query_reports["ITC Reversal and Reclaim Analysis"] = {
    filters: [
        {
            fieldname: "company",
            label: __("Company"),
            fieldtype: "Link",
            options: "Company",
            reqd: 1,
            default: frappe.defaults.get_user_default("Company"),
            on_change: (report) => india_compliance.set_gstin_filter_options(report, true),
        },
        {
            fieldname: "company_gstin",
            label: __("Company GSTIN"),
            fieldtype: "Autocomplete",
            reqd: 1,
            get_query: function () {
                const company = frappe.query_report.get_filter_value("company");
                return india_compliance.get_gstin_query(company, "Company", true);
            },
        },
        {
            fieldname: "from_date",
            label: __("From Date"),
            fieldtype: "Date",
            reqd: 1,
            default: frappe.datetime.add_months(DEFAULT_TO_DATE, -12),
        },
        {
            fieldname: "to_date",
            label: __("To Date"),
            fieldtype: "Date",
            reqd: 1,
            default: DEFAULT_TO_DATE,
        },
        {
            fieldname: "include_invoices_under_180_days",
            label: __("Include Invoices Under 180 Days"),
            fieldtype: "Check",
            default: 0,
        },
        {
            fieldname: "include_ignored_invoices",
            label: __("Include Ignored"),
            fieldtype: "Check",
            default: 0,
        },
    ],

    formatter(value, row, column, data, default_formatter) {
        // days are left out of the total row; the Int formatter would show them as 0
        if (column.fieldname === "days_to_itc_due" && value === "") return "";
        return default_formatter(value, row, column, data);
    },

    onload(report) {
        india_compliance.set_gstin_filter_options(report, true, false);
    },
};
