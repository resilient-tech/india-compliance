const E_WAYBILL_CLASS = {
    "Sales Invoice": SalesInvoiceEwaybill,
    "Purchase Invoice": PurchaseInvoiceEwaybill,
    "Delivery Note": DeliveryNoteEwaybill,
    "Purchase Receipt": PurchaseReceiptEwaybill,
    "Stock Entry": StockEntryEwaybill,
    "Subcontracting Receipt": SubcontractingReceiptEwaybill,
    "Asset Movement": AssetMovementEwaybill,
};

const E_WAYBILL_TRANSPORTER_FIELDS = ["transporter", "gst_transporter_id"];
const E_WAYBILL_VEHICLE_FIELDS = ["vehicle_no", "mode_of_transport", "gst_vehicle_type", "lr_no", "lr_date"];

function setup_e_waybill_actions(doctype) {
    setup_gst_update_notifications(doctype);
    setup_cancel_confirmation(doctype);

    if (!gst_settings.enable_e_waybill) return;

    frappe.ui.form.on(doctype, {
        mode_of_transport(frm) {
            frm.set_value("gst_vehicle_type", get_vehicle_type(frm.doc));
            toggle_transport_fields(frm);
        },
        // these fields are fetch_if_empty, so clear them explicitly on removal
        transporter(frm) {
            if (frm.doc.transporter) return;

            frm.set_value("gst_transporter_id", "");
            frm.set_value("transporter_name", "");
        },
        driver(frm) {
            if (!frm.doc.driver) frm.set_value("driver_name", "");
        },
        setup(frm) {
            intercept_update_for_e_waybill(frm);

            if (!india_compliance.is_api_enabled()) return;

            frappe.realtime.on("e_waybill_pdf_update", (message) => {
                frappe.model.sync_docinfo(message);
                frm.attachments && frm.attachments.refresh();

                if (message.pdf_deleted) return;

                frappe.show_alert({
                    indicator: "green",
                    message: __("e-Waybill PDF attached successfully"),
                });
            });
        },
        refresh(frm) {
            toggle_transport_fields(frm);

            if (frm.doc.__onload?.e_waybill_info?.is_generated_in_sandbox_mode)
                frm.get_field("ewaybill").set_description("Generated in Sandbox Mode");

            if (
                frm.doc.ewaybill &&
                frm.doc.docstatus === 2 &&
                frappe.perm.has_perm(frm.doctype, 0, "cancel", frm.doc.name)
            ) {
                frm.add_custom_button(
                    __("Mark as Cancelled"),
                    () => show_mark_e_waybill_as_cancelled_dialog(frm),
                    "e-Waybill",
                );

                india_compliance.make_text_red("e-Waybill", "Mark as Cancelled");
            }

            if (!is_e_waybill_api_enabled(frm) || frm.is_dirty()) return;

            // portal cancel is open for 24h, doc cancelled or not
            if (frm.doc.docstatus === 2) {
                // with an IRN the e-Waybill goes with it: cancel from the e-Invoice side
                if (!frm.doc.irn && can_cancel_e_waybill(frm)) {
                    india_compliance.show_cancel_headline(
                        frm,
                        __("e-Waybill is still active and cancellable."),
                        () => show_cancel_e_waybill_dialog(frm),
                    );

                    add_cancel_e_waybill_button(frm);
                }

                return;
            }

            const is_ewb_generatable = is_e_waybill_generatable(frm, true);

            if (
                frm.doc.docstatus === 0 ||
                !is_ewb_generatable ||
                frm.doc.e_waybill_status === "Not Applicable"
            ) {
                if (frm.doc.e_waybill_status === "Not Applicable" && is_ewb_generatable) {
                    frm._ewb_message_list = [
                        __("To generate e-Waybill, change e-Waybill Status to Pending."),
                    ];
                }

                frm.add_custom_button(
                    __("Applicability Status"),
                    () => show_e_waybill_generatable_status(frm, is_ewb_generatable),
                    "e-Waybill",
                );
                return;
            }

            if (!frm.doc.ewaybill) {
                if (frm.doc.e_waybill_status === "Pending") {
                    frm.dashboard.add_comment(
                        __("e-Waybill is applicable for this invoice, but not yet generated or updated."),
                        "yellow",
                        true,
                    );
                }

                if (frappe.perm.has_perm(frm.doctype, 0, "submit", frm.doc.name)) {
                    frm.add_custom_button(
                        __("Generate"),
                        () => show_generate_e_waybill_dialog(frm),
                        "e-Waybill",
                    );

                    frm.add_custom_button(
                        __("Mark as Generated"),
                        () => show_mark_e_waybill_as_generated_dialog(frm),
                        "e-Waybill",
                    );

                    if (!india_compliance.is_api_enabled()) return;

                    frm.add_custom_button(
                        __("Fetch if Generated"),
                        () => show_fetch_if_generated_dialog(frm),
                        "e-Waybill",
                    );
                }

                return;
            }

            if (!india_compliance.is_api_enabled()) {
                if (frappe.perm.has_perm(frm.doctype, 0, "cancel", frm.doc.name)) {
                    frm.add_custom_button(
                        __("Mark as Cancelled"),
                        () => show_mark_e_waybill_as_cancelled_dialog(frm),
                        "e-Waybill",
                    );

                    india_compliance.make_text_red("e-Waybill", "Mark as Cancelled");
                }
                return;
            }

            if (can_update_e_waybill(frm)) {
                frm.add_custom_button(
                    __("Update Vehicle Info"),
                    () => show_update_e_waybill_dialog(frm, { vehicle: true }),
                    "e-Waybill",
                );

                frm.add_custom_button(
                    __("Update Transporter"),
                    () => show_update_e_waybill_dialog(frm, { transporter: true }),
                    "e-Waybill",
                );
            }

            if (
                frappe.perm.has_perm(frm.doctype, 0, "submit", frm.doc.name) &&
                !has_extend_validity_expired(frm)
            ) {
                frm.add_custom_button(
                    __("Extend Validity"),
                    () => show_extend_validity_dialog(frm),
                    "e-Waybill",
                );
            }

            if (frappe.model.can_print("e-Waybill Log")) {
                frm.add_custom_button(
                    __("Print"),
                    () => {
                        frappe.set_route("print", "e-Waybill Log", frm.doc.ewaybill);
                    },
                    "e-Waybill",
                );
            }

            if (frappe.perm.has_perm(frm.doctype, 0, "write", frm.doc.name)) {
                frm.add_custom_button(
                    __("Attach"),
                    () => fetch_e_waybill_data(frm, { attach: 1 }, () => frm.refresh()),
                    "e-Waybill",
                );

                frm.add_custom_button(
                    __("Fetch Latest Data"),
                    () =>
                        fetch_e_waybill_data(frm, { force: true }, () => {
                            frappe.show_alert(__("Latest e-Waybill data fetched successfully"));
                        }),
                    "e-Waybill",
                );
            }

            if (frappe.perm.has_perm(frm.doctype, 0, "cancel", frm.doc.name)) {
                if (can_cancel_e_waybill(frm)) {
                    india_compliance.add_divider_to_btn_group("e-Waybill");

                    add_cancel_e_waybill_button(frm);
                }

                frm.add_custom_button(
                    __("Mark as Cancelled"),
                    () => show_mark_e_waybill_as_cancelled_dialog(frm),
                    "e-Waybill",
                );

                india_compliance.make_text_red("e-Waybill", "Mark as Cancelled");
            }
        },
    });
}

