$(document).on("app_ready", async function () {
    if (!frappe.boot.sysdefaults?.needs_api_access_notification) return;

    // let other processes finish
    await new Promise((resolve) => setTimeout(resolve, 700));
    const d = frappe.msgprint({
        title: __("Allow India Compliance's API Address"),
        indicator: "orange",
        message: __(
            `Your server can't reach <strong>api.taxrail.dev</strong>, the address India Compliance
            now uses for GST APIs. A firewall may be blocking it.
            <br><br>

            Please ask whoever manages your network to allow outgoing HTTPS (port 443) to
            <strong>api.taxrail.dev</strong>.
            <br><br>

            Nothing has stopped working: until then, India Compliance uses its earlier address,
            asp.resilient.tech.`,
        ),
    });

    d.custom_onhide = () => {
        frappe.xcall("india_compliance.gst_india.api_classes.api_url.disable_api_access_notification");
    };
});
