import frappe

from india_compliance.gst_india.constants import (
    GST_CATEGORIES,
    GST_TAX_RATES,
    OUT_OF_SCOPE_MARKED_BY_USER,
    OUT_OF_SCOPE_OPENING_ENTRY,
    OUT_OF_SCOPE_REASONS_SET_BY_IC,
    PORT_CODES,
    STATE_NUMBERS,
)
from india_compliance.gst_india.utils import get_place_of_supply_options

state_options = "\n" + "\n".join(STATE_NUMBERS)
gst_category_options = "\n".join(GST_CATEGORIES)
default_gst_category = "Unregistered"
port_code_options = frappe.as_json(
    [{"label": f"{code} - {name}", "value": code} for code, name in PORT_CODES.items()]
)

# opening keeps its GST
NO_GST_TO_PAY = (
    f"eval:doc.is_out_of_scope_of_gst && doc.out_of_scope_reason != '{OUT_OF_SCOPE_OPENING_ENTRY}'"
)


party_fields = [
    {
        "fieldname": "tax_details_section",
        "label": "Tax Details",
        "fieldtype": "Section Break",
        "insert_after": "tax_withholding_category",
    },
    {
        "fieldname": "gstin",
        "label": "GSTIN / UIN",
        "fieldtype": "Autocomplete",
        "insert_after": "tax_details_section",
        "translatable": 0,
    },
    {
        "fieldname": "tax_details_column_break",
        "fieldtype": "Column Break",
        "insert_after": "pan",
    },
    {
        "fieldname": "gst_category",
        "label": "GST Category",
        "fieldtype": "Select",
        "insert_after": "tax_details_column_break",
        "options": gst_category_options,
        "default": default_gst_category,
        "reqd": 1,
        "translatable": 0,
    },
]