function fetch_e_waybill_data(frm, args, callback) {
    if (!args) args = {};

    frappe.call({
        method: "india_compliance.gst_india.utils.e_waybill.fetch_e_waybill_data",
        args: { doctype: frm.doctype, docname: frm.doc.name, ...args },
        callback,
    });
}

function show_generate_e_waybill_dialog(frm) {
    const generate_action = (values) => {
        frappe.call({
            method: "india_compliance.gst_india.utils.e_waybill.generate_e_waybill",
            args: {
                doctype: frm.doctype,
                docname: frm.doc.name,
                values: values,
            },
            callback: () => {
                return frm.refresh();
            },
        });
    };

    const json_action = async (values) => {
        const ewb_data = await frappe.xcall(
            "india_compliance.gst_india.utils.e_waybill.generate_e_waybill_json",
            {
                doctype: frm.doctype,
                docnames: frm.doc.name,
                values,
            },
        );

        frm.refresh();
        india_compliance.trigger_file_download(ewb_data, get_e_waybill_file_name(frm.doc.name));
    };

    const api_enabled = india_compliance.is_api_enabled();

    const d = get_generate_e_waybill_dialog(
        {
            title: __("Generate e-Waybill"),
            primary_action_label: get_primary_action_label_for_generation(frm.doc),
            primary_action(values) {
                d.hide();
                if (api_enabled) {
                    generate_action(values);
                } else {
                    json_action(values);
                }
            },
            secondary_action_label: api_enabled && frm.doc.doctype ? __("Download JSON") : null,
            secondary_action: api_enabled
                ? () => {
                      d.hide();
                      json_action(d.get_values());
                  }
                : null,
        },
        frm,
    );

    d.show();
    validate_gst_transporter_id(d, frm.doc);

    //Alert if E-waybill cannot be generated using api
    if (!is_e_waybill_generatable(frm)) {
        const address = frm.doc.customer_address || frm.doc.supplier_address;
        const reason = !address
            ? "<strong>party address</strong> is missing."
            : "party <strong>GSTIN is same</strong> as company GSTIN.";
        $(`
            <div class="alert alert-warning" role="alert">
                e-Waybill cannot be generated as ${reason}
            </div>
        `).prependTo(d.wrapper);
        d.disable_primary_action();
    }

    // Alert if e-Invoice hasn't been generated
    if (frm.doctype === "Sales Invoice" && is_e_invoice_applicable(frm) && !frm.doc.irn) {
        $(`
            <div class="alert alert-warning" role="alert">
                e-Invoice hasn't been generated for this Sales Invoice.
                <a
                    href="https://docs.erpnext.com/docs/v14/user/manual/en/regional/india/generating_e_invoice#what-if-we-generate-e-waybill-before-the-e-invoice"
                    class="alert-link"
                    target="_blank"
                >
                    Learn more
                </a>
            </div>
        `).prependTo(d.wrapper);
    }
}

function add_bulk_transporter_update_action(list_view, doctype) {
    if (!gst_settings.enable_e_waybill) return;
    if (!frappe.perm.has_perm(doctype, 0, "submit")) return;

    list_view.page.add_actions_menu_item(__("Bulk Update Transporter Detail"), async () => {
        const selected_docs = list_view.get_checked_items();
        const docnames = await validate_bulk_transporter_doc_status(selected_docs);
        if (!docnames) return;

        const shared_values = await get_shared_transporter_doc_values(doctype, docnames);
        if (!shared_values) return;

        show_bulk_transporter_dialog(doctype, docnames, shared_values);
    });
}

async function validate_bulk_transporter_doc_status(selected_docs) {
    const allowed_status = [0, 1];
    const valid_docs = [];
    const invalid_docs = [];
    const status_map = { 0: "draft", 1: "submitted", 2: "cancelled" };

    for (const doc of selected_docs) {
        if (!allowed_status.includes(doc.docstatus)) {
            invalid_docs.push(doc.name);
        } else {
            valid_docs.push(doc.name);
        }
    }

    if (!invalid_docs.length) return valid_docs;

    const allowed_status_str = allowed_status.map((status) => status_map[status]).join(" or ");

    if (!valid_docs.length) {
        frappe.throw(__("This action can only be performed on {0} documents", [allowed_status_str]));
    }

    const confirmed = await new Promise((resolve) => {
        frappe.confirm(
            __(
                "This action can only be performed on {0} documents. Do you want to continue without the following documents?<br><br><strong>{1}</strong>",
                [allowed_status_str, invalid_docs.join("<br>")],
            ),
            () => resolve(true),
        );
    });

    return confirmed ? valid_docs : false;
}

async function get_shared_transporter_doc_values(doctype, docnames) {
    // Document Details in the dialog depend on these values per document; a mixed
    // selection would silently apply one document's defaults to all the others.
    // Sales Invoice passes an empty doc from its list (see sales_invoice_list.js), but
    // Stock Entry / Asset Movement defaults need purpose (and GSTIN relation) to resolve at all
    const fields_by_doctype = {
        "Delivery Note": ["name", "is_return", "company_gstin", "billing_address_gstin"],
        "Purchase Invoice": ["name", "is_return"],
        "Purchase Receipt": ["name", "is_return"],
        "Subcontracting Receipt": ["name", "is_return"],
        "Stock Entry": ["name", "purpose", "is_return", "bill_from_gstin", "bill_to_gstin"],
        "Asset Movement": ["name", "purpose", "bill_from_gstin", "bill_to_gstin"],
    };
    const fields = fields_by_doctype[doctype];
    if (!fields) return {};

    const docs = await frappe.db.get_list(doctype, {
        filters: { name: ["in", docnames] },
        fields,
        limit: docnames.length,
    });
    if (!docs.length) return {};

    const key_of = (doc) => {
        switch (doctype) {
            case "Delivery Note":
                return `${doc.is_return}|${doc.company_gstin === doc.billing_address_gstin}`;
            case "Stock Entry":
                return `${doc.purpose}|${doc.is_return}|${doc.bill_from_gstin === doc.bill_to_gstin}`;
            case "Asset Movement":
                return `${doc.purpose}|${doc.bill_from_gstin === doc.bill_to_gstin}`;
            default:
                return `${doc.is_return}`;
        }
    };

    const shared_key = key_of(docs[0]);
    const differing = docs.filter((doc) => key_of(doc) !== shared_key).map((doc) => doc.name);

    if (differing.length) {
        frappe.throw(
            __(
                "Cannot update transporter details for documents with different supply details:<br><br>{0}",
                [differing.join("<br>")],
            )
        );
    }

    const { name, ...shared_values } = docs[0];
    return shared_values;
}

