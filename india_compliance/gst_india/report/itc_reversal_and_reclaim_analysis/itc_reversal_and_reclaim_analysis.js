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
            default: india_compliance.last_month_start(),
        },
        {
            fieldname: "to_date",
            label: __("To Date"),
            fieldtype: "Date",
            reqd: 1,
            default: india_compliance.last_month_end(),
        },
        {
            fieldname: "period_basis",
            label: __("ITC Month Based On"),
            fieldtype: "Select",
            reqd: 1,
            default: "ITC Claim Period",
            options: ["ITC Claim Period", "Posting Date"],
        },
        {
            fieldname: "include_ignored_invoices",
            label: __("Include Ignored Invoices"),
            fieldtype: "Check",
            default: 0,
        },
    ],

    onload(report) {
        india_compliance.set_gstin_filter_options(report, true, false);
    },
};
