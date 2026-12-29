import frappe
from frappe import _

from india_compliance.exceptions import GSTINNotFoundError
from india_compliance.gst_india.api_classes.base import BaseAPI


class PublicAPI(BaseAPI):
    API_NAME = "GST Public"
    BASE_PATH = "gst/gstin"

    def setup(self, doc=None):
        if self.sandbox_mode:
            frappe.throw(_("Autofill Party Information based on GSTIN is not supported in sandbox mode"))

        if doc:
            self.default_log_values.update(
                reference_doctype=doc.doctype,
                reference_name=doc.name,
            )

    def get_gstin_info(self, gstin):
        try:
            return self.get(gstin).data
        except GSTINNotFoundError:
            return frappe._dict(gstin=gstin, status="Invalid")

    def get_returns_info(self, gstin, fy):
        filed_returns = self.get(f"{gstin}/returns", params={"financial_year": fy}).data

        for row in filed_returns:
            # 2026-03 => 032026
            row.return_period = "".join(reversed((row.period or "").split("-")))

        return filed_returns

    def handle_api_error(self, error):
        if error.code == "gstin_not_found":
            raise GSTINNotFoundError(error.message)

        super().handle_api_error(error)