function show_bulk_transporter_dialog(doctype, docnames, shared_values = {}) {
    const d = get_generate_e_waybill_dialog(
        {
            title: __("Update Transporter Detail"),
            primary_action_label: __("Update Documents"),
            // vehicle/lr edits must not relabel this to Generate / Download JSON
            keep_primary_action_label: true,
            primary_action(values) {
                d.hide();

                frappe.call({
                    method: "india_compliance.gst_india.utils.e_waybill.bulk_update_transporter_in_docs",
                    args: {
                        doctype,
                        docnames,
                        values,
                    },
                });
            },
        },
        { doctype, doc: shared_values },
    );

    d.show();
}

function get_generate_e_waybill_dialog(opts, frm) {
    if (!frm) frm = { doc: {} };
    const is_foreign_transaction =
        frm.doc.gst_category === "Overseas" && frm.doc.place_of_supply === "96-Other Countries";

    const ewaybill_defaults = get_sub_suppy_type_options(frm, is_foreign_transaction);

    const fields = [
        {
            label: "Document Details",
            fieldname: "section_doc_details",
            fieldtype: "Section Break",
            // collapsible: ewaybill_defaults.sub_supply_type.length === 1,
        },
        {
            label: "Supply Type",
            fieldname: "supply_type",
            fieldtype: "Data",
            read_only: 1,
            default: ewaybill_defaults.supply_type,
        },
        {
            label: "Document Type",
            fieldname: "document_type",
            fieldtype: "Data",
            read_only: 1,
            default: ewaybill_defaults.document_type,
        },
        {
            fieldtype: "Column Break",
        },
        {
            label: "Sub Supply Type",
            fieldname: "sub_supply_type",
            fieldtype: "Select",
            options: ewaybill_defaults.sub_supply_type.join("\n"),
            default: ewaybill_defaults.sub_supply_type[0],
            read_only: ewaybill_defaults.sub_supply_type.length === 1,
            reqd: ewaybill_defaults.sub_supply_type.length !== 1,
        },
        {
            label: "Sub Supply Description",
            fieldname: "sub_supply_desc",
            fieldtype: "Data",
            depends_on: "eval: doc.sub_supply_type == 'Others'",
            mandatory_depends_on: "eval: doc.sub_supply_type == 'Others'",
            default: ewaybill_defaults.sub_supply_desc,
        },
        {
            label: "Part A",
            fieldname: "section_part_a",
            fieldtype: "Section Break",
        },
        {
            label: "Transporter",
            fieldname: "transporter",
            fieldtype: "Link",
            options: "Supplier",
            default: frm.doc.transporter,
            get_query: () => {
                return {
                    filters: {
                        is_transporter: 1,
                    },
                };
            },
            onchange: () => update_gst_tranporter_id(d),
        },
        {
            label: "Distance (in km)",
            fieldname: "distance",
            fieldtype: "Int",
            default: frm.doc.distance || 0,
            description: "Set as zero to update distance as per the e-Waybill portal (if available)",
        },
        {
            fieldtype: "Column Break",
        },
        {
            label: "GST Transporter ID",
            fieldname: "gst_transporter_id",
            fieldtype: "Data",
            default: frm.doc.gst_transporter_id?.length == 15 ? frm.doc.gst_transporter_id : "",
            onchange: () => validate_gst_transporter_id(d, frm.doc),
        },
        {
            label: "Part B",
            fieldname: "section_part_b",
            fieldtype: "Section Break",
        },

        {
            label: "Vehicle No",
            fieldname: "vehicle_no",
            fieldtype: "Data",
            default: frm.doc.vehicle_no,
            onchange: () => {
                if (!opts.keep_primary_action_label) update_generation_dialog(d, frm.doc);
            },
        },
        {
            label: "Transport Receipt No",
            fieldname: "lr_no",
            fieldtype: "Data",
            default: frm.doc.lr_no,
            onchange: () => {
                if (!opts.keep_primary_action_label) update_generation_dialog(d, frm.doc);
            },
        },
        {
            label: "Transport Receipt Date",
            fieldname: "lr_date",
            fieldtype: "Date",
            default: frm.doc.lr_date || "Today",
            mandatory_depends_on: "eval:doc.lr_no",
        },
        {
            fieldtype: "Column Break",
        },

        {
            label: "Mode Of Transport",
            fieldname: "mode_of_transport",
            fieldtype: "Select",
            options: `\nRoad\nAir\nRail\nShip`,
            default: frm.doc.mode_of_transport || "Road",
            onchange: () => {
                if (!opts.keep_primary_action_label) update_generation_dialog(d, frm.doc);
                update_vehicle_type(d, frm);
            },
        },
        {
            label: "GST Vehicle Type",
            fieldname: "gst_vehicle_type",
            fieldtype: "Select",
            options: `Regular\nOver Dimensional Cargo (ODC)`,
            depends_on: 'eval:["Road", "Ship"].includes(doc.mode_of_transport)',
            read_only_depends_on: "eval: doc.mode_of_transport == 'Ship'",
            default: frm.doc.gst_vehicle_type || "Regular",
        },
    ];

    if (["Sales Invoice", "Delivery Note"].includes(frm.doctype) && is_foreign_transaction) {
        fields.splice(5, 0, {
            label: "Origin Port / Border Checkpost Address",
            fieldname: "port_address",
            fieldtype: "Link",
            options: "Address",
            default: frm.doc.port_address,
            reqd: frm.doc?.__onload?.shipping_address_in_india != true,
            get_query: () => {
                return {
                    filters: {
                        country: "India",
                    },
                };
            },
        });
    }

    opts.fields = fields;

    // HACK!
    // To prevent triggering of change event on input twice
    frappe.ui.form.ControlData.trigger_change_on_input_event = false;
    const d = new frappe.ui.Dialog(opts);
    frappe.ui.form.ControlData.trigger_change_on_input_event = true;

    return d;
}

const SUBCONTRACTING_INWARD_SUB_SUPPLY_DESC = {
    "Subcontracting Delivery": "Job Work Delivery",
    "Return Raw Material to Customer": "Return Raw Material",
};

