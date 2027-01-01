from unittest.mock import patch

import frappe
from erpnext.accounts.utils import get_fiscal_year
from frappe.tests import IntegrationTestCase, change_settings
from frappe.utils import flt, getdate, today

from india_compliance.gst_india.doctype.gst_return_log.gst_return_log import get_gst_return_log
from india_compliance.gst_india.doctype.gstin.gstin import get_gstr_1_filed_upto
from india_compliance.gst_india.doctype.gstr_1.gstr_1 import (
    get_gst_and_round_off_accounts,
    get_journal_entries,
    mark_as_unfiled,
)
from india_compliance.gst_india.doctype.purchase_reconciliation_tool.purchase_reconciliation_tool import (
    download_excel_report,
    generate_excel_attachment,
)
from india_compliance.gst_india.doctype.purchase_reconciliation_tool.test_purchase_reconciliation_tool import (
    create_gst_inward_supply,
)
from india_compliance.gst_india.report.gst_balance.gst_balance import (
    execute,
    get_pending_voucher_types,
    update_company_gstin,
)
from india_compliance.gst_india.utils import (
    get_all_gst_accounts,
    get_gst_accounts_by_type,
    get_party_contact_details,
    validate_company_gstin_access,
    validate_gstin_permission,
)
from india_compliance.gst_india.utils.gstr_utils import authenticate_otp, request_otp
from india_compliance.gst_india.utils.isd import get_distribution_addresses
from india_compliance.gst_india.utils.tests import (
    create_journal_entry,
    create_purchase_invoice,
    create_sales_invoice,
)
from india_compliance.patches.post_install.update_company_gstin import toggle_allow_on_submit
from india_compliance.tests.erpnext_test_utils import create_fiscal_year

PURCHASE_RECO = "india_compliance.gst_india.doctype.purchase_reconciliation_tool.purchase_reconciliation_tool"
OWN_COMPANY = "_Test Indian Registered Company"
OWN_GSTIN = "24AAQCA8719H1ZC"  # _Test Indian Registered Company (user is permitted)
OTHER_GSTIN = "29AAQCA8719H1Z1"  # another company (user is not permitted)
SECOND_OWN_GSTIN = "24AAQCA8719H3ZA"
TEST_USER_EMAIL = "gstin-perm-test@example.com"
AUDITOR_EMAIL = "gstin-perm-auditor@example.com"  # reads GL Entry of every company, no GST Settings


