import datetime
import json
from urllib.parse import parse_qs, urlparse

import frappe
import responses
import time_machine
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, get_datetime, now_datetime

from india_compliance.exceptions import OTPRequestedError
from india_compliance.gst_india.api_classes.base import BASE_URL
from india_compliance.gst_india.api_classes.taxpayer_base import TaxpayerBaseAPI
from india_compliance.gst_india.doctype.purchase_reconciliation_tool.purchase_reconciliation_tool import (
    auto_refresh_authtoken,
)
from india_compliance.gst_india.utils.cryptography import aes_encrypt_data
from india_compliance.gst_india.utils.gstr_utils import authenticate_otp

GSTIN = "24AAQCA8719H1ZC"
APP_KEY = "a" * 32
SESSION_KEY = "s" * 32
AUTHENTICATE_URL = f"{BASE_URL}/standard/gstn_/authenticate"
LOGIN_TIME = get_datetime("2026-12-10 10:00:00")

# portal's API access set to 30 days
API_ACCESS_MINUTES = 43200


class TestReturnsLogin(IntegrationTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        frappe.db.set_single_value(
            "GST Settings",
            {
                "enable_api": 1,
                "sandbox_mode": 0,
                "gstn_public_certificate": make_certificate(),
                "enable_auto_reconciliation": 0,
                "auto_renew_returns_login": 0,
            },
        )

        settings = frappe.get_single("GST Settings")
        settings.credentials = []
        settings.append(
            "credentials",
            {
                "company": "_Test Indian Registered Company",
                "gstin": GSTIN,
                "username": "test_user",
                "service": "Returns",
                "app_key": APP_KEY,
            },
        )
        settings.save()

    def setUp(self):
        self.mock = responses.RequestsMock(assert_all_requests_are_fired=False)
        self.mock.start()
        self.addCleanup(self.mock.stop)
        self.addCleanup(self.mock.reset)

        self.mock.get(f"{BASE_URL}/get-public-ip", json={"ip": "203.0.113.1"})
        self.mock.get(f"{BASE_URL}/standard/gstn_/returns", json={"status_cd": 1})
        self.mock.add_callback(responses.POST, AUTHENTICATE_URL, callback=self.reply_to_authenticate)
        self.replies = {"OTPREQUEST": {"status_cd": 1}}
        self.mock_token_reply("AUTHTOKEN", "token-1")

    def test_one_otp_lasts_the_api_access_period(self):
        # login: token ends in 6 hours, not at the end of API access
        login_time = self.travel(LOGIN_TIME)
        authenticate_otp(company_gstin=GSTIN, otp="123456")
        self.assertEqual(self.sent_actions(), ["AUTHTOKEN"])
        self.assertEqual(self.session_expiry(), add_to_date(login_time, hours=6))

        # in use, under 3 hours old: no renew
        self.travel(add_to_date(LOGIN_TIME, hours=2, minutes=59))
        self.fetch_filing_preference()
        self.assertEqual(self.sent_actions(), ["GETPREF"])

        # in use, over 3 hours old: renew first, call with the new token
        self.mock_token_reply("REFRESHTOKEN", "token-2")
        renewed_at = self.travel(add_to_date(LOGIN_TIME, hours=3, minutes=1))
        self.fetch_filing_preference()
        self.assertEqual(self.mock.calls[-1].request.headers["auth-token"], "token-2")
        self.assertEqual(self.sent_actions(), ["REFRESHTOKEN", "GETPREF"])
        self.assertEqual(self.session_expiry(), add_to_date(renewed_at, hours=6))

        # background job, token over 3 hours old: no renew, the timer renews for jobs
        self.travel(add_to_date(LOGIN_TIME, hours=7, minutes=30))
        frappe.local.job = frappe._dict(method="download_gstr")
        try:
            self.fetch_filing_preference()
        finally:
            frappe.local.job = None
        self.assertEqual(self.sent_actions(), ["GETPREF"])

        # timer: off by default, and on it waits for the token's last hour
        self.travel(add_to_date(LOGIN_TIME, hours=7, minutes=45))
        auto_refresh_authtoken()
        self.assertEqual(self.sent_actions(), [])

        frappe.db.set_single_value("GST Settings", "auto_renew_returns_login", 1)
        auto_refresh_authtoken()
        self.assertEqual(self.sent_actions(), [])

        # timer on: a call does not renew, the timer will
        self.fetch_filing_preference()
        self.assertEqual(self.sent_actions(), ["GETPREF"])

        self.mock_token_reply("REFRESHTOKEN", "token-3")
        timer_renewed_at = self.travel(add_to_date(LOGIN_TIME, hours=8, minutes=5))
        auto_refresh_authtoken()
        self.assertEqual(self.sent_actions(), ["REFRESHTOKEN"])
        self.assertEqual(self.session_expiry(), add_to_date(timer_renewed_at, hours=6))
        frappe.db.set_single_value("GST Settings", "auto_renew_returns_login", 0)

        # not used for 6 hours: ask for OTP
        self.travel(add_to_date(LOGIN_TIME, hours=16))
        self.assertRaises(OTPRequestedError, self.fetch_filing_preference)
        self.assertEqual(self.sent_actions(), ["OTPREQUEST"])

    def test_failed_renew_asks_for_otp(self):
        self.travel(LOGIN_TIME)
        authenticate_otp(company_gstin=GSTIN, otp="123456")
        self.sent_actions()

        # session ended early on the portal; GSTN answers a renew with TEC4002
        self.replies["REFRESHTOKEN"] = {
            "status_cd": 0,
            "error": {
                "error_cd": "TEC4002",
                "message": "Invalid Data Format. Please verify app key and ensure latest public key",
            },
        }
        self.mock.get(f"{BASE_URL}/static/gstn_public_certificate", json={"message": "new"})

        # in use: no certificate download, ask for OTP
        self.travel(add_to_date(LOGIN_TIME, hours=4))
        self.assertRaises(OTPRequestedError, self.fetch_filing_preference)
        self.assertNotIn("gstn_public_certificate", str([call.request.url for call in self.mock.calls]))
        self.assertEqual(self.sent_actions(), ["REFRESHTOKEN", "OTPREQUEST"])

        # timer: clears the dead token, so the next call asks for OTP without a renew
        authenticate_otp(company_gstin=GSTIN, otp="123456")
        self.sent_actions()
        frappe.db.set_single_value("GST Settings", "auto_renew_returns_login", 1)
        self.travel(add_to_date(LOGIN_TIME, hours=9, minutes=5))
        auto_refresh_authtoken()
        frappe.db.set_single_value("GST Settings", "auto_renew_returns_login", 0)
        self.assertEqual(self.sent_actions(), ["REFRESHTOKEN"])
        self.assertIsNone(frappe.db.get_value("GST Credential", {"gstin": GSTIN}, "auth_token"))

        self.assertRaises(OTPRequestedError, self.fetch_filing_preference)
        self.assertEqual(self.sent_actions(), ["OTPREQUEST"])

    def travel(self, to):
        traveller = time_machine.travel(to, tick=False)
        traveller.start()
        self.addCleanup(traveller.stop)
        return now_datetime()

    def reply_to_authenticate(self, request):
        return 200, {}, json.dumps(self.replies[json.loads(request.body)["action"]])

    def mock_token_reply(self, action, auth_token):
        self.replies[action] = {
            "status_cd": 1,
            "auth_token": auth_token,
            "sek": aes_encrypt_data(SESSION_KEY, APP_KEY),
            "expiry": API_ACCESS_MINUTES,
        }

    def fetch_filing_preference(self):
        api = TaxpayerBaseAPI(GSTIN)
        api.fetch_filing_preference(api.get_fy())

    def session_expiry(self):
        return frappe.db.get_value("GST Credential", {"gstin": GSTIN}, "session_expiry")

    def sent_actions(self):
        """GSTN actions sent since the last check, in order."""
        actions = []
        for call in self.mock.calls:
            if call.request.method == "POST":
                actions.append(json.loads(call.request.body)["action"])
            elif action := parse_qs(urlparse(call.request.url).query).get("action"):
                actions.extend(action)

        self.mock.calls.reset()
        return actions


def make_certificate():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "GSTN Test")])
    now = datetime.datetime.now(datetime.timezone.utc)

    return (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=365))
        .sign(key, hashes.SHA256())
        .public_bytes(serialization.Encoding.PEM)
        .decode()
    )
