from unittest.mock import patch

import frappe
from erpnext.accounts.doctype.payment_reconciliation.test_payment_reconciliation import (
    create_fiscal_year,
)
from erpnext.accounts.utils import get_fiscal_year
<<<<<<< HEAD
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt, getdate
=======
from frappe.tests import IntegrationTestCase
from frappe.utils import flt, getdate, today
>>>>>>> 6823cba (fix: use the selected company and supplier in access checks)

from india_compliance.gst_india.doctype.gst_return_log.gst_return_log import get_gst_return_log
from india_compliance.gst_india.doctype.gstin.gstin import get_gstr_1_filed_upto
from india_compliance.gst_india.doctype.gstr_1_beta.gstr_1_beta import mark_as_unfiled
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
from india_compliance.gst_india.utils.tests import create_journal_entry, create_sales_invoice
from india_compliance.patches.post_install.update_company_gstin import toggle_allow_on_submit

PURCHASE_RECO = "india_compliance.gst_india.doctype.purchase_reconciliation_tool.purchase_reconciliation_tool"
OWN_GSTIN = "24AAQCA8719H1ZC"  # _Test Indian Registered Company (user is permitted)
OTHER_GSTIN = "29AAQCA8719H1Z1"  # another company (user is not permitted)
SECOND_OWN_GSTIN = "24AAQCA8719H3ZA"
TEST_USER = "gstin-perm-test@example.com"
AUDITOR_USER = "gstin-perm-auditor@example.com"  # reads GL Entry of every company, no GST Settings


class TestGstinPermission(FrappeTestCase):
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

        if not frappe.db.exists("User", TEST_USER):
            frappe.get_doc(
                {
                    "doctype": "User",
                    "email": TEST_USER,
                    "first_name": "Perm",
                    "roles": [{"role": "Accounts Manager"}, {"role": "Accounts User"}],
                }
            ).insert(ignore_permissions=True)

        if not frappe.db.exists("User", AUDITOR_USER):
            frappe.get_doc(
                {
                    "doctype": "User",
                    "email": AUDITOR_USER,
                    "first_name": "Auditor",
                    "roles": [{"role": "Auditor"}],
                }
            ).insert(ignore_permissions=True)

    def tearDown(self):
        frappe.db.delete("User Permission", {"user": TEST_USER})
        frappe.clear_cache(user=TEST_USER)

    def restrict_user_to_own_company(self, applicable_for=None):
        permission = {
            "doctype": "User Permission",
            "user": TEST_USER,
            "allow": "Company",
            "for_value": "_Test Indian Registered Company",
        }
        if applicable_for:
            permission["applicable_for"] = applicable_for
        frappe.get_doc(permission).insert(ignore_permissions=True)
        frappe.clear_cache(user=TEST_USER)

    def test_restricted_user_scoped_to_own_company(self):
        self.restrict_user_to_own_company()
        with self.set_user(TEST_USER):
            validate_company_gstin_access(OWN_GSTIN)
            with self.assertRaises(frappe.PermissionError):
                validate_company_gstin_access(OTHER_GSTIN)

    def test_applicable_for_scopes_check_to_its_doctype(self):
        self.restrict_user_to_own_company(applicable_for="GST Inward Supply")
        with self.set_user(TEST_USER):
            with self.assertRaises(frappe.PermissionError):
                validate_company_gstin_access(OTHER_GSTIN, "GST Inward Supply")
            validate_company_gstin_access(OTHER_GSTIN, "GST Return Log")

    def test_decorator_gates_the_method(self):
        @validate_gstin_permission
        def action(company_gstin):
            return "ran"

        self.restrict_user_to_own_company()
        with self.set_user(TEST_USER):
            self.assertEqual(action(company_gstin=OWN_GSTIN), "ran")
            with self.assertRaises(frappe.PermissionError):
                action(company_gstin=OTHER_GSTIN)

    def test_decorator_honours_doctype_override(self):
        # Restriction scoped to GST Inward Supply must not gate a GST Return Log check.
        @validate_gstin_permission(doctype="GST Return Log")
        def action(company_gstin):
            return "ran"

        self.restrict_user_to_own_company(applicable_for="GST Inward Supply")
        with self.set_user(TEST_USER):
            self.assertEqual(action(company_gstin=OTHER_GSTIN), "ran")

    def test_all_sentinel_validates_company_argument(self):
        @validate_gstin_permission
        def action(company_gstin, company):
            return "ran"

        self.restrict_user_to_own_company()
        with self.set_user(TEST_USER):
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
        with self.set_user(TEST_USER):
            self.assertEqual(Tool("_Test Indian Registered Company").action(company_gstin="All"), "ran")
            with self.assertRaises(frappe.PermissionError):
                Tool(self.other_company).action(company_gstin="All")

    def test_all_sentinel_fails_closed_without_company(self):
        @validate_gstin_permission
        def action(company_gstin):
            return "ran"

        self.restrict_user_to_own_company()
        with self.set_user(TEST_USER):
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
            with self.set_user(TEST_USER):
                request_otp(company_gstin=OWN_GSTIN)
                authenticate_otp(company_gstin=OWN_GSTIN, otp="123456")

                with self.assertRaises(frappe.PermissionError):
                    request_otp(company_gstin=OTHER_GSTIN)
                with self.assertRaises(frappe.PermissionError):
                    authenticate_otp(company_gstin=OTHER_GSTIN, otp="123456")

        api.return_value.request_otp.assert_called_once()
        api.return_value.autheticate_with_otp.assert_called_once_with("123456")

    @patch(
        "india_compliance.gst_india.doctype.gstr_1_beta.gstr_1_beta.get_gstr_1_return_status",
        return_value="Filed",
    )
    def test_gstr_1_filing_marks_check_the_gstin_company(self, _):
        gstr1 = frappe.get_doc("GSTR-1 Beta")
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

        with self.set_user(TEST_USER):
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

        with patch(f"{PURCHASE_RECO}.save_gstr_2b") as save_gstr_2b, self.set_user(TEST_USER):
            for company_gstin in ("All", "", OTHER_GSTIN):
                with self.assertRaises(frappe.PermissionError):
                    upload(self.other_company, OTHER_GSTIN, company_gstin)
            save_gstr_2b.assert_not_called()

            upload("_Test Indian Registered Company", OWN_GSTIN, "All")
            save_gstr_2b.assert_called_once()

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

        with self.set_user(TEST_USER):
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
        with self.set_user(AUDITOR_USER):
            self.assertEqual(get_pending_voucher_types(own_company)[0], ["Sales Invoice"])
            with self.assertRaises(frappe.PermissionError):
                update_company_gstin(own_company)
            with self.assertRaises(frappe.PermissionError):
                update_company_gstin()

        # update gstin
        with self.set_user(TEST_USER), patch("frappe.db.commit"):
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
                "user": TEST_USER,
                "allow": "Cost Center",
                "for_value": "Main - _TIRC",
            }
        ).insert(ignore_permissions=True)
        frappe.clear_cache(user=TEST_USER)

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
        with self.set_user(TEST_USER):
            permitted_before = cgst_balances()

        invoice = create_sales_invoice(is_in_state=1, qty=1, rate=1000, do_not_submit=True)
        for tax in invoice.taxes:
            tax.cost_center = "_Test GST Balance Branch - _TIRC"
        invoice.submit()

        trial_balance, summary = cgst_balances()
        self.assertEqual(trial_balance - all_before[0], 90)
        self.assertEqual(summary - all_before[1], 90)
        with self.set_user(TEST_USER):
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