function get_sub_suppy_type_options(frm, is_foreign_transaction) {
    let supply_type, sub_supply_type, sub_supply_desc, document_type;

    if (frm.doctype === "Delivery Note") {
        const same_gstin = frm.doc.billing_address_gstin == frm.doc.company_gstin;

        if (frm.doc.is_return) {
            supply_type = "Inward";
            document_type = "Delivery Challan";
            if (same_gstin) {
                sub_supply_type = ["For Own Use", "Exhibition or Fairs", "Others"];
            } else {
                sub_supply_type = ["Job Work Returns", "SKD/CKD", "Others"];
            }
        } else {
            supply_type = "Outward";
            document_type = "Delivery Challan";
            if (same_gstin) {
                sub_supply_type = [
                    "For Own Use",
                    "Exhibition or Fairs",
                    "Line Sales",
                    "Recipient Not Known",
                    "Others",
                ];
            } else {
                sub_supply_type = ["Job Work", "SKD/CKD", "Others"];
            }
        }
    } else if (frm.doctype === "Stock Entry") {
        document_type = "Delivery Challan";

        if (frm.doc.purpose === "Send to Subcontractor") {
            supply_type = "Outward";
            sub_supply_type = ["Job Work"];
        } else if (india_compliance.is_subcontracting_inward_entry(frm.doc)) {
            supply_type = "Outward";
            sub_supply_type = ["Others"];
            sub_supply_desc = SUBCONTRACTING_INWARD_SUB_SUPPLY_DESC[frm.doc.purpose];
        } else if (["Material Transfer", "Material Issue"].includes(frm.doc.purpose)) {
            const same_gstin = frm.doc.bill_from_gstin === frm.doc.bill_to_gstin;

            if (frm.doc.is_return) {
                supply_type = "Inward";
                sub_supply_type = ["Job Work Returns"];
            } else if (same_gstin) {
                supply_type = "Outward";
                sub_supply_type = [
                    "For Own Use",
                    "Exhibition or Fairs",
                    "Line Sales",
                    "Recipient Not Known",
                    "Others",
                ];
            } else {
                supply_type = "Outward";
                sub_supply_type = ["Job Work", "SKD/CKD", "Others"];
            }
        } else {
            // other purposes have no e-Waybill generation defaults; keep the dialog usable
            supply_type = "Outward";
            sub_supply_type = ["Others"];
        }
    } else if (frm.doctype === "Asset Movement") {
        // NIC allows "For Own Use" only when both sides share the same GSTIN
        const same_gstin = frm.doc.bill_from_gstin === frm.doc.bill_to_gstin;
        const is_inward = frm.doc.purpose === "Receipt";

        document_type = "Delivery Challan";
        supply_type = is_inward ? "Inward" : "Outward";
        sub_supply_type = same_gstin
            ? ["For Own Use", "Exhibition or Fairs", "Others"]
            : [is_inward ? "Job Work Returns" : "Job Work", "SKD/CKD", "Others"];
    } else if (frm.doctype === "Sales Invoice" && !frm.doc.is_return && is_foreign_transaction) {
        supply_type = "Outward";
        sub_supply_type = ["Export"];
        document_type = frm.doc.is_export_with_gst ? "Tax Invoice" : "Bill of Supply";
    } else {
        const key = `${frm.doctype}_${frm.doc.is_return || 0}`;
        const default_supply_types = {
            "Sales Invoice_0": {
                supply_type: "Outward",
                sub_supply_type: ["Supply"],
                document_type: "Tax Invoice",
            },
            "Sales Invoice_1": {
                supply_type: "Inward",
                sub_supply_type: ["Sales Return"],
                document_type: "Delivery Challan",
            },
            "Purchase Invoice_0": {
                supply_type: "Inward",
                sub_supply_type: ["Supply"],
                document_type: "Tax Invoice",
            },
            "Purchase Invoice_1": {
                supply_type: "Outward",
                sub_supply_type: ["Others"],
                sub_supply_desc: "Purchase Return",
                document_type: "Others",
            },
            "Purchase Receipt_0": {
                supply_type: "Inward",
                sub_supply_type: ["Supply"],
                document_type: "Tax Invoice",
            },
            "Purchase Receipt_1": {
                supply_type: "Outward",
                sub_supply_type: ["Others"],
                sub_supply_desc: "Purchase Return",
                document_type: "Delivery Challan",
            },
            "Subcontracting Receipt_0": {
                supply_type: "Inward",
                sub_supply_type: ["Job Work Returns"],
                document_type: "Delivery Challan",
            },
            "Subcontracting Receipt_1": {
                supply_type: "Outward",
                sub_supply_type: ["Job Work"],
                document_type: "Delivery Challan",
            },
        };

        return default_supply_types[key];
    }

    return { supply_type, sub_supply_type, sub_supply_desc, document_type };
}

function show_fetch_if_generated_dialog(frm) {
    const d = new frappe.ui.Dialog({
        title: __("Fetch e-Waybill"),
        fields: [
            {
                label: "e-Waybill Date",
                fieldname: "e_waybill_date",
                fieldtype: "Date",
                default: frappe.datetime.get_today(),
                description: __(
                    "Retrieve the e-Waybill that was already generated for this invoice on the specified date.",
                ),
            },
        ],
        primary_action_label: __("Fetch"),
        primary_action(values) {
            frappe.call({
                method: "india_compliance.gst_india.utils.e_waybill.find_matching_e_waybill",
                args: {
                    doctype: frm.doctype,
                    docname: frm.doc.name,
                    e_waybill_date: values.e_waybill_date,
                },
                callback: () => frm.refresh(),
            });
            d.hide();
        },
    });

    d.show();
}
function show_mark_e_waybill_as_generated_dialog(frm) {
    const d = new frappe.ui.Dialog({
        title: __("Update e-Waybill Details"),
        fields: [
            {
                label: "e-Waybill Number",
                fieldname: "ewaybill",
                fieldtype: "Data",
                reqd: 1,
            },
            {
                label: "e-Waybill Date",
                fieldname: "e_waybill_date",
                fieldtype: "Datetime",
                reqd: 1,
            },
            {
                label: "Valid Upto",
                fieldname: "valid_upto",
                fieldtype: "Datetime",
                reqd: 1,
            },
        ],
        primary_action_label: __("Update"),
        primary_action(values) {
            frappe.call({
                method: "india_compliance.gst_india.utils.e_waybill.mark_e_waybill_as_generated",
                args: {
                    doctype: frm.doctype,
                    docname: frm.doc.name,
                    values,
                },
                callback: () => {
                    d.hide();
                    frm.refresh();
                },
            });
        },
    });

    d.show();
}

function add_cancel_e_waybill_button(frm) {
    if (!can_cancel_e_waybill(frm)) return;

    frm.add_custom_button(__("Cancel"), () => show_cancel_e_waybill_dialog(frm), "e-Waybill");

    india_compliance.make_text_red("e-Waybill", "Cancel");
}

// true: go ahead with the cancel, false: stop
function confirm_portal_cancellation(frm) {
    // IRN cancel takes its e-Waybill with it
    if (frm.doc.irn) return confirm_irn_cancellation(frm);

    if (frm.doc.ewaybill) return confirm_e_waybill_cancellation(frm);

    return Promise.resolve(true);
}

