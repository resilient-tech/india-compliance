# Copyright (c) 2026, Resilient Tech and Contributors
# See license.txt

import glob
import os
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from india_compliance.gst_india.doctype.gst_return_log.gst_return_log import get_file_doc
from india_compliance.gst_india.doctype.gstr_9.gstr_9 import get_log_name
from india_compliance.gst_india.utils.gstr_9.test_gstr_9_books import (
    COMPANY,
    COMPANY_GSTIN,
    YEAR,
    make_fiscal_years,
)
from india_compliance.gst_india.utils.tests import create_sales_invoice
from india_compliance.gst_returns.fields.gstr1 import ItemField
from india_compliance.gst_returns.fields.gstr9 import ITC_CLAIM_PERIOD, POSTING_DATE

LOG_NAME = f"GSTR9-032025-{COMPANY_GSTIN}"
MODULE = "india_compliance.gst_india.doctype.gstr_9.gstr_9"
IN_PROGRESS = {"in_progress": True, "filter_by": ITC_CLAIM_PERIOD}


class TestGSTR9(IntegrationTestCase):
    @classmethod
    def setUpClass(cls):
        # added before the base class's rollback cleanup so it runs after it: the rollback restores deleted files
        cls.addClassCleanup(remove_log_files)
        super().setUpClass()
        make_fiscal_years()

    def setUp(self):
        frappe.db.delete("Sales Invoice", filters={"company": COMPANY})
        frappe.db.delete("File", {"attached_to_doctype": "GST Return Log", "attached_to_name": LOG_NAME})
        frappe.db.delete("GST Return Log", LOG_NAME)

    def test_gstr9_generate_workflow(self):
        """Generate runs the year again when it should not, or keeps a saved year it should run again."""
        self.make_sales_invoice()
        gstr9 = frappe.get_doc({"doctype": "GSTR-9", "company": COMPANY, "company_gstin": COMPANY_GSTIN})

        # generate: the year's one job runs inline in tests, with a progress message a month
        with patch("frappe.publish_realtime") as publish_realtime:
            self.assertEqual(gstr9.generate(COMPANY_GSTIN, YEAR, ITC_CLAIM_PERIOD), IN_PROGRESS)

        calls = [call for call in publish_realtime.call_args_list if call.args[0].startswith("gstr9_")]
        self.assertEqual([call.args[0] for call in calls], ["gstr9_progress"] * 12 + ["gstr9_generated"])
        # to everyone on the page: a colleague waiting on the same year sees it finish
        self.assertTrue(
            all(call.kwargs.get("docname") == "GSTR-9" and "user" not in call.kwargs for call in calls)
        )
        self.assertEqual(frappe.db.get_value("GST Return Log", LOG_NAME, "generation_status"), "Generated")

        summary = gstr9.generate(COMPANY_GSTIN, YEAR, ITC_CLAIM_PERIOD)
        self.assertEqual(summary["filter_by"], ITC_CLAIM_PERIOD)
        self.assertTrue(summary["creation"])
        self.assertEqual(self.get_taxable_value(summary, "4A"), 100)
        self.assertEqual(len(summary["books"]["4A"]), 1)

        # a total row opens the documents of the rows it adds up, with their signs: 5N takes 4G off again
        self.assertEqual(
            sum(sign * (self.get_taxable_value(summary, part) or 0) for part, sign in summary["parts"]["5N"]),
            self.get_taxable_value(summary, "5N"),
        )
        self.assertIn(("4G", -1), summary["parts"]["5N"])

        # a saved year opens as saved; Regenerate reads the books again
        self.make_sales_invoice()
        self.assertEqual(
            self.get_taxable_value(gstr9.generate(COMPANY_GSTIN, YEAR, ITC_CLAIM_PERIOD), "4A"), 100
        )

        gstr9.generate(COMPANY_GSTIN, YEAR, ITC_CLAIM_PERIOD, regenerate=True)
        self.assertEqual(
            self.get_taxable_value(gstr9.generate(COMPANY_GSTIN, YEAR, ITC_CLAIM_PERIOD), "4A"), 200
        )

        # a saved summary whose books file is gone, as after a restore without files, runs the year again
        os.remove(get_file_doc("GST Return Log", LOG_NAME, "books").get_full_path())
        self.assertEqual(gstr9.generate(COMPANY_GSTIN, YEAR, ITC_CLAIM_PERIOD), IN_PROGRESS)
        self.assertEqual(len(gstr9.generate(COMPANY_GSTIN, YEAR, ITC_CLAIM_PERIOD)["books"]["4A"]), 2)

        # another Filter By needs Regenerate: the saved year says which one it holds
        self.assertEqual(
            gstr9.generate(COMPANY_GSTIN, YEAR, POSTING_DATE), {"saved_filter_by": ITC_CLAIM_PERIOD}
        )
        gstr9.generate(COMPANY_GSTIN, YEAR, POSTING_DATE, regenerate=True)
        self.assertEqual(gstr9.generate(COMPANY_GSTIN, YEAR, POSTING_DATE)["filter_by"], POSTING_DATE)

        # a run whose worker was killed has no job left, so generate starts it again instead of waiting forever
        frappe.get_doc("GST Return Log", LOG_NAME).update_status("In Progress")
        self.assertEqual(
            gstr9.generate(COMPANY_GSTIN, YEAR, POSTING_DATE),
            {"in_progress": True, "filter_by": POSTING_DATE},
        )
        self.assertEqual(frappe.db.get_value("GST Return Log", LOG_NAME, "generation_status"), "Generated")

        # a run still going by the other Filter By is named, as the page ignores that run's messages; jobs run
        # inline in tests, so the queue's job stands in for a live one
        frappe.get_doc("GST Return Log", LOG_NAME).update_status("In Progress")
        job = SimpleNamespace(kwargs={"kwargs": {"filter_by": POSTING_DATE}})
        with (
            patch(f"{MODULE}.is_job_enqueued", return_value=True),
            patch(f"{MODULE}.get_job", return_value=job),
        ):
            self.assertEqual(
                gstr9.generate(COMPANY_GSTIN, YEAR, ITC_CLAIM_PERIOD),
                {"in_progress": True, "filter_by": POSTING_DATE},
            )

        # a GSTIN of another company is refused, and so is an unknown Filter By
        with self.assertRaises(frappe.ValidationError):
            gstr9.generate("24AAAAA0000A1ZZ", YEAR, ITC_CLAIM_PERIOD)

        with self.assertRaises(frappe.ValidationError):
            gstr9.generate(COMPANY_GSTIN, YEAR, "Bill Date")

        # a year must be one financial year
        for year in ("2024-26", "abcd"):
            with self.assertRaises(frappe.ValidationError):
                get_log_name(COMPANY_GSTIN, year)

    def make_sales_invoice(self):
        create_sales_invoice(
            customer="_Test Unregistered Customer",
            is_in_state=1,
            posting_date="2024-06-12",
            set_posting_time=1,
        )

    def get_taxable_value(self, summary, key):
        return next(row for row in summary["rows"] if row["key"] == key)[ItemField.TAXABLE_VALUE]


def remove_log_files():
    # the log's files are written to disk and outlive the test's rollback
    for path in glob.glob(frappe.get_site_path("private", "files", f"{frappe.scrub(LOG_NAME)}_*")):
        os.remove(path)
