// Copyright (c) 2016, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.query_reports["e-Invoice Summary"] = {
    filters: [
        {
            fieldtype: "Link",
            options: "Company",
            fieldname: "company",
            label: __("Company"),
            get_query: function () {
                return {
                    filters: {
                        country: "India",
                    },
                };
            },
        },
        {
            fieldtype: "Select",
            fieldname: "voucher_type",
            label: __("Voucher Type"),
            options: ["", "Sales Invoice", "Purchase Invoice"],
        },
        {
            fieldtype: "Link",
            options: "Customer",
            fieldname: "customer",
            label: __("Customer"),
            depends_on: 'eval: doc.voucher_type == "Sales Invoice"',
        },
        {
            fieldtype: "Link",
            options: "Supplier",
            fieldname: "supplier",
            label: __("Supplier"),
            depends_on: 'eval: doc.voucher_type == "Purchase Invoice"',
        },
        {
            fieldtype: "Date",
            reqd: 1,
            fieldname: "from_date",
            label: __("From Date"),
            default: frappe.datetime.add_months(frappe.datetime.get_today(), -1),
        },
        {
            fieldtype: "Date",
            reqd: 1,
            fieldname: "to_date",
            label: __("To Date"),
            default: frappe.datetime.get_today(),
        },
        {
            fieldtype: "Select",
            fieldname: "status",
            label: __("e-Invoice Status"),
            options: "\nPending\nGenerated\nCancelled\nFailed\nNot Applicable\nPending Cancellation",
        },
        {
            fieldtype: "Check",
            fieldname: "show_not_applicable",
            label: __("Show Not Applicable"),
            depends_on: "eval: !doc.status",
        },
    ],

    formatter: function (value, row, column, data, default_formatter) {
        value = default_formatter(value, row, column, data);

        if (value == "Pending")
            value = `<span class="bold" style="color: var(--text-on-orange)">${value}</span>`;
        else if (["Generated", "Submitted"].includes(value))
            value = `<span class="bold" style="color: var(--text-on-green)">${value}</span>`;
        else if (value == "Cancelled")
            value = `<span class="bold" style="color: var(--text-on-red)">${value}</span>`;
        else if (value == "Failed")
            value = `<span class="bold"  style="color: var(--text-on-red)">${value}</span>`;
        else if (value == "Not Applicable")
            value = `<span class="bold"  style="color: var(--text-on-grey)">${value}</span>`;
        else if (value == "Pending Cancellation")
            value = `<span class="bold"  style="color: var(--text-on-red)">${value}</span>`;

        return value;
    },
};