function confirm_e_waybill_cancellation(frm) {
    if (!is_e_waybill_api_enabled(frm) || !is_e_waybill_cancellable(frm))
        return india_compliance.warn(
            __("Cannot Cancel e-Waybill"),
            __(
                `The e-Waybill created against this document cannot be
                        cancelled.<br><br>

                        Do you want to continue anyway?`,
            ),
        );

    // auto-cancelled after the document is cancelled
    if (gst_settings.auto_cancel_e_waybill) return Promise.resolve(true);

    return show_cancel_e_waybill_dialog(frm, { before_doc_cancel: true });
}

// true if the portal cancelled it; frappe shows any error
function cancel_on_portal(frm, method, args, btn) {
    return frappe.xcall(method, args, null, { btn }).then(
        () => {
            frm.refresh();
            return true;
        },
        () => false,
    );
}

// true: e-Waybill cancelled or skipped, false: backed out
function show_cancel_e_waybill_dialog(frm, { before_doc_cancel = false } = {}) {
    return new Promise((resolve) => {
        const d = new frappe.ui.Dialog({
            title: __("Cancel e-Waybill"),
            fields: get_cancel_e_waybill_dialog_fields(frm),
            primary_action_label: __("Cancel"),
            async primary_action(values) {
                const cancelled = await cancel_on_portal(
                    frm,
                    "india_compliance.gst_india.utils.e_waybill.cancel_e_waybill",
                    { doctype: frm.doctype, docname: frm.doc.name, values },
                    d.get_primary_btn(),
                );

                // failed: keep the dialog open to retry, skip or close
                if (!cancelled) return;

                d.onhide = null;
                d.hide();
                resolve(true);
            },
            onhide: () => resolve(false), // closed without acting
        });

        if (before_doc_cancel) {
            d.set_secondary_action_label(__("Cancel Document Only"));
            d.set_secondary_action(() => {
                d.onhide = null;
                d.hide();
                resolve(true);
            });
        }

        india_compliance.primary_to_danger_btn(d);
        d.show();
    });
}

function show_mark_e_waybill_as_cancelled_dialog(frm) {
    const fields = get_cancel_e_waybill_dialog_fields(frm);
    fields.push({
        label: "Cancelled On",
        fieldname: "cancelled_on",
        fieldtype: "Datetime",
        reqd: 1,
        default: frappe.datetime.now_datetime(),
    });

    const d = new frappe.ui.Dialog({
        title: __("Update Cancelled e-Waybill Details"),
        fields: fields,
        primary_action_label: __("Update"),
        primary_action(values) {
            frappe.call({
                method: "india_compliance.gst_india.utils.e_waybill.mark_e_waybill_as_cancelled",
                args: {
                    doctype: frm.doctype,
                    docname: frm.doc.name,
                    values,
                },
                callback: () => {
                    d.hide();
                    frm.refresh();
                },
            });
        },
    });

    d.show();
}

function get_cancel_e_waybill_dialog_fields(frm) {
    return [
        {
            label: "e-Waybill",
            fieldname: "ewaybill",
            fieldtype: "Data",
            read_only: 1,
            default: frm.doc.ewaybill,
        },
        {
            label: "Reason",
            fieldname: "reason",
            fieldtype: "Select",
            reqd: 1,
            default: gst_settings.reason_for_e_waybill_cancellation || "Data Entry Mistake",
            options: ["Duplicate", "Order Cancelled", "Data Entry Mistake", "Others"],
        },
        {
            label: "Remark",
            fieldname: "remark",
            fieldtype: "Data",
            mandatory_depends_on: "eval: doc.reason == 'Others'",
        },
    ];
}

// one dialog for vehicle and/or transporter; both at once become two pages
async function show_update_e_waybill_dialog(frm, { vehicle = false, transporter = false }) {
    const both = vehicle && transporter;
    const steps = { vehicle, transporter };
    const page = (name) => (both ? `eval: doc.page == '${name}'` : "");
    const source_address = vehicle ? await get_source_destination_address(frm, "source_address") : {};

    const vehicle_fields = [
        {
            fieldtype: "Section Break",
            label: __("Vehicle Details"),
            depends_on: page("vehicle"),
        },
        {
            label: "Place of Change",
            fieldname: "place_of_change",
            fieldtype: "Data",
            reqd: 1,
            default: source_address.city,
        },
        {
            label: "Vehicle No",
            fieldname: "vehicle_no",
            fieldtype: "Data",
            default: frm.doc.vehicle_no,
            mandatory_depends_on: "eval: ['Road', 'Ship'].includes(doc.mode_of_transport)",
        },
        {
            label: "Transport Receipt No",
            fieldname: "lr_no",
            fieldtype: "Data",
            default: frm.doc.lr_no,
            mandatory_depends_on: "eval: ['Rail', 'Air', 'Ship'].includes(doc.mode_of_transport)",
        },
        {
            fieldtype: "Column Break",
        },
        {
            label: "Mode Of Transport",
            fieldname: "mode_of_transport",
            fieldtype: "Select",
            options: `\nRoad\nAir\nRail\nShip`,
            default: frm.doc.mode_of_transport,
            mandatory_depends_on: "eval: doc.lr_no",
            onchange: () => update_vehicle_type(d, frm),
        },
        {
            label: "State",
            fieldname: "state",
            fieldtype: "Autocomplete",
            options: frappe.boot.india_state_options.join("\n"),
            reqd: 1,
            default: source_address.state,
        },
        {
            label: "GST Vehicle Type",
            fieldname: "gst_vehicle_type",
            fieldtype: "Select",
            options: `Regular\nOver Dimensional Cargo (ODC)`,
            depends_on: 'eval:["Road", "Ship"].includes(doc.mode_of_transport)',
            read_only_depends_on: "eval: doc.mode_of_transport == 'Ship'",
            default: frm.doc.gst_vehicle_type,
        },
        {
            label: "Transport Receipt Date",
            fieldname: "lr_date",
            fieldtype: "Date",
            default: frm.doc.lr_date,
            mandatory_depends_on: "eval:doc.lr_no",
        },
        {
            fieldtype: "Section Break",
            depends_on: page("vehicle"),
        },
        {
            fieldname: "reason",
            label: "Reason",
            fieldtype: "Select",
            options: ["Due to Break Down", "Due to Trans Shipment", "First Time", "Others"],
            reqd: 1,
        },
        {
            fieldtype: "Column Break",
        },
        {
            fieldname: "remark",
            label: "Remark",
            fieldtype: "Data",
            mandatory_depends_on: 'eval: doc.reason == "Others"',
        },
    ];

    const transporter_fields = [
        {
            fieldtype: "Section Break",
            label: __("Transporter Details"),
            depends_on: page("transporter"),
        },
        {
            label: "Transporter",
            fieldname: "transporter",
            fieldtype: "Link",
            options: "Supplier",
            default: frm.doc.transporter,
            get_query: () => {
                return {
                    filters: {
                        is_transporter: 1,
                    },
                };
            },
            onchange: () => update_gst_tranporter_id(d),
        },
        {
            fieldtype: "Column Break",
        },
        {
            label: "GST Transporter ID",
            fieldname: "gst_transporter_id",
            fieldtype: "Data",
            mandatory_depends_on: "eval: doc.page == 'transporter'",
            default:
                frm.doc.gst_transporter_id && frm.doc.gst_transporter_id.length === 15
                    ? frm.doc.gst_transporter_id
                    : "",
            onchange: () => validate_gst_transporter_id(d, frm.doc),
        },
    ];

    frappe.ui.form.ControlData.trigger_change_on_input_event = false;
    const d = new frappe.ui.Dialog({
        title: both
            ? __("Update e-Waybill")
            : vehicle
              ? __("Update Vehicle Information")
              : __("Update Transporter"),
        fields: [
            {
                label: "e-Waybill",
                fieldname: "ewaybill",
                fieldtype: "Data",
                read_only: 1,
                default: frm.doc.ewaybill,
            },
            {
                fieldname: "page",
                fieldtype: "Data",
                hidden: 1,
                default: vehicle ? "vehicle" : "transporter",
            },
            ...(vehicle ? vehicle_fields : []),
            ...(transporter ? transporter_fields : []),
            {
                fieldtype: "Section Break",
                depends_on: page(transporter ? "transporter" : "vehicle"),
            },
            {
                label: "Update e-Waybill Print/Data",
                fieldname: "update_e_waybill_data",
                fieldtype: "Check",
                default: gst_settings.fetch_e_waybill_data,
            },
        ],
        primary_action_label: both ? __("Next") : __("Update"),
        primary_action(values) {
            if (both && values.page === "vehicle") return show_page("transporter");

            update_e_waybill(frm, values, steps).then(() => d.hide());
        },
    });
    // HACK!
    // To prevent triggering of change event on input twice
    frappe.ui.form.ControlData.trigger_change_on_input_event = true;
    d.show();
    if (transporter) validate_gst_transporter_id(d, frm.doc);

    function show_page(name) {
        d.set_value("page", name);

        const last = name === "transporter";
        d.set_primary_action(last ? __("Update") : __("Next"), d.primary_action);
        if (!last) return d.get_secondary_btn().addClass("hide");

        d.set_secondary_action_label(__("Back"));
        d.set_secondary_action(() => show_page("vehicle"));
    }
}