class TestGstinPermission(IntegrationTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        cls.other_company = "_Test IC Perm Company B"
        if not frappe.db.exists("Company", cls.other_company):
            frappe.get_doc(
                {
                    "doctype": "Company",
                    "company_name": cls.other_company,
                    "abbr": "TICPCB",
                    "default_currency": "INR",
                    "country": "India",
                }
            ).insert(ignore_permissions=True, ignore_if_duplicate=True)

        frappe.db.set_value("Company", "_Test Indian Registered Company", "gstin", OWN_GSTIN)
        frappe.db.set_value("Company", cls.other_company, "gstin", OTHER_GSTIN)

        cls.user = (
            frappe.db.get_value("User", {"email": TEST_USER_EMAIL})
            or frappe.get_doc(
                {
                    "doctype": "User",
                    "email": TEST_USER_EMAIL,
                    "first_name": "Perm",
                    "roles": [{"role": "Accounts Manager"}, {"role": "Accounts User"}],
                }
            )
            .insert(ignore_permissions=True)
            .name
        )

        cls.auditor = (
            frappe.db.get_value("User", {"email": AUDITOR_EMAIL})
            or frappe.get_doc(
                {
                    "doctype": "User",
                    "email": AUDITOR_EMAIL,
                    "first_name": "Auditor",
                    "roles": [{"role": "Auditor"}],
                }
            )
            .insert(ignore_permissions=True)
            .name
        )

    def tearDown(self):
        frappe.db.delete("User Permission", {"user": self.user})
        frappe.clear_cache(user=self.user)

    def restrict_user_to_own_company(self, applicable_for=None, company=OWN_COMPANY):
        permission = {
            "doctype": "User Permission",
            "user": self.user,
            "allow": "Company",
            "for_value": company,
        }
        if applicable_for:
            permission["applicable_for"] = applicable_for
        frappe.get_doc(permission).insert(ignore_permissions=True)
        frappe.clear_cache(user=self.user)

    def test_restricted_user_scoped_to_own_company(self):
        self.restrict_user_to_own_company()
        with self.set_user(self.user):
            validate_company_gstin_access(OWN_GSTIN)
            with self.assertRaises(frappe.PermissionError):
                validate_company_gstin_access(OTHER_GSTIN)

    def test_applicable_for_scopes_check_to_its_doctype(self):
        self.restrict_user_to_own_company(applicable_for="GST Inward Supply")
        with self.set_user(self.user):
            with self.assertRaises(frappe.PermissionError):
                validate_company_gstin_access(OTHER_GSTIN, "GST Inward Supply")
            validate_company_gstin_access(OTHER_GSTIN, "GST Return Log")

    def test_decorator_gates_the_method(self):
        @validate_gstin_permission
        def action(company_gstin):
            return "ran"

        self.restrict_user_to_own_company()
        with self.set_user(self.user):
            self.assertEqual(action(company_gstin=OWN_GSTIN), "ran")
            with self.assertRaises(frappe.PermissionError):
                action(company_gstin=OTHER_GSTIN)

    def test_decorator_honours_doctype_override(self):
        # Restriction scoped to GST Inward Supply must not gate a GST Return Log check.
        @validate_gstin_permission(doctype="GST Return Log")
        def action(company_gstin):
            return "ran"

        self.restrict_user_to_own_company(applicable_for="GST Inward Supply")
        with self.set_user(self.user):
            self.assertEqual(action(company_gstin=OTHER_GSTIN), "ran")

    def test_all_sentinel_validates_company_argument(self):
        @validate_gstin_permission
        def action(company_gstin, company):
            return "ran"

        self.restrict_user_to_own_company()
        with self.set_user(self.user):
            self.assertEqual(action(company_gstin="All", company="_Test Indian Registered Company"), "ran")
            with self.assertRaises(frappe.PermissionError):
                action(company_gstin="All", company=self.other_company)

    def test_all_sentinel_resolves_company_from_bound_method(self):
        class Tool:
            def __init__(self, company):
                self.company = company

            @validate_gstin_permission
            def action(self, company_gstin):
                return "ran"

        self.restrict_user_to_own_company()
        with self.set_user(self.user):
            self.assertEqual(Tool("_Test Indian Registered Company").action(company_gstin="All"), "ran")
            with self.assertRaises(frappe.PermissionError):
                Tool(self.other_company).action(company_gstin="All")

    def test_all_sentinel_fails_closed_without_company(self):
        @validate_gstin_permission
        def action(company_gstin):
            return "ran"

        self.restrict_user_to_own_company()
        with self.set_user(self.user):
            with self.assertRaises(frappe.PermissionError):
                action(company_gstin="All")

    def test_decorator_requires_gstin_parameter(self):
        with self.assertRaises(ValueError):

            @validate_gstin_permission
            def action(period):
                return "ran"

    def test_otp_endpoints_check_only_the_gstin_company(self):
        self.assertTrue(
            frappe.db.exists("GST Account", {"parent": "GST Settings", "company": self.other_company})
        )
        self.restrict_user_to_own_company()

        with patch("india_compliance.gst_india.utils.gstr_utils.TaxpayerBaseAPI") as api:
            with self.set_user(self.user):
                request_otp(company_gstin=OWN_GSTIN)
                authenticate_otp(company_gstin=OWN_GSTIN, otp="123456")

                with self.assertRaises(frappe.PermissionError):
                    request_otp(company_gstin=OTHER_GSTIN)
                with self.assertRaises(frappe.PermissionError):
                    authenticate_otp(company_gstin=OTHER_GSTIN, otp="123456")

        api.return_value.request_otp.assert_called_once()
        api.return_value.autheticate_with_otp.assert_called_once_with("123456")

    @patch(
        "india_compliance.gst_india.doctype.gstr_1.gstr_1.get_gstr_1_return_status",
        return_value="Filed",
    )
    def test_gstr_1_filing_marks_check_the_gstin_company(self, _):
        gstr1 = frappe.get_doc("GSTR-1")
        gstr1.update(
            {
                "company": self.other_company,
                "company_gstin": OTHER_GSTIN,
                "month_or_quarter": "January",
                "year": "2098",
            }
        )
        filters = {"company_gstin": OTHER_GSTIN, "month_or_quarter": "January", "year": "2098"}
        log = get_gst_return_log(f"GSTR1-012098-{OTHER_GSTIN}", filing_status="Not Filed")
        self.restrict_user_to_own_company()

        with self.set_user(self.user):
            self.assertRaises(frappe.PermissionError, gstr1.mark_as_filed, force=True)
            self.assertEqual(log.reload().filing_status, "Not Filed")
            log.db_set("filing_status", "Filed")
            self.assertRaises(frappe.PermissionError, mark_as_unfiled, filters, force=False)

        self.assertEqual(log.reload().filing_status, "Filed")
        self.assertIsNone(get_gstr_1_filed_upto(OTHER_GSTIN))

    def test_2b_upload_checks_the_gstin_in_the_file(self):
        tool = frappe.get_doc("Purchase Reconciliation Tool")
        self.restrict_user_to_own_company(applicable_for="GST Inward Supply")

        def upload(company, gstin, company_gstin):
            tool.company = company
            file = frappe._dict(data={"gstin": gstin, "rtnprd": "112031"})
            with patch(f"{PURCHASE_RECO}.get_json_from_file", return_value=file):
                tool.upload_gstr("GSTR2b", "112031", "file.json", company_gstin)

        with patch(f"{PURCHASE_RECO}.save_gstr_2b") as save_gstr_2b, self.set_user(self.user):
            for company_gstin in ("All", "", OTHER_GSTIN):
                with self.assertRaises(frappe.PermissionError):
                    upload(self.other_company, OTHER_GSTIN, company_gstin)
            save_gstr_2b.assert_not_called()

            upload("_Test Indian Registered Company", OWN_GSTIN, "All")
            save_gstr_2b.assert_called_once()

    def create_reconciliation_documents(self):
        bill = {"bill_no": "COMPANY-ACCESS-1", "bill_date": "2031-11-10"}
        purchase = create_purchase_invoice(**bill, is_in_state=1)
        inward_supply = create_gst_inward_supply(
            **bill, return_period_2b="112031", previous_ims_action="No Action", action="No Action"
        )
        return purchase.name, inward_supply.name

    def get_reconciliation_tools(self, company, company_gstin):
        selected = {"company": company, "company_gstin": company_gstin}
        prt = {"gst_return": "GSTR 2B", "from_date": "2031-11-01", "to_date": "2031-11-30"}
        return (
            frappe.get_doc({"doctype": "Purchase Reconciliation Tool", **selected, **prt}),
            frappe.get_doc({"doctype": "GST Invoice Management System", "period": "112031", **selected}),
        )

    def get_reconciliation_actions(self, prt, ims, purchase, inward_supply):
        """Actions that change the documents named in the call"""
        link = (purchase, inward_supply, "Purchase Invoice")
        row = {
            "purchase_invoice_name": purchase,
            "inward_supply_name": inward_supply,
            "purchase_doctype": "Purchase Invoice",
        }
        return (
            (prt.link_documents, link),
            (prt.apply_action, ([row], "Accept")),
            (prt.unlink_documents, ([row],)),
            (ims.link_documents, link),
            (ims.unlink_documents, ([row],)),
            (ims.update_action, ([inward_supply], "Rejected")),
        )

    def test_reconciliation_tools_check_the_selected_company(self):
        documents = self.create_reconciliation_documents()
        purchase, inward_supply = documents
        link_options = ("Purchase Invoice", {"supplier_gstin": "", "show_matched": 1})
        excel_data = frappe.as_json({"purchases": [purchase], "inward_supplies": [inward_supply]})
        self.restrict_user_to_own_company(company=self.other_company)

        for company, company_gstin in (
            (OWN_COMPANY, OWN_GSTIN),
            (OWN_COMPANY, "All"),
            (self.other_company, OWN_GSTIN),
            (None, OWN_GSTIN),
        ):
            prt, ims = self.get_reconciliation_tools(company, company_gstin)

            for method, args in (
                (prt.reconcile_and_generate_data, ()),
                (prt.get_invoice_details, documents),
                (prt.get_link_options, link_options),
                (ims.autoreconcile_and_get_data, ()),
                (ims.get_invoice_details, documents),
                (ims.get_link_options, link_options),
                (generate_excel_attachment, (excel_data, prt.as_json())),
                (download_excel_report, (excel_data, prt.as_json())),
                *self.get_reconciliation_actions(prt, ims, *documents),
            ):
                with (
                    self.subTest(company=company, gstin=company_gstin, method=method.__qualname__),
                    self.set_user(self.user),
                ):
                    self.assertRaises(frappe.PermissionError, method, *args)

    def test_reconciliation_tools_need_a_company_or_gstin(self):
        documents = self.create_reconciliation_documents()
        self.restrict_user_to_own_company(company=self.other_company)

        for company_gstin in (None, "All"):
            for tool in self.get_reconciliation_tools(None, company_gstin):
                with self.subTest(tool=tool.doctype, gstin=company_gstin), self.set_user(self.user):
                    self.assertRaisesRegex(
                        frappe.ValidationError, "select a Company", tool.get_invoice_details, *documents
                    )

    def test_reconciliation_tools_check_the_company_of_each_document(self):
        purchase, inward_supply = self.create_reconciliation_documents()
        before = frappe.get_doc("GST Inward Supply", inward_supply).as_dict()

        # permitted company selected, documents of another company named
        self.restrict_user_to_own_company(company=self.other_company)
        prt, ims = self.get_reconciliation_tools(self.other_company, OTHER_GSTIN)
        for method, args in (
            *self.get_reconciliation_actions(prt, ims, purchase, inward_supply),
            (ims.update_action, ([], "Accepted", {inward_supply: {"igst": 1}})),
        ):
            with self.subTest(method=method.__qualname__), self.set_user(self.user):
                self.assertRaises(frappe.PermissionError, method, *args)

        self.assertEqual(frappe.get_doc("GST Inward Supply", inward_supply).as_dict(), before)

    def test_linking_checks_the_company_of_replaced_links(self):
        purchase, inward_supply = self.create_reconciliation_documents()
        bill = {"bill_no": "COMPANY-ACCESS-2", "bill_date": "2031-11-10", "company": self.other_company}
        other_purchase = create_purchase_invoice(**bill, do_not_submit=True).name
        other_inward_supply = create_gst_inward_supply(**bill, company_gstin=OTHER_GSTIN).name

        # linked across companies by a user with access to both
        prt, _ims = self.get_reconciliation_tools(OWN_COMPANY, OWN_GSTIN)
        prt.link_documents(purchase, other_inward_supply, "Purchase Invoice")

        for company, company_gstin, args in (
            (OWN_COMPANY, OWN_GSTIN, (purchase, inward_supply, "Purchase Invoice")),
            (self.other_company, OTHER_GSTIN, (other_purchase, other_inward_supply, "Purchase Invoice")),
            # the doctype comes from the request
            (OWN_COMPANY, OWN_GSTIN, (inward_supply, other_inward_supply, "GST Inward Supply")),
        ):
            frappe.db.delete("User Permission", {"user": self.user})
            self.restrict_user_to_own_company(company=company)
            for tool in self.get_reconciliation_tools(company, company_gstin):
                with self.subTest(tool=tool.doctype, args=args), self.set_user(self.user):
                    self.assertRaises(frappe.PermissionError, tool.link_documents, *args)

        self.assertEqual(frappe.db.get_value("GST Inward Supply", other_inward_supply, "link_name"), purchase)
        self.assertEqual(
            frappe.db.get_value("Purchase Invoice", purchase, "reconciliation_status"), "Match Found"
        )

    def test_reconciliation_tools_use_the_company_of_the_gstin(self):
        purchase, _inward_supply = self.create_reconciliation_documents()
        link_options = ("Purchase Invoice", {"supplier_gstin": "", "show_matched": 1})
        excel_data = {"purchases": [purchase], "inward_supplies": []}
        other_gstin = frappe.db.get_value(
            "Company", {"name": ["!=", OWN_COMPANY], "gstin": OTHER_GSTIN}, "gstin"
        )
        self.assertTrue(other_gstin)

        # Company left blank
        prt, ims = self.get_reconciliation_tools(None, other_gstin)
        self.assertNotIn(purchase, frappe.as_json(ims.get_link_options(*link_options)))
        for tool in (prt, ims):
            self.assertFalse(tool.get_invoice_details(purchase, None).purchase_invoice_name)

        with patch(f"{PURCHASE_RECO}.BuildExcel") as build_excel:
            download_excel_report(frappe.as_json(excel_data), frappe.as_json({"company_gstin": other_gstin}))
        self.assertNotIn(build_excel.call_args.args[0].company, (None, OWN_COMPANY))

        prt, ims = self.get_reconciliation_tools(None, OWN_GSTIN)
        self.assertIn(purchase, frappe.as_json(ims.get_link_options(*link_options)))
        for tool in (prt, ims):
            self.assertEqual(tool.get_invoice_details(purchase, None).purchase_invoice_name, purchase)

    def test_reconciliation_tools_open_for_the_permitted_company(self):
        documents = self.create_reconciliation_documents()
        self.restrict_user_to_own_company()

        prt, ims = self.get_reconciliation_tools(OWN_COMPANY, OWN_GSTIN)
        with self.set_user(self.user):
            self.assertTrue(prt.get_invoice_details(*documents))
            self.assertTrue(ims.get_invoice_details(*documents))
            options = ims.get_link_options("Purchase Invoice", {"supplier_gstin": "", "show_matched": 1})

            for method, args in self.get_reconciliation_actions(prt, ims, *documents):
                method(*args)

        self.assertIn(documents[0], frappe.as_json(options))
        self.assertEqual(frappe.db.get_value("GST Inward Supply", documents[1], "ims_action"), "Rejected")

    @change_settings("GST Settings", {"enable_reverse_charge_in_sales": 1})
    def test_gstr_1_page_checks_the_company(self):
        create_sales_invoice(is_reverse_charge=1, is_in_state_rcm=1)
        period = (getdate().strftime("%B"), str(getdate().year))
        gstr1 = frappe.get_doc(
            {
                "doctype": "GSTR-1",
                "company": OWN_COMPANY,
                "company_gstin": OWN_GSTIN,
                "month_or_quarter": period[0],
                "year": period[1],
            }
        )

        # only the selected company's invoices are counted
        with patch(
            "india_compliance.gst_india.doctype.gstr_1.gstr_1.get_gst_accounts_by_type",
            return_value={"cgst_account": "any"},
        ):
            self.assertTrue(get_journal_entries(*period, OWN_COMPANY, "Monthly"))
            self.assertIsNone(get_journal_entries(*period, self.other_company, "Monthly"))

        self.restrict_user_to_own_company(company=self.other_company)
        for method, args in (
            (gstr1.generate_gstr1, ()),
            (gstr1.recompute_books, ()),
            (gstr1.sync_with_gstn, ("filed",)),
            (get_journal_entries, (*period, OWN_COMPANY, "Monthly")),
            (get_gst_and_round_off_accounts, (*period, OWN_COMPANY, "Monthly")),
        ):
            with self.subTest(method=method.__name__), self.set_user(self.user):
                self.assertRaises(frappe.PermissionError, method, *args)

    def test_gstr_1_page_opens_for_an_auditor(self):
        # reads GST Return Log, but not GST Inward Supply
        auditor = frappe.get_doc(
            {
                "doctype": "User",
                "email": "gstr-1-auditor@example.com",
                "first_name": "Auditor",
                "send_welcome_email": 0,
                "roles": [{"role": "Auditor"}],
            }
        ).insert(ignore_permissions=True)
        gstr1 = frappe.get_doc({"doctype": "GSTR-1", "company": OWN_COMPANY, "company_gstin": OWN_GSTIN})
        gstr1.update({"month_or_quarter": getdate().strftime("%B"), "year": str(getdate().year)})

        with (
            patch("india_compliance.gst_india.doctype.gstr_1.gstr_1.get_gst_return_log") as get_log,
            self.set_user(auditor.name),
        ):
            get_log.return_value.status = "In Progress"
            gstr1.generate_gstr1()

        get_log.assert_called_once()

    def test_distribution_addresses_follow_company_access(self):
        own_company = "_Test Indian Registered Company"
        self.restrict_user_to_own_company()

        with self.set_user(self.user):
            result = get_distribution_addresses("Company", own_company, own_company, today())
            self.assertTrue(result["addresses"])

            # permitted party, but turnover of another company
            with self.assertRaises(frappe.PermissionError):
                get_distribution_addresses("Company", own_company, self.other_company, today())

    def test_contact_details_follow_supplier_access(self):
        own_supplier, other_supplier = "_Test Registered Supplier", "_Test Unregistered Supplier"
        contacts = {}
        for supplier in (own_supplier, other_supplier):
            contact = frappe.get_doc(
                {
                    "doctype": "Contact",
                    "first_name": supplier,
                    "is_primary_contact": 1,
                    "email_ids": [{"email_id": f"{frappe.scrub(supplier)}@example.com", "is_primary": 1}],
                    "links": [{"link_doctype": "Supplier", "link_name": supplier}],
                }
            ).insert()
            contacts[supplier] = contact.email_id

        frappe.get_doc(
            {
                "doctype": "User Permission",
                "user": self.user,
                "allow": "Supplier",
                "for_value": own_supplier,
            }
        ).insert(ignore_permissions=True)
        frappe.clear_cache(user=self.user)

        with self.set_user(self.user):
            self.assertEqual(get_party_contact_details(own_supplier)["contact_email"], contacts[own_supplier])
            with self.assertRaises(frappe.PermissionError):
                get_party_contact_details(other_supplier)

    def test_gst_balance_follows_company_access(self):
        own_company = "_Test Indian Registered Company"

        # missing gstin
        invoice = create_sales_invoice(is_in_state=1, qty=1, rate=1000)
        frappe.db.set_value(
            "GL Entry",
            {"voucher_no": invoice.name, "account": ("in", get_all_gst_accounts(own_company))},
            "company_gstin",
            None,
        )
        self.addCleanup(toggle_allow_on_submit, False)

        invoice.company_gstin = SECOND_OWN_GSTIN
        self.assertRaises(frappe.UpdateAfterSubmitError, invoice.save)

        # restricted user
        self.restrict_user_to_own_company()
        filters = frappe._dict(company=own_company, from_date=getdate(), to_date=getdate())

        with self.set_user(self.user):
            _columns, data, message = execute(filters)
            self.assertTrue(data)
            self.assertIn("no Company GSTIN", message)

            self.assertEqual(get_pending_voucher_types(own_company)[0], ["Sales Invoice"])

            with self.assertRaises(frappe.PermissionError):
                execute(frappe._dict(filters, company=self.other_company))
            with self.assertRaises(frappe.PermissionError):
                get_pending_voucher_types(self.other_company)
            with self.assertRaises(frappe.PermissionError):
                update_company_gstin(self.other_company)

        invoice = frappe.get_doc("Sales Invoice", invoice.name)
        invoice.company_gstin = SECOND_OWN_GSTIN
        invoice.save()

        # auditor
        with self.set_user(self.auditor):
            self.assertEqual(get_pending_voucher_types(own_company)[0], ["Sales Invoice"])
            with self.assertRaises(frappe.PermissionError):
                update_company_gstin(own_company)
            with self.assertRaises(frappe.PermissionError):
                update_company_gstin()

        # update gstin
        with self.set_user(self.user), patch("frappe.db.commit"):
            skipped = update_company_gstin()

        self.assertNotIn(self.other_company, skipped)
        self.assertNotIn(own_company, skipped)
        self.assertFalse(
            frappe.db.exists("GL Entry", {"voucher_no": invoice.name, "company_gstin": ("is", "not set")})
        )

        invoice = frappe.get_doc("Sales Invoice", invoice.name)
        invoice.company_gstin = SECOND_OWN_GSTIN
        self.assertRaises(frappe.UpdateAfterSubmitError, invoice.save)

        # cost center
        if not frappe.db.exists("Cost Center", "_Test GST Balance Branch - _TIRC"):
            frappe.get_doc(
                {
                    "doctype": "Cost Center",
                    "cost_center_name": "_Test GST Balance Branch",
                    "company": own_company,
                    "parent_cost_center": "_Test Indian Registered Company - _TIRC",
                }
            ).insert()
        frappe.get_doc(
            {
                "doctype": "User Permission",
                "user": self.user,
                "allow": "Cost Center",
                "for_value": "Main - _TIRC",
            }
        ).insert(ignore_permissions=True)
        frappe.clear_cache(user=self.user)

        cgst_account = get_gst_accounts_by_type(own_company, "Output").cgst_account

        def cgst_balances():
            trial_balance = next(row for row in execute(filters)[1] if row.account == cgst_account)
            summary = next(
                row
                for row in execute(frappe._dict(filters, show_summary=1))[1]
                if row.account == cgst_account
            )
            return (
                flt(trial_balance.closing_credit) - flt(trial_balance.closing_debit),
                -flt(summary[f"gstin_{OWN_GSTIN}"]),
            )

        all_before = cgst_balances()
        with self.set_user(self.user):
            permitted_before = cgst_balances()

        invoice = create_sales_invoice(is_in_state=1, qty=1, rate=1000, do_not_submit=True)
        for tax in invoice.taxes:
            tax.cost_center = "_Test GST Balance Branch - _TIRC"
        invoice.submit()

        trial_balance, summary = cgst_balances()
        self.assertEqual(trial_balance - all_before[0], 90)
        self.assertEqual(summary - all_before[1], 90)
        with self.set_user(self.user):
            self.assertEqual(cgst_balances(), permitted_before)

    def test_gst_edit_switch_stays_open_while_another_company_is_pending(self):
        own_company = "_Test Indian Registered Company"
        _fiscal_year, year_start, year_end = get_fiscal_year(getdate(), company=own_company)
        create_fiscal_year(self.other_company, year_start, year_end)

        other_gst_account = get_all_gst_accounts(self.other_company)[0]
        journal_entry = create_journal_entry(
            company=self.other_company,
            accounts=[
                {
                    "account": frappe.db.get_value(
                        "Account", {"company": self.other_company, "account_type": "Cash", "is_group": 0}
                    ),
                    "debit_in_account_currency": 100,
                },
                {"account": other_gst_account, "credit_in_account_currency": 100},
            ],
        )
        frappe.db.set_value(
            "GL Entry",
            {"voucher_no": journal_entry.name, "account": other_gst_account},
            "company_gstin",
            None,
        )

        invoice = create_sales_invoice(is_in_state=1, qty=1, rate=1000)
        frappe.db.set_value("GL Entry", {"voucher_no": invoice.name}, "company_gstin", None)
        self.addCleanup(toggle_allow_on_submit, False)

        self.assertEqual(get_pending_voucher_types(own_company)[0], ["Sales Invoice"])
        invoice = frappe.get_doc("Sales Invoice", invoice.name)
        invoice.company_gstin = SECOND_OWN_GSTIN
        invoice.save()

        with patch("frappe.db.commit"):
            update_company_gstin(own_company)

        self.assertEqual(get_pending_voucher_types(self.other_company)[0], ["Journal Entry"])
        invoice = frappe.get_doc("Sales Invoice", invoice.name)
        invoice.company_gstin = SECOND_OWN_GSTIN
        invoice.save()
