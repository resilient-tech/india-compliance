const DOCTYPE = "Sales Invoice";

const erpnext_onload = frappe.listview_settings[DOCTYPE].onload;
frappe.listview_settings[DOCTYPE].onload = function (list_view) {
    if (erpnext_onload) {
        erpnext_onload(list_view);
    }

    if (!frappe.perm.has_perm(DOCTYPE, 0, "submit")) return;

    if (gst_settings.enable_e_waybill) {
        india_compliance.add_bulk_action(list_view, __("Generate e-Waybill JSON"), generate_e_waybill_json);

        india_compliance.add_bulk_action(
            list_view,
            __("Bulk Update Transporter Detail"),
            show_bulk_update_transporter_dialog,
            [0, 1],
        );

        india_compliance.add_bulk_action(
            list_view,
            __("Enqueue Bulk e-Waybill Generation"),
            enqueue_bulk_e_waybill_generation,
        );
    }

    if (frappe.model.can_print("e-Waybill Log")) {
        india_compliance.add_bulk_action(list_view, __("Print e-Waybill"), bulk_e_waybill_print);
    }

    if (india_compliance.is_e_invoice_enabled())
        india_compliance.add_bulk_action(
            list_view,
            __("Enqueue Bulk e-Invoice Generation"),
            enqueue_bulk_e_invoice_generation,
        );
};

async function generate_e_waybill_json(docnames) {
    const ewb_data = await frappe.xcall(
        "india_compliance.gst_india.utils.e_waybill.generate_e_waybill_json",
        { doctype: DOCTYPE, docnames },
    );

    india_compliance.trigger_file_download(ewb_data, get_e_waybill_file_name());
}

function show_bulk_update_transporter_dialog(docnames) {
    const d = get_generate_e_waybill_dialog(
        {
            title: __("Update Transporter Detail"),
            primary_action_label: __("Update Invoices"),
            primary_action(values) {
                d.hide();

                frappe.call({
                    method: "india_compliance.gst_india.utils.e_waybill.bulk_update_transporter_in_docs",
                    args: {
                        doctype: DOCTYPE,
                        docnames,
                        values,
                    },
                });
            },
        },
        { doctype: DOCTYPE, doc: {} },
    );

    d.show();
}

async function bulk_e_waybill_print(docnames) {
    frappe.call({
        method: "india_compliance.gst_india.utils.e_waybill.get_valid_and_invalid_e_waybill_log",
        args: {
            doctype: DOCTYPE,
            docs: JSON.stringify(docnames),
        },
        callback: function (r) {
            if (r.message) {
                if (r.message.invalid_log.length > 1) {
                    const invalid_docs = r.message.invalid_log.map((doc) => `${doc.link} - ${doc.reason}`);
                    frappe.msgprint(
                        __("Cannot print e-Waybill for following documents:<br><br>{0}", [
                            invalid_docs.join("<br>"),
                        ]),
                    );
                }

                window.open_url_post(
                    "/api/method/frappe.utils.print_format.download_multi_pdf",
                    {
                        doctype: "e-Waybill Log",
                        name: JSON.stringify(r.message.valid_log),
                    },
                    true,
                );
            }
        },
    });
}

async function enqueue_bulk_e_waybill_generation(docnames) {
    india_compliance.enqueue_bulk_generation(
        "india_compliance.gst_india.utils.e_waybill.enqueue_bulk_e_waybill_generation",
        {
            doctype: DOCTYPE,
            docnames,
        },
    );
}

async function enqueue_bulk_e_invoice_generation(docnames) {
    india_compliance.enqueue_bulk_generation(
        "india_compliance.gst_india.utils.e_invoice.enqueue_bulk_e_invoice_generation",
        { docnames },
    );
}