async function update_e_waybill(frm, values, steps) {
    const call = (method, values) =>
        frappe.call({
            method: `india_compliance.gst_india.utils.e_waybill.${method}`,
            args: { doctype: frm.doctype, docname: frm.doc.name, values },
            freeze: true,
        });

    try {
        if (frm.is_dirty()) {
            Object.assign(frm.doc, await get_saved_transport_fields(frm));
            await frm._save_without_e_waybill_check("Update");
        }

        // portal takes Part-B from the generator only while no transporter is assigned, so vehicle goes first
        if (steps.vehicle) {
            await call("update_vehicle_info", {
                ...values,
                update_e_waybill_data: steps.transporter ? 0 : values.update_e_waybill_data,
            });
            steps.vehicle = false;
        }
        if (steps.transporter) await call("update_transporter", values);
    } finally {
        frm.refresh();
    }
}

async function show_extend_validity_dialog(frm) {
    const { valid_upto, extension_scheduled } = frm.doc.__onload?.e_waybill_info || {};
    if (!valid_upto) return;

    const scheduled_time = get_hours(valid_upto, 1, "DD-MM-YYYY HH:mm A");
    const can_extend_now = can_extend_e_waybill_now(valid_upto);
    const destination_address = await get_source_destination_address(frm, "destination_address");
    const is_in_movement = "eval: doc.consignment_status === 'In Movement'";
    const is_in_transit = "eval: doc.consignment_status === 'In Transit'";

    const d = new frappe.ui.Dialog({
        title: __("Extend Validity"),
        fields: [
            {
                label: "e-Waybill",
                fieldname: "ewaybill",
                fieldtype: "Data",
                read_only: 1,
                default: frm.doc.ewaybill,
            },
            {
                label: "Vehicle No",
                fieldname: "vehicle_no",
                fieldtype: "Data",
                default: frm.doc.vehicle_no,
                mandatory_depends_on: "eval: doc.mode_of_transport === 'Road'",
            },
            {
                label: "Remaining Distance (in km)",
                fieldname: "remaining_distance",
                fieldtype: "Int",
                default: frm.doc.distance,
                reqd: 1,
            },
            {
                fieldtype: "Column Break",
            },
            {
                label: "Consignment Status",
                fieldname: "consignment_status",
                fieldtype: "Select",
                options: `In Movement\nIn Transit`,
                default: "In Movement",
                reqd: 1,
                onchange: () => update_transit_type(d),
            },
            {
                label: "Mode Of Transport",
                fieldname: "mode_of_transport",
                fieldtype: "Select",
                options: `\nRoad\nAir\nRail\nShip`,
                default: frm.doc.mode_of_transport,
                depends_on: is_in_movement,
                mandatory_depends_on: is_in_movement,
                onchange: () => update_transit_type(d),
            },
            {
                label: "Transit Type",
                fieldname: "transit_type",
                fieldtype: "Select",
                options: `\nRoad\nWarehouse\nOthers`,
                depends_on: is_in_transit,
                mandatory_depends_on: is_in_transit,
            },
            {
                label: "Transport Receipt No",
                fieldname: "lr_no",
                fieldtype: "Data",
                default: frm.doc.lr_no,
                depends_on: is_in_movement,
                mandatory_depends_on:
                    "eval: ['Rail', 'Air', 'Ship'].includes(doc.mode_of_transport) && doc.consignment_status === 'In Movement'",
            },
            {
                label: "Transport Receipt Date",
                fieldname: "lr_date",
                fieldtype: "Date",
                default: frm.doc.lr_date || "Today",
                mandatory_depends_on: "eval:doc.lr_no",
            },
            {
                fieldtype: "Section Break",
            },
            {
                label: "Address Line1",
                fieldname: "address_line1",
                fieldtype: "Data",
                default: destination_address.address_line1,
                depends_on: is_in_transit,
                mandatory_depends_on: is_in_transit,
            },
            {
                label: "Address Line2",
                fieldname: "address_line2",
                fieldtype: "Data",
                default: destination_address.address_line2,
                depends_on: is_in_transit,
                mandatory_depends_on: is_in_transit,
            },
            {
                label: "Address Line3",
                fieldname: "address_line3",
                fieldtype: "Data",
                default: destination_address.city,
                depends_on: is_in_transit,
                mandatory_depends_on: is_in_transit,
            },
            {
                fieldtype: "Column Break",
            },
            {
                label: "Current Place",
                fieldname: "current_place",
                fieldtype: "Data",
                reqd: 1,
                default: destination_address.city,
            },
            {
                label: "Current Pincode",
                fieldname: "current_pincode",
                fieldtype: "Data",
                reqd: 1,
                default: destination_address.pincode,
            },
            {
                label: "Current State",
                fieldname: "current_state",
                fieldtype: "Autocomplete",
                options: frappe.boot.india_state_options.join("\n"),
                reqd: 1,
                default: destination_address.state,
            },
            {
                fieldtype: "Section Break",
            },
            {
                fieldname: "reason",
                label: "Reason",
                fieldtype: "Select",
                options: [
                    "Natural Calamity",
                    "Law and Order Situation",
                    "Transshipment",
                    "Accident",
                    "Others",
                ],
                reqd: 1,
            },
            {
                label: "Update e-Waybill Print/Data",
                fieldname: "update_e_waybill_data",
                fieldtype: "Check",
                default: gst_settings.fetch_e_waybill_data,
            },
            {
                fieldtype: "Column Break",
            },
            {
                fieldname: "remark",
                label: "Remark",
                fieldtype: "Data",
                mandatory_depends_on: 'eval: doc.reason === "Others"',
            },
        ],
        primary_action_label: __("Extend"),
        primary_action(values) {
            frappe.call({
                method: "india_compliance.gst_india.utils.e_waybill.extend_validity",
                args: {
                    doctype: frm.doctype,
                    docname: frm.doc.name,
                    values,
                },
                callback: () => frm.refresh(),
            });
            if (can_extend_now) d.hide();
        },
    });
    if (!can_extend_now) {
        d.get_primary_btn().addClass("disabled");
        d.set_secondary_action(() => schedule_e_waybill_extension(frm, d, scheduled_time));
        d.set_secondary_action_label(__("Schedule"));
    }
    if (extension_scheduled) {
        display_extension_scheduled_message(d, scheduled_time);
        prefill_data_from_e_waybill_log(frm, d);
    }
    d.show();
}

