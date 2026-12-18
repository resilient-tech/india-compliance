// Copyright (c) 2016, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

/* eslint-disable */
frappe.query_reports["HSN-wise-summary of outward supplies"] = {
    "filters": [
        {
            "fieldname":"company",
            "label": __("Company"),
            "fieldtype": "Link",
            "options": "Company",
            "reqd": 1,
            "default": frappe.defaults.get_user_default("Company"),
            "on_change": report => india_compliance.set_gstin_filter_options(report, true)
        },
        {
            "fieldname":"gst_hsn_code",
            "label": __("HSN/SAC"),
            "fieldtype": "Link",
            "options": "GST HSN Code",
            "width": "80"
        },
        {
            "fieldname":"company_gstin",
            "label": __("Company GSTIN"),
            "fieldtype": "Autocomplete",
            "reqd": 1,
            "width": "80",
            get_query: function () {
                const company = frappe.query_report.get_filter_value("company");
                return india_compliance.get_gstin_query(company, "Company", true);
            }
        },
        {
            "fieldname":"from_date",
            "label": __("From Date"),
            "fieldtype": "Date",
            "width": "80",
            "default": india_compliance.last_month_start(),
            on_change: report => {
                const bifurcate_hsn = is_hsn_bifurcation_needed(report.get_filter_value("from_date"));

                // frappe leaves the run to this on_change; setting bifurcate_hsn runs it only if the value changes
                if (report.get_filter_value("bifurcate_hsn") === bifurcate_hsn) report.refresh();
                else report.set_filter_value("bifurcate_hsn", bifurcate_hsn);
            }
        },
        {
            "fieldname":"to_date",
            "label": __("To Date"),
            "fieldtype": "Date",
            "width": "80",
            "mandatory_depends_on": "eval: doc.from_date",
            "default": india_compliance.last_month_end()
        },
        {
            "fieldname":"bifurcate_hsn",
            "label": __("Bifurcate HSN Summary"),
            "fieldtype": "Check",
            // the desk sets default dates without running their on_change
            "default": is_hsn_bifurcation_needed(india_compliance.last_month_start()),
        },

    ],
    onload: (report) => {
        india_compliance.set_gstin_filter_options(report, true, false);

        report.page.add_inner_button(__("Download JSON"), function () {
            var filters = report.get_values();

            frappe.call({
                method: 'india_compliance.gst_india.report.hsn_wise_summary_of_outward_supplies.hsn_wise_summary_of_outward_supplies.get_json',
                args: {
                    data: report.data,
                    report_name: report.report_name,
                    filters: filters
                },
                callback: function(r) {
                    if (r.message) {
                        india_compliance.trigger_file_download(
                            JSON.stringify(r.message.data, null, 2),
                            r.message.filename
                        );
                    }
                }
            });
        });
    }
};

function is_hsn_bifurcation_needed(from_date) {
    return india_compliance.HSN_BIFURCATION_FROM <= frappe.datetime.str_to_obj(from_date) ? 1 : 0;
}