CUSTOM_FIELDS = {
    "Company": [
        {
            **party_fields[0],
            "insert_after": "parent_company",
        },
        *party_fields[1:],
        {
            "fieldname": "default_gst_rate",
            "label": "Default GST Rate",
            "fieldtype": "Select",
            "options": "\n".join(str(f) for f in GST_TAX_RATES),
            "description": "Sales / Purchase Taxes and Charges Template will be created based on this GST Rate",
            "default": "18.0",
            "depends_on": "eval:doc.country == 'India' && doc.__islocal",
            "insert_after": "country",
            "translatable": 0,
        },
        {
            "fieldname": "default_customs_expense_account",
            "label": "Default Customs Duty Expense Account",
            "fieldtype": "Link",
            "options": "Account",
            "insert_after": "unrealized_profit_loss_account",
        },
        {
            "fieldname": "default_customs_payable_account",
            "label": "Default Customs Duty Payable Account",
            "fieldtype": "Link",
            "options": "Account",
            "insert_after": "default_finance_book",
        },
        {
            "fieldname": "default_gst_expense_account",
            "label": "Default GST Expense Account",
            "fieldtype": "Link",
            "options": "Account",
            "insert_after": "default_customs_expense_account",
        },
    ],
    ("Customer", "Supplier"): party_fields,
    # Purchase Fields
    ("Purchase Order", "Purchase Receipt", "Purchase Invoice", "Supplier Quotation"): [
        {
            "fieldname": "supplier_gstin",
            "label": "Supplier GSTIN",
            "fieldtype": "Data",
            "insert_after": "address_display",
            "fetch_from": "supplier_address.gstin",
            "print_hide": 1,
            "read_only": 1,
            "translatable": 0,
        },
        {
            "fieldname": "gst_category",
            "label": "GST Category",
            "fieldtype": "Data",
            "insert_after": "supplier_gstin",
            "read_only": 1,
            "print_hide": 1,
            # values set to None to remove them from earlier installations
            "options": None,
            "default": None,
            "fetch_from": "supplier_address.gst_category",
            "translatable": 0,
            "fetch_if_empty": 0,
        },
        {
            "fieldname": "company_gstin",
            "label": "Company GSTIN",
            "fieldtype": "Data",
            "insert_after": "billing_address_display",
            "fetch_from": "billing_address.gstin",
            "print_hide": 1,
            "read_only": 1,
            "translatable": 0,
        },
        {
            "fieldname": "place_of_supply",
            "label": "Place of Supply",
            "fieldtype": "Autocomplete",
            "options": get_place_of_supply_options(),
            "insert_after": "company_gstin",
            "print_hide": 1,
            "read_only": 0,
            "translatable": 0,
            "fetch_from": "",
        },
        {
            "fieldname": "is_reverse_charge",
            "label": "Is Reverse Charge",
            "fieldtype": "Check",
            "insert_after": "apply_tds",
            "print_hide": 1,
            "default": 0,
        },
        {
            "fieldname": "section_gst_breakup",
            "label": "GST Breakup",
            "fieldtype": "Section Break",
            "insert_after": "other_charges_calculation",
            "collapsible": 1,
        },
        {
            "fieldname": "gst_breakup_table",
            "label": "GST Breakup Table",
            "fieldtype": "Text Editor",
            "insert_after": "section_gst_breakup",
            "is_virtual": 1,
            "read_only": 1,
            "allow_on_submit": 1,
            "translatable": 0,
        },
    ],
    # Sales - Export with GST Payment
    # POS Invoice excluded, since it isn't designed for exports
    ("Quotation", "Sales Order", "Delivery Note", "Sales Invoice"): {
        "fieldname": "is_export_with_gst",
        "label": "Is Export With Payment of GST",
        "fieldtype": "Check",
        "insert_after": "is_reverse_charge",
        "print_hide": 1,
        "depends_on": 'eval:doc.gst_category == "SEZ" || (doc.gst_category == "Overseas" && doc.place_of_supply == "96-Other Countries")',
<<<<<<< HEAD
        "default": 0,
=======
        "read_only_depends_on": NO_GST_TO_PAY,
        "default": "0",
>>>>>>> b7a1403 (feat(gst): allow marking transactions Out of Scope of GST (#4482))
        "translatable": 0,
    },
    # Sales - GST Details Section
    ("Sales Order", "Delivery Note", "Sales Invoice"): [
        {
            "fieldname": "gst_section",
            "label": "GST Details",
            "fieldtype": "Section Break",
            "insert_after": "gst_vehicle_type",
            "print_hide": 1,
            "collapsible": 1,
        },
        {
            "fieldname": "ecommerce_gstin",
            "label": "E-commerce GSTIN",
            "length": 15,
            "fieldtype": "Data",
            "depends_on": "eval:gst_settings.enable_sales_through_ecommerce_operators",
            "insert_after": "gst_section",
            "print_hide": 1,
            "translatable": 0,
        },
        {
            "fieldname": "ecommerce_supply_type",
            "label": "E-commerce Supply Type",
            "fieldtype": "Data",
            "depends_on": "eval:gst_settings.enable_sales_through_ecommerce_operators && doc.ecommerce_gstin",
            "insert_after": "ecommerce_gstin",
            "print_hide": 1,
            "translatable": 0,
            "is_virtual": 1,
            "read_only": 1,
        },
        {
            "fieldname": "gst_col_break",
            "fieldtype": "Column Break",
            "insert_after": "ecommerce_gstin",
        },
    ],
    # Sales GSTIN Fields
    ("Quotation", "Sales Order", "Delivery Note", "Sales Invoice", "POS Invoice"): [
        {
            "fieldname": "billing_address_gstin",
            "label": "Billing Address GSTIN",
            "fieldtype": "Data",
            "insert_after": "address_display",
            "read_only": 1,
            "fetch_from": "customer_address.gstin",
            "print_hide": 1,
            "length": 15,
            "translatable": 0,
        },
        {
            "fieldname": "gst_category",
            "label": "GST Category",
            "fieldtype": "Data",
            "insert_after": "billing_address_gstin",
            "read_only": 1,
            "print_hide": 1,
            # values set to None to remove them from earlier installations
            "options": None,
            "default": None,
            "fetch_from": "customer_address.gst_category",
            "translatable": 0,
            "fetch_if_empty": 0,
        },
        {
            "fieldname": "place_of_supply",
            "label": "Place of Supply",
            "fieldtype": "Autocomplete",
            "options": get_place_of_supply_options(),
            "insert_after": "gst_category",
            "print_hide": 1,
            "read_only": 0,
            "length": 50,
            "translatable": 0,
            "fetch_from": "",
        },
        {
            "fieldname": "company_gstin",
            "label": "Company GSTIN",
            "fieldtype": "Data",
            "insert_after": "company_address",
            "fetch_from": "company_address.gstin",
            "print_hide": 1,
            "read_only": 1,
            "length": 15,
            "translatable": 0,
        },
        {
            "fieldname": "section_gst_breakup",
            "label": "GST Breakup",
            "fieldtype": "Section Break",
            "insert_after": "other_charges_calculation",
            "collapsible": 1,
        },
        {
            "fieldname": "gst_breakup_table",
            "label": "GST Breakup Table",
            "fieldtype": "Text Editor",
            "insert_after": "section_gst_breakup",
            "is_virtual": 1,
            "read_only": 1,
            "allow_on_submit": 1,
            "translatable": 0,
        },
    ],
    # Sales Shipping Fields
    ("Delivery Note", "Sales Invoice"): [
        {
            "fieldname": "port_code",
            "label": "Port Code",
            "fieldtype": "Autocomplete",
            "options": port_code_options,
            "insert_after": "gst_col_break",
            "print_hide": 1,
            "depends_on": "eval:doc.gst_category == 'Overseas' && doc.place_of_supply == '96-Other Countries'",
            "length": 15,
            "translatable": 0,
        },
        {
            "fieldname": "shipping_bill_number",
            "label": " Shipping Bill Number",
            "fieldtype": "Data",
            "insert_after": "port_code",
            "print_hide": 1,
            "depends_on": "eval:doc.gst_category == 'Overseas' && doc.place_of_supply == '96-Other Countries'",
            "length": 50,
            "translatable": 0,
        },
        {
            "fieldname": "shipping_bill_date",
            "label": "Shipping Bill Date",
            "fieldtype": "Date",
            "insert_after": "shipping_bill_number",
            "print_hide": 1,
            "depends_on": "eval:doc.gst_category == 'Overseas' && doc.place_of_supply == '96-Other Countries'",
        },
    ],
    ("Journal Entry", "GL Entry"): [
        {
            "fieldname": "company_gstin",
            "label": "Company GSTIN",
            "fieldtype": "Autocomplete",
            "insert_after": "company",
            "hidden": 0,
            # clear original default values
            "read_only": 0,
            "print_hide": 0,
            "fetch_from": "",
            "depends_on": "",
            "mandatory_depends_on": "",
            "translatable": 0,
        }
    ],
    # Transaction Item: Tax Fields
    "Material Request Item": [
        {
            "fieldname": "gst_hsn_code",
            "label": "HSN/SAC",
            "fieldtype": "Data",
            "fetch_from": "item_code.gst_hsn_code",
            "insert_after": "description",
            "allow_on_submit": 1,
            "print_hide": 1,
            "fetch_if_empty": 1,
            "translatable": 0,
        },
    ],
    # Taxable Value and GST Details
    (
        "Supplier Quotation Item",
        "Purchase Order Item",
        "Purchase Receipt Item",
        "Purchase Invoice Item",
        "Quotation Item",
        "Sales Order Item",
        "Delivery Note Item",
        "Sales Invoice Item",
        "POS Invoice Item",
    ): [
        {
            "fieldname": "gst_hsn_code",
            "label": "HSN/SAC",
            "fieldtype": "Data",
            "fetch_from": "item_code.gst_hsn_code",
            "insert_after": "description",
            "allow_on_submit": 1,
            "print_hide": 1,
            "fetch_if_empty": 1,
            "translatable": 0,
        },
        {
            "fieldname": "gst_treatment",
            "label": "GST Treatment",
            "fieldtype": "Autocomplete",
            "options": "Taxable\nZero-Rated\nNil-Rated\nExempted\nNon-GST\nOut of Scope",
            "fetch_from": "item_tax_template.gst_treatment",
            "fetch_if_empty": 1,
            "insert_after": "item_tax_template",
            "print_hide": 1,
            "read_only": 1,
            "translatable": 0,
            "no_copy": 1,
        },
        {
            "fieldname": "taxable_value",
            "label": "Taxable Value",
            "fieldtype": "Currency",
            "insert_after": "base_net_amount",
            "options": "Company:company:default_currency",
            "read_only": 1,
            "translatable": 0,
            "no_copy": 1,
            "print_hide": 1,
            "hidden": 0,
        },
        {
            "fieldtype": "Section Break",
            "label": "GST Details",
            "insert_after": "taxable_value",
            "fieldname": "gst_details_section",
            "collapsible": 1,
        },
        {
            "fieldname": "igst_rate",
            "label": "IGST Rate",
            "fieldtype": "Float",
            "insert_after": "gst_details_section",
            "read_only": 1,
            "translatable": 0,
            "no_copy": 1,
        },
        {
            "fieldname": "cgst_rate",
            "label": "CGST Rate",
            "fieldtype": "Float",
            "insert_after": "igst_rate",
            "read_only": 1,
            "translatable": 0,
            "no_copy": 1,
        },
        {
            "fieldname": "sgst_rate",
            "label": "SGST Rate",
            "fieldtype": "Float",
            "insert_after": "cgst_rate",
            "read_only": 1,
            "translatable": 0,
            "no_copy": 1,
        },
        {
            "fieldname": "cess_rate",
            "label": "CESS Rate",
            "fieldtype": "Float",
            "insert_after": "sgst_rate",
            "read_only": 1,
            "translatable": 0,
            "no_copy": 1,
        },
        {
            "fieldname": "cess_non_advol_rate",
            "label": "CESS Non Advol Rate",
            "fieldtype": "Float",
            "insert_after": "cess_rate",
            "read_only": 1,
            "translatable": 0,
            "no_copy": 1,
        },
        {
            "fieldtype": "Column Break",
            "insert_after": "cess_non_advol_rate",
            "fieldname": "cb_gst_details",
        },
        {
            "fieldname": "igst_amount",
            "label": "IGST Amount",
            "fieldtype": "Currency",
            "options": "Company:company:default_currency",
            "insert_after": "cb_gst_details",
            "read_only": 1,
            "translatable": 0,
            "no_copy": 1,
        },
        {
            "fieldname": "cgst_amount",
            "label": "CGST Amount",
            "fieldtype": "Currency",
            "options": "Company:company:default_currency",
            "insert_after": "igst_amount",
            "read_only": 1,
            "translatable": 0,
            "no_copy": 1,
        },
        {
            "fieldname": "sgst_amount",
            "label": "SGST Amount",
            "fieldtype": "Currency",
            "options": "Company:company:default_currency",
            "insert_after": "cgst_amount",
            "read_only": 1,
            "translatable": 0,
            "no_copy": 1,
        },
        {
            "fieldname": "cess_amount",
            "label": "CESS Amount",
            "fieldtype": "Currency",
            "options": "Company:company:default_currency",
            "insert_after": "sgst_amount",
            "read_only": 1,
            "translatable": 0,
            "no_copy": 1,
        },
        {
            "fieldname": "cess_non_advol_amount",
            "label": "CESS Non Advol Amount",
            "fieldtype": "Currency",
            "options": "Company:company:default_currency",
            "insert_after": "cess_amount",
            "read_only": 1,
            "translatable": 0,
            "no_copy": 1,
        },
    ],
    (
        "Supplier Quotation Item",
        "Purchase Order Item",
        "Purchase Receipt Item",
        "Purchase Invoice Item",
    ): [
        {
            "fieldname": "is_ineligible_for_itc",
            "label": "Is Ineligible for Input Tax Credit",
            "fieldtype": "Check",
            "fetch_from": "item_code.is_ineligible_for_itc",
            "insert_after": "gst_hsn_code",
            "fetch_if_empty": 1,
            "print_hide": 1,
        },
    ],
    "Sales Invoice": [
        {
            "fieldname": "port_address",
            "label": "Origin Port / Border Checkpost Address Name",
            "fieldtype": "Link",
            "options": "Address",
            "print_hide": 1,
            "description": (
                "Address of the place / port in India from where goods are being"
                " exported <br>(for generating e-Waybill against export of goods)"
            ),
            "insert_after": "shipping_address",
            "depends_on": (
                "eval:doc.company_gstin && doc.gst_category === 'Overseas' &&"
                " doc.place_of_supply == '96-Other Countries' && gst_settings.enable_e_waybill"
            ),
        },
        {
            "fieldname": "invoice_copy",
            "label": "Invoice Copy",
            "length": 30,
            "fieldtype": "Select",
            "insert_after": "column_break_84",
            "print_hide": 1,
            "allow_on_submit": 1,
            "options": (
                "Original for Recipient\nDuplicate for Transporter\nDuplicate for"
                " Supplier\nTriplicate for Supplier"
            ),
            "translatable": 0,
        },
    ],
    (
        "Sales Taxes and Charges",
        "Purchase Taxes and Charges",
        "Advance Taxes and Charges",
    ): [
        {
            "fieldname": "gst_tax_type",
            "label": "GST Tax Type",
            "fieldtype": "Data",
            "insert_after": "rate",
            "read_only": 1,
            "translatable": 0,
        },
    ],
    "Purchase Invoice": [
        {
            "fieldname": "gst_section",
            "label": "GST Details",
            "fieldtype": "Section Break",
            "insert_after": "gst_vehicle_type",
            "print_hide": 1,
            "collapsible": 1,
        },
        {
            "fieldname": "itc_classification",
            "label": "ITC Classification",
            "fieldtype": "Select",
            "insert_after": "gst_section",
            "print_hide": 1,
            "options": (
                "Input Service Distributor\nImport Of Service\nImport Of"
                " Goods\nITC on Reverse Charge\nAll Other ITC"
            ),
            "default": "All Other ITC",
            "translatable": 0,
        },
        {
            "fieldname": "ineligibility_reason",
            "label": "Reason for Ineligibility",
            "fieldtype": "Select",
            "insert_after": "itc_classification",
            "options": (
                "\nIneligible As Per Section 17(5)\nITC restricted due to PoS rules"
            ),
            "read_only": 1,
            "print_hide": 1,
        },
        {
            "fieldname": "reconciliation_status",
            "label": "Reconciliation Status",
            "fieldtype": "Select",
            "insert_after": "ineligibility_reason",
            "print_hide": 1,
            "options": (
                "\nNot Applicable\nReconciled\nUnreconciled\nIgnored\nMatch Found"
            ),
            "no_copy": 1,
            "read_only": 1,
        },
        {
            "fieldname": "gst_col_break",
            "fieldtype": "Column Break",
            "insert_after": "reconciliation_status",
        },
        {
            "fieldname": "itc_integrated_tax",
            "label": "Integrated Tax",
            "fieldtype": "Currency",
            "insert_after": "gst_col_break",
            "options": "Company:company:default_currency",
            "read_only": 1,
            "print_hide": 1,
        },
        {
            "fieldname": "itc_central_tax",
            "label": "Central Tax",
            "fieldtype": "Currency",
            "insert_after": "itc_integrated_tax",
            "options": "Company:company:default_currency",
            "read_only": 1,
            "print_hide": 1,
        },
        {
            "fieldname": "itc_state_tax",
            "label": "State/UT Tax",
            "fieldtype": "Currency",
            "insert_after": "itc_central_tax",
            "options": "Company:company:default_currency",
            "read_only": 1,
            "print_hide": 1,
        },
        {
            "fieldname": "itc_cess_amount",
            "label": "Availed ITC Cess",
            "fieldtype": "Currency",
            "insert_after": "itc_state_tax",
            "options": "Company:company:default_currency",
            "read_only": 1,
            "print_hide": 1,
        },
    ],
    "Purchase Receipt": [
        {
            "fieldname": "gst_section",
            "label": "GST Details",
            "fieldtype": "Section Break",
            "insert_after": "gst_vehicle_type",
            "print_hide": 1,
            "collapsible": 1,
        },
        {
            "fieldname": "ineligibility_reason",
            "label": "Reason for Ineligibility",
            "fieldtype": "Data",
            "insert_after": "gst_section",
            "read_only": 1,
            "print_hide": 1,
            "translatable": 0,
            "is_virtual": 1,
        },
    ],
    "Supplier": [
        {
            "fieldname": "gst_transporter_id",
            "label": "GST Transporter ID",
            "fieldtype": "Data",
            "insert_after": "gst_category",
            "depends_on": "eval:doc.is_transporter",
            # don't delete below line; required to unset existing value
            "read_only_depends_on": None,
            "translatable": 0,
        },
        {
            "fieldname": "is_reverse_charge_applicable",
            "label": "Reverse Charge Applicable",
            "fieldtype": "Check",
            "insert_after": "gst_transporter_id",
            "print_hide": 1,
            "translatable": 0,
            "depends_on": 'eval:in_list(["Registered Regular", "Overseas", "Unregistered"], doc.gst_category)',
        },
    ],
    "Address": [
        {
            "fieldname": "tax_details_section",
            "label": "Tax Details",
            "fieldtype": "Section Break",
            "insert_after": "disabled",
        },
        {
            "fieldname": "gstin",
            "label": "GSTIN / UIN",
            "fieldtype": "Data",
            "insert_after": "tax_details_section",
            "translatable": 0,
        },
        {
            "fieldname": "gst_state",
            "label": "GST State",
            "fieldtype": "Select",
            "options": state_options,
            "insert_after": "gstin",
            "read_only": 1,
            "translatable": 0,
        },
        {
            "fieldname": "tax_details_column_break",
            "fieldtype": "Column Break",
            "insert_after": "gst_state",
        },
        {
            "fieldname": "gst_category",
            "label": "GST Category",
            "fieldtype": "Select",
            "insert_after": "tax_details_column_break",
            "options": gst_category_options,
            "default": default_gst_category,
            "reqd": 1,
            "translatable": 0,
        },
        {
            "fieldname": "gst_state_number",
            "label": "GST State Number",
            "fieldtype": "Data",
            "insert_after": "gst_category",
            "read_only": 1,
            "translatable": 0,
        },
    ],
    "Payment Entry": [
        {
            "fieldname": "gst_section",
            "label": "GST Details",
            "fieldtype": "Section Break",
            "insert_after": "deductions",
            "print_hide": 1,
            "collapsible": 1,
        },
        {
            "fieldname": "company_address",
            "label": "Company Address",
            "fieldtype": "Link",
            "insert_after": "gst_section",
            "print_hide": 1,
            "options": "Address",
        },
        {
            "fieldname": "company_gstin",
            "label": "Company GSTIN",
            "fieldtype": "Data",
            "insert_after": "company_address",
            "fetch_from": "company_address.gstin",
            "print_hide": 1,
            "read_only": 1,
            "translatable": 0,
        },
        {
            "fieldname": "place_of_supply",
            "label": "Place of Supply",
            "fieldtype": "Autocomplete",
            "options": get_place_of_supply_options(),
            "insert_after": "company_gstin",
            "print_hide": 1,
            "read_only": 0,
            "translatable": 0,
            "depends_on": 'eval:doc.party_type === "Customer"',
        },
        {
            "fieldname": "gst_column_break",
            "fieldtype": "Column Break",
            "insert_after": "place_of_supply",
        },
        {
            "fieldname": "customer_address",
            "label": "Customer Address",
            "fieldtype": "Link",
            "insert_after": "gst_column_break",
            "print_hide": 1,
            "options": "Address",
            "depends_on": 'eval:doc.party_type == "Customer"',
        },
        {
            "fieldname": "billing_address_gstin",
            "label": "Customer GSTIN",
            "fieldtype": "Data",
            "insert_after": "customer_address",
            "fetch_from": "customer_address.gstin",
            "print_hide": 1,
            "read_only": 1,
            "translatable": 0,
            "depends_on": 'eval:doc.party_type === "Customer"',
        },
        {
            "fieldname": "gst_category",
            "label": "GST Category",
            "fieldtype": "Data",
            "insert_after": "billing_address_gstin",
            "read_only": 1,
            "print_hide": 1,
            "fetch_from": "customer_address.gst_category",
            "translatable": 0,
            "fetch_if_empty": 0,
            "depends_on": 'eval:doc.party_type === "Customer"',
        },
    ],
    "Journal Entry": [
        {
            "fieldname": "ineligibility_reason",
            "label": "Reversal Type",
            "fieldtype": "Select",
            "insert_after": "voucher_type",
            "print_hide": 1,
            "options": "As per rules 42 & 43 of CGST Rules\nOthers",
            "depends_on": "eval:doc.voucher_type == 'Reversal Of ITC'",
            "mandatory_depends_on": "eval:doc.voucher_type == 'Reversal Of ITC'",
            "translatable": 0,
        },
    ],
    "Journal Entry Account": [
        {
            "fieldname": "gst_tax_type",
            "label": "GST Tax Type",
            "fieldtype": "Data",
            "insert_after": "account",
            "read_only": 1,
        },
    ],
    "Tax Category": [
        {
            "fieldname": "is_inter_state",
            "label": "Is Inter State",
            "fieldtype": "Check",
            "insert_after": "disabled",
            "print_hide": 1,
        },
        {
            "fieldname": "is_reverse_charge",
            "label": "Is Reverse Charge",
            "fieldtype": "Check",
            "insert_after": "is_inter_state",
            "print_hide": 1,
        },
        {
            "fieldname": "tax_category_column_break",
            "fieldtype": "Column Break",
            "insert_after": "is_reverse_charge",
        },
        {
            "fieldname": "gst_state",
            "label": "Source State",
            "fieldtype": "Select",
            "options": state_options,
            "insert_after": "company",
            "translatable": 0,
        },
    ],
    "Item": [
        {
            "fieldname": "gst_hsn_code",
            "label": "HSN/SAC",
            "fieldtype": "Link",
            "options": "GST HSN Code",
            "insert_after": "item_group",
            "fetch_from": "item_group.gst_hsn_code",
            "fetch_if_empty": 1,
            "allow_in_quick_entry": 1,
            "mandatory_depends_on": "eval:gst_settings.validate_hsn_code && doc.is_sales_item",
            "description": "You can search code by the description of the category.",
        },
        {
            "fieldname": "is_ineligible_for_itc",
            "label": "Is Ineligible for Input Tax Credit",
            "fieldtype": "Check",
            "insert_after": "item_tax_section_break",
        },
    ],
    "Item Group": [
        {
            "fieldname": "gst_hsn_code",
            "label": "HSN/SAC",
            "fieldtype": "Link",
            "options": "GST HSN Code",
            "insert_after": "defaults",
            "description": "You can search code by the description of the category.",
        },
    ],
    "Item Tax Template": [
        {
            "fieldname": "gst_treatment",
            "label": "GST Treatment",
            "fieldtype": "Autocomplete",
            "default": "Taxable",
            "options": "Taxable\nNil-Rated\nExempted\nNon-GST",
            "insert_after": "column_break_3",
            "translatable": 0,
        },
        {
            "fieldname": "gst_rate",
            "label": "GST Rate",
            "fieldtype": "Float",
            "insert_after": "gst_treatment",
            "depends_on": "eval:doc.gst_treatment == 'Taxable'",
            "translatable": 0,
        },
        {
            "fieldname": "fetch_gst_accounts",
            "label": "Fetch GST Accounts",
            "fieldtype": "Button",
            "insert_after": "section_break_5",
        },
    ],
}

HRMS_CUSTOM_FIELDS = {
    "Expense Claim": [
        {
            "fieldname": "company_gstin",
            "label": "Company GSTIN",
            "fieldtype": "Autocomplete",
            "insert_after": "company",
            "translatable": 0,
        }
    ],
}

<<<<<<< HEAD
reverse_charge_field = frappe._dict(
    fieldname="is_reverse_charge",
    label="Is Reverse Charge",
    fieldtype="Check",
    print_hide=1,
    default=0,
)

# POS Invoice excluded, since it isn't designed for reverse charge transactions
SALES_REVERSE_CHARGE_FIELDS = {
    "Quotation": reverse_charge_field.copy().update(insert_after="customer_name"),
    "Sales Order": reverse_charge_field.copy().update(
        insert_after="skip_delivery_note"
    ),
    "Delivery Note": reverse_charge_field.copy().update(
        insert_after="set_posting_time"
    ),
    "Sales Invoice": reverse_charge_field.copy().update(insert_after="is_debit_note"),
=======
HSN_CODE_FIELD = {
    "fieldname": "gst_hsn_code",
    "label": "HSN/SAC",
    "fieldtype": "Link",
    "options": "GST HSN Code",
    "description": "You can search code by the description of the category.",
}

EDUCATION_CUSTOM_FIELDS = {"Fee Category": [{**HSN_CODE_FIELD, "insert_after": "description"}]}

HEALTHCARE_CUSTOM_FIELDS = {
    "Clinical Procedure Template": [
        {
            **HSN_CODE_FIELD,
            "insert_after": "item_group",
            "reqd": 1,
            "read_only_depends_on": "eval:doc.link_existing_item",
        }
    ],
    "Observation Template": [
        {
            **HSN_CODE_FIELD,
            "insert_after": "item_group",
            "mandatory_depends_on": "eval:doc.is_billable;",
            "depends_on": "eval:doc.is_billable;",
            "read_only_depends_on": "eval:doc.link_existing_item",
        }
    ],
    "Therapy Type": [{**HSN_CODE_FIELD, "insert_after": "item_group", "reqd": 1}],
    "Healthcare Service Unit Type": [
        {
            **HSN_CODE_FIELD,
            "insert_after": "item_group",
            "mandatory_depends_on": "eval:doc.is_billable;",
            "depends_on": "eval:doc.is_billable;",
        }
    ],
    "Therapy Plan Template": [
        {
            **HSN_CODE_FIELD,
            "insert_after": "item_group",
            "reqd": 1,
            "read_only_depends_on": "eval:doc.link_existing_item",
        }
    ],
    "Medication Linked Item": [
        {
            **HSN_CODE_FIELD,
            "insert_after": "item_group",
            "in_list_view": 1,
        }
    ],
}

reverse_charge_field = {
    "fieldname": "is_reverse_charge",
    "label": "Is Reverse Charge",
    "fieldtype": "Check",
    "print_hide": 1,
    "default": "0",
    "read_only_depends_on": NO_GST_TO_PAY,
}

# POS Invoice excluded, since it isn't designed for reverse charge transactions
SALES_REVERSE_CHARGE_FIELDS = {
    "Quotation": {**reverse_charge_field, "insert_after": "customer_name"},
    "Sales Order": {**reverse_charge_field, "insert_after": "skip_delivery_note"},
    "Delivery Note": {**reverse_charge_field, "insert_after": "set_posting_time"},
    "Sales Invoice": {**reverse_charge_field, "insert_after": "is_debit_note"},
}

PURCHASE_REVERSE_CHARGE_FIELDS = {
    # purchase_invoice.js sets read only
    "Purchase Invoice": {**reverse_charge_field, "insert_after": "is_return", "read_only_depends_on": ""},
    "Purchase Receipt": {**reverse_charge_field, "insert_after": "is_return"},
    "Purchase Order": {**reverse_charge_field, "insert_after": "supplier_warehouse"},
    "Supplier Quotation": {**reverse_charge_field, "insert_after": "has_unit_price_items"},
}

out_of_scope_field = {
    "fieldname": "is_out_of_scope_of_gst",
    "label": "Out of Scope of GST",
    "fieldtype": "Check",
    "insert_after": "is_reverse_charge",
    "print_hide": 1,
    "default": "0",
    "read_only_depends_on": f"eval:{list(OUT_OF_SCOPE_REASONS_SET_BY_IC)}.includes(doc.out_of_scope_reason) || doc.return_against",
}

out_of_scope_reason_field = {
    "fieldname": "out_of_scope_reason",
    "label": "Out of Scope Reason",
    "fieldtype": "Select",
    "options": "\n".join(("", *OUT_OF_SCOPE_REASONS_SET_BY_IC, OUT_OF_SCOPE_MARKED_BY_USER)),
    "depends_on": "eval:doc.is_out_of_scope_of_gst",
    "read_only": 1,
    "print_hide": 1,
}

# reason ends GST Details, or follows Place of Supply where there is none; transaction.js shows it under the tick
OUT_OF_SCOPE_OF_GST_FIELDS = {
    (*SALES_REVERSE_CHARGE_FIELDS, *PURCHASE_REVERSE_CHARGE_FIELDS): [out_of_scope_field],
    ("Sales Order", "Delivery Note", "Sales Invoice"): [
        {**out_of_scope_reason_field, "insert_after": "ecommerce_supply_type"}
    ],
    "Purchase Invoice": [{**out_of_scope_reason_field, "insert_after": "isd_credit_distributed_percent"}],
    "Purchase Receipt": [{**out_of_scope_reason_field, "insert_after": "ineligibility_reason"}],
    ("Quotation", "Supplier Quotation", "Purchase Order"): [
        {**out_of_scope_reason_field, "insert_after": "place_of_supply"}
    ],
}

IRN_FIELD = {
    "fieldname": "irn",
    "label": "IRN",
    "fieldtype": "Data",
    "read_only": 1,
    "no_copy": 1,
    "print_hide": 1,
    "translatable": 0,
}

E_INVOICE_STATUS_FIELD = {
    "fieldname": "einvoice_status",
    "label": "e-Invoice Status",
    "fieldtype": "Select",
    "insert_after": "status",
    "options": "\nPending\nGenerated\nManually Generated\nAuto-Retry\nCancelled\nManually Cancelled\nFailed\nNot Applicable\nPending Cancellation",
    "default": None,
    "hidden": 1,
    "no_copy": 1,
    "print_hide": 1,
    "read_only": 1,
    "translatable": 1,
>>>>>>> b7a1403 (feat(gst): allow marking transactions Out of Scope of GST (#4482))
}

E_INVOICE_FIELDS = {
    "Sales Invoice": [
        {
            "fieldname": "irn",
            "label": "IRN",
            "fieldtype": "Data",
            "read_only": 1,
            "insert_after": "customer",
            "no_copy": 1,
            "print_hide": 1,
            "depends_on": 'eval:doc.gst_category != "Unregistered"',
            "translatable": 0,
        },
        {
            "fieldname": "einvoice_status",
            "label": "e-Invoice Status",
            "fieldtype": "Select",
            "insert_after": "status",
            "options": "\nPending\nGenerated\nManually Generated\nAuto-Retry\nCancelled\nManually Cancelled\nFailed\nNot Applicable\nPending Cancellation",
            "default": None,
            "hidden": 1,
            "no_copy": 1,
            "print_hide": 1,
            "read_only": 1,
            "translatable": 1,
        },
    ]
}

E_WAYBILL_DN_FIELDS = [
    {
        "fieldname": "distance",
        "label": "Distance (in km)",
        "fieldtype": "Int",
        "insert_after": "vehicle_no",
        "print_hide": 1,
        "no_copy": 1,
        "description": (
            "Set as zero to update distance as per the e-Waybill portal (if available)"
        ),
    },
    {
        "fieldname": "gst_transporter_id",
        "label": "GST Transporter ID",
        "fieldtype": "Data",
        "insert_after": "transporter",
        "fetch_from": "transporter.gst_transporter_id",
        "print_hide": 1,
        "no_copy": 1,
        "translatable": 0,
    },
    {
        "fieldname": "mode_of_transport",
        "label": "Mode of Transport",
        "fieldtype": "Select",
        "options": "\nRoad\nAir\nRail\nShip",
        "default": "Road",
        "insert_after": "transporter_name",
        "print_hide": 1,
        "no_copy": 1,
        "translatable": 0,
    },
    {
        "fieldname": "gst_vehicle_type",
        "label": "GST Vehicle Type",
        "fieldtype": "Select",
        "options": "Regular\nOver Dimensional Cargo (ODC)",
        "depends_on": 'eval:["Road", "Ship"].includes(doc.mode_of_transport)',
        "read_only_depends_on": "eval: doc.mode_of_transport == 'Ship'",
        "default": "Regular",
        "insert_after": "lr_date",
        "print_hide": 1,
        "no_copy": 1,
        "translatable": 0,
    },
]

E_WAYBILL_INV_FIELDS = [
    {
        "fieldname": "transporter_info",
        "label": "Transporter Info",
        "fieldtype": "Section Break",
        "insert_after": "language",
        "collapsible": 1,
        "collapsible_depends_on": "transporter",
        "print_hide": 1,
    },
    {
        "fieldname": "transporter",
        "label": "Transporter",
        "fieldtype": "Link",
        "insert_after": "transporter_info",
        "options": "Supplier",
        "print_hide": 1,
        "no_copy": 1,
    },
    {
        "fieldname": "driver",
        "label": "Driver",
        "fieldtype": "Link",
        "insert_after": "gst_transporter_id",
        "options": "Driver",
        "print_hide": 1,
        "no_copy": 1,
    },
    {
        "fieldname": "lr_no",
        "label": "Transport Receipt No",
        "fieldtype": "Data",
        "insert_after": "driver",
        "print_hide": 1,
        "no_copy": 1,
        "translatable": 0,
        "length": 30,
    },
    {
        "fieldname": "vehicle_no",
        "label": "Vehicle No",
        "fieldtype": "Data",
        "insert_after": "lr_no",
        "print_hide": 1,
        "no_copy": 1,
        "translatable": 0,
        "length": 15,
    },
    {
        "fieldname": "transporter_col_break",
        "fieldtype": "Column Break",
        "insert_after": "distance",
    },
    {
        "fieldname": "transporter_name",
        "label": "Transporter Name",
        "fieldtype": "Small Text",
        "insert_after": "transporter_col_break",
        "fetch_from": "transporter.supplier_name",
        "read_only": 1,
        "print_hide": 1,
        "no_copy": 1,
        "translatable": 0,
    },
    {
        "fieldname": "driver_name",
        "label": "Driver Name",
        "fieldtype": "Small Text",
        "insert_after": "mode_of_transport",
        "fetch_from": "driver.full_name",
        "print_hide": 1,
        "no_copy": 1,
        "translatable": 0,
    },
    {
        "fieldname": "lr_date",
        "label": "Transport Receipt Date",
        "fieldtype": "Date",
        "insert_after": "driver_name",
        "default": "Today",
        "print_hide": 1,
        "no_copy": 1,
    },
    *E_WAYBILL_DN_FIELDS,
]

E_WAYBILL_PURCHASE_RECEIPT_FIELDS = [
    {
        "fieldname": "transporter",
        "label": "Transporter",
        "fieldtype": "Link",
        "insert_after": "transporter_info",
        "options": "Supplier",
        "print_hide": 1,
        "no_copy": 1,
    },
    {
        "fieldname": "driver",
        "label": "Driver",
        "fieldtype": "Link",
        "insert_after": "lr_date",
        "options": "Driver",
        "print_hide": 1,
        "no_copy": 1,
    },
    {
        "fieldname": "vehicle_no",
        "label": "Vehicle No",
        "fieldtype": "Data",
        "insert_after": "transporter_name",
        "print_hide": 1,
        "no_copy": 1,
        "translatable": 0,
        "length": 15,
    },
    {
        "fieldname": "driver_name",
        "label": "Driver Name",
        "fieldtype": "Small Text",
        "insert_after": "driver",
        "fetch_from": "driver.full_name",
        "print_hide": 1,
        "no_copy": 1,
        "translatable": 0,
    },
    *E_WAYBILL_DN_FIELDS,
]

sales_e_waybill_field = {
    "fieldname": "ewaybill",
    "label": "e-Waybill No.",
    "fieldtype": "Data",
    "depends_on": "eval: doc.docstatus === 1 && (doc.ewaybill || doc.e_waybill_status !== 'Not Applicable')",
    "allow_on_submit": 1,
    "translatable": 0,
    "no_copy": 1,
    "insert_after": "customer_name",
    "read_only": 1,
}

e_waybill_status_field = {
    "fieldname": "e_waybill_status",
    "label": "e-Waybill Status",
    "fieldtype": "Select",
    "insert_after": "ewaybill",
    "options": "\nPending\nGenerated\nAuto-Retry\nCancelled\nNot Applicable\nManually Generated\nManually Cancelled",
    "print_hide": 1,
    "no_copy": 1,
    "translatable": 1,
    "allow_on_submit": 1,
    "depends_on": "eval:doc.docstatus === 1 && !doc.ewaybill",
    "read_only_depends_on": "eval:doc.ewaybill",
}

purchase_e_waybill_field = {**sales_e_waybill_field, "insert_after": "supplier_name"}

E_WAYBILL_FIELDS = {
    "Sales Invoice": E_WAYBILL_INV_FIELDS
    + [sales_e_waybill_field, e_waybill_status_field],
    "Delivery Note": E_WAYBILL_DN_FIELDS + [sales_e_waybill_field],
    "Purchase Invoice": E_WAYBILL_INV_FIELDS + [purchase_e_waybill_field],
    "Purchase Receipt": E_WAYBILL_PURCHASE_RECEIPT_FIELDS + [purchase_e_waybill_field],
}