function schedule_e_waybill_extension(frm, dialog, scheduled_time) {
    const values = dialog.get_values();
    if (values) {
        frappe.call({
            method: "india_compliance.gst_india.utils.e_waybill.schedule_ewaybill_for_extension",
            args: {
                doctype: frm.doctype,
                docname: frm.docname,
                values,
                scheduled_time,
            },
            callback: () => {
                if (frm.doc.__onload?.e_waybill_info) {
                    frm.doc.__onload.e_waybill_info.extension_scheduled = 1;
                }
            },
        });
    }
    dialog.hide();
}

function display_extension_scheduled_message(dialog, scheduled_time) {
    const message = `<div>Already scheduled for ${scheduled_time}</div>`;
    $(message).prependTo(dialog.footer);
}

function prefill_data_from_e_waybill_log(frm, dialog) {
    frappe.db.get_value("e-Waybill Log", frm.doc.ewaybill, ["extension_data"]).then((response) => {
        const values = response.message;
        const extension_data = JSON.parse(values.extension_data);

        dialog.set_values(extension_data);
    });
}

function is_e_waybill_valid(frm) {
    const e_waybill_info = frm.doc.__onload && frm.doc.__onload.e_waybill_info;
    return (
        e_waybill_info &&
        (!e_waybill_info.valid_upto ||
            frappe.datetime.convert_to_user_tz(e_waybill_info.valid_upto, false).diff() > 0)
    );
}

async function has_e_waybill_threshold_met(frm) {
    const threshold = await get_e_waybill_threshold(frm);
    if (threshold != null && Math.abs(frm.doc.base_grand_total) >= threshold) {
        return true;
    }

    return false;
}

async function get_e_waybill_threshold(frm) {
    const { message } = await frappe.call(
        "india_compliance.gst_india.utils.e_waybill.get_e_waybill_threshold",
        { doctype: frm.doctype, docname: frm.doc.name },
    );

    if (message === undefined) {
        return Infinity;
    }

    return message;
}

function is_e_waybill_applicable(frm, show_message) {
    /**
     * Defines supported conditions where e-Waybill is applicable
     * and it's generation is supported.
     */
    return new E_WAYBILL_CLASS[frm.doctype](frm).is_e_waybill_applicable(show_message);
}

function is_e_waybill_api_enabled(frm) {
    return new E_WAYBILL_CLASS[frm.doctype](frm).is_e_waybill_api_enabled();
}

function is_e_waybill_generatable(frm, show_message) {
    /**
     * Checks if all information required to generate e-Waybill is available.
     */
    return new E_WAYBILL_CLASS[frm.doctype](frm).is_e_waybill_generatable(show_message);
}

function get_hours(date, hours, date_time_format = frappe.defaultDatetimeFormat) {
    return moment(date).add(hours, "hours").format(date_time_format);
}

function can_extend_e_waybill_now(valid_upto) {
    const extend_after = get_hours(valid_upto, -8);
    const extend_before = get_hours(valid_upto, 8);
    const now = frappe.datetime.now_datetime();

    if (extend_after < now && now < extend_before) return true;
    return false;
}

function has_extend_validity_expired(frm) {
    const valid_upto = frm.doc.__onload?.e_waybill_info?.valid_upto;
    const extend_before = get_hours(valid_upto, 8);
    const now = frappe.datetime.now_datetime();

    if (now > extend_before) return true;
    return false;
}

function is_e_waybill_cancellable(frm) {
    const e_waybill_info = frm.doc.__onload && frm.doc.__onload.e_waybill_info;
    return (
        e_waybill_info &&
        frappe.datetime.convert_to_user_tz(e_waybill_info.created_on, false).add("days", 1).diff() > 0
    );
}

function can_cancel_e_waybill(frm) {
    return (
        frm.doc.ewaybill &&
        is_e_waybill_cancellable(frm) &&
        frappe.perm.has_perm(frm.doctype, 0, "cancel", frm.doc.name)
    );
}

async function update_gst_tranporter_id(dialog) {
    let transporter_id = "";
    const transporter = dialog.get_value("transporter");
    if (transporter) {
        const { message: response } = await frappe.db.get_value(
            "Supplier",
            transporter,
            "gst_transporter_id",
        );
        transporter_id = response?.gst_transporter_id || "";
    }

    dialog.set_value("gst_transporter_id", transporter_id);
}

function validate_gst_transporter_id(dialog, doc) {
    india_compliance.validate_gst_transporter_id(dialog.get_value("gst_transporter_id"), doc);
}

function update_generation_dialog(dialog, doc) {
    const dialog_values = dialog.get_values(true);
    const primary_action_label = get_primary_action_label_for_generation(dialog_values);

    dialog.set_df_property("gst_transporter_id", "reqd", primary_action_label.includes("Part A") ? 1 : 0);

    if (is_empty(doc)) return;

    set_primary_action_label(dialog, primary_action_label);
}

function get_primary_action_label_for_generation(doc) {
    const label = india_compliance.is_api_enabled() ? __("Generate") : __("Download JSON");

    if (are_transport_details_available(doc)) {
        return label;
    }

    return label + " (Part A)";
}

function is_empty(obj) {
    for (let prop in obj) {
        if (Object.hasOwn(obj, prop)) {
            return false;
        }
    }
    return true;
}

function are_transport_details_available(doc) {
    return (
        (doc.mode_of_transport == "Road" && doc.vehicle_no) ||
        (["Air", "Rail"].includes(doc.mode_of_transport) && doc.lr_no) ||
        (doc.mode_of_transport == "Ship" && doc.lr_no && doc.vehicle_no)
    );
}

function update_vehicle_type(dialog, frm) {
    dialog.set_value("gst_vehicle_type", get_vehicle_type(dialog.get_values(true), frm.doc.gst_vehicle_type));
}

function get_vehicle_type(doc, saved_type) {
    if (doc.mode_of_transport == "Road") return saved_type || "Regular";
    if (doc.mode_of_transport == "Ship") return "Over Dimensional Cargo (ODC)";
    return "";
}

function update_transit_type(dialog) {
    dialog.set_value("transit_type", get_transit_type(dialog.get_values(true)));
}

function get_transit_type(dialog) {
    if (dialog.consignment_status === "In Movement") return "";
    if (dialog.consignment_status === "In Transit") {
        if (dialog.mode_of_transport === "Road") return "Road";
        else return "Others";
    }
}

function show_e_waybill_generatable_status(frm, is_ewb_generatable) {
    if (frm.doc.docstatus === 0 && is_ewb_generatable) {
        frm._ewb_message_list = [__("Please submit the doc to generate e-Waybill.")];
    }

    frappe.msgprint({
        title: is_ewb_generatable ? __("e-Waybill can be generated") : __("e-Waybill cannot be generated"),
        message: frm._ewb_message_list,
        as_list: true,
        indicator: is_ewb_generatable ? "green" : "red",
    });
}

/********
 * Utils
 *******/

function get_e_waybill_file_name(docname) {
    let prefix = "Bulk";
    if (docname) {
        prefix = docname.replaceAll(/[^\w_.)( -]/g, "");
    }

    return `${prefix}_e-Waybill_Data_${frappe.utils.get_random(5)}.json`;
}

function set_primary_action_label(dialog, primary_action_label) {
    dialog.get_primary_btn().removeClass("hide").html(primary_action_label);
}

async function get_source_destination_address(frm, address_type) {
    let address = await frappe.call({
        method: "india_compliance.gst_india.utils.e_waybill.get_source_destination_address",
        args: {
            doctype: frm.doctype,
            docname: frm.docname,
            address_type: address_type,
        },
    });

    return address?.message;
}

function can_update_e_waybill(frm) {
    return (
        is_e_waybill_api_enabled(frm) &&
        is_e_waybill_valid(frm) &&
        frappe.perm.has_perm(frm.doctype, 0, "submit", frm.doc.name)
    );
}

function toggle_transport_fields(frm) {
    const editable = !frm.doc.ewaybill || can_update_e_waybill(frm);
    frm.toggle_enable([...E_WAYBILL_TRANSPORTER_FIELDS, ...E_WAYBILL_VEHICLE_FIELDS], editable);

    frm.toggle_enable("gst_vehicle_type", editable && frm.doc.mode_of_transport !== "Ship");
}

async function get_saved_transport_fields(frm) {
    const fields = [...E_WAYBILL_TRANSPORTER_FIELDS, ...E_WAYBILL_VEHICLE_FIELDS].filter(
        (f) => frm.fields_dict[f],
    );
    const { message } = await frappe.db.get_value(frm.doctype, frm.docname, fields);
    return message;
}

function intercept_update_for_e_waybill(frm) {
    if (frm._save_without_e_waybill_check) return;

    frm._save_without_e_waybill_check = frm.save;
    frm.save = async function (action, ...args) {
        if (action === "Update" && (await open_e_waybill_update_dialog(frm))) return;

        return frm._save_without_e_waybill_check(action, ...args);
    };
}

async function open_e_waybill_update_dialog(frm) {
    if (frm.doc.docstatus !== 1 || !frm.doc.ewaybill || !can_update_e_waybill(frm)) return false;

    const saved = await get_saved_transport_fields(frm);
    const changed = Object.keys(saved).filter((f) => (saved[f] || "") != (frm.doc[f] || ""));

    const vehicle = changed.some((f) => E_WAYBILL_VEHICLE_FIELDS.includes(f));
    const transporter = changed.some((f) => E_WAYBILL_TRANSPORTER_FIELDS.includes(f));
    if (!vehicle && !transporter) return false;

    show_update_e_waybill_dialog(frm, { vehicle, transporter });
    return true;
}

// ask before cancelling: from the Cancel button or a workflow action
function setup_cancel_confirmation(doctype) {
    frappe.ui.form.on(doctype, {
        before_cancel(frm) {
            return confirm_portal_cancellation(frm).then((proceed) => {
                if (!proceed) frappe.validated = false;
            });
        },

        before_workflow_action(frm) {
            if (!is_cancel_transition(frm)) return;

            // unfreeze for the dialog; freeze again before frappe continues
            frappe.dom.unfreeze();

            return confirm_portal_cancellation(frm).then((proceed) => {
                if (!proceed) return new Promise(() => {}); // stop the action

                frappe.dom.freeze();
            });
        },
    });
}

function is_cancel_transition(frm) {
    const state_field = frappe.workflow.get_state_fieldname(frm.doctype); // also loads the workflow
    const workflow = frappe.workflow.workflows[frm.doctype];
    if (!workflow || !frm.selected_workflow_action) return false;

    const transition = workflow.transitions.find(
        (t) => t.action === frm.selected_workflow_action && t.state === frm.doc[state_field],
    );
    const next_state = workflow.states.find((s) => s.state === transition?.next_state);

    return frm.doc.docstatus === 1 && cint(next_state?.doc_status) === 2;
}

function setup_gst_update_notifications(doctype) {
    if (!india_compliance.is_api_enabled()) return;

    frappe.ui.form.on(doctype, {
        setup(frm) {
            frappe.realtime.on("ic_doc_sync", (message) => {
                const doc = message.docs;
                if (doc.doctype !== frm.doctype || doc.name !== frm.doc?.name) return;

                // unsaved changes: leave it to frappe
                if (frm.is_dirty()) return;

                frappe.model.sync(message);
                frm.refresh();
            });
        },
    });
}

function show_sandbox_mode_indicator() {
    $(document).find(".form-sidebar .ic-sandbox-mode").remove();

    if (!gst_settings.sandbox_mode) return;

    const url = frappe.utils.get_form_link("GST Settings", "GST Settings");

    $(document)
        .find(".form-sidebar .sidebar-image-section")
        .after(
            `
            <div class="sidebar-section ic-sandbox-mode">
                <a href="${url}" class="indicator-pill no-indicator-dot yellow">
                    ${__("GST APIs in Sandbox Mode")}
                </a>
            </div>
            `,
        );
}
