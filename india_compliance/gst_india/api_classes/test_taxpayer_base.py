import datetime
import json
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import frappe
import responses
import time_machine
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
<<<<<<< HEAD
from frappe.tests.utils import FrappeTestCase
=======
from frappe.tests import IntegrationTestCase, change_settings
>>>>>>> 7cc6ae1 (fix(gst-returns): skip login renewal when the Returns API cannot run)
from frappe.utils import get_system_timezone

from india_compliance.exceptions import OTPRequestedError
from india_compliance.gst_india.api_classes.base import BASE_URL
from india_compliance.gst_india.api_classes.taxpayer_base import TaxpayerBaseAPI
from india_compliance.gst_india.utils.cryptography import aes_encrypt_data
from india_compliance.gst_india.utils.gstr_utils import authenticate_otp, auto_refresh_authtoken

GSTIN = "24AAQCA8719H1ZC"
APP_KEY = "a" * 32
SESSION_KEY = "s" * 32
AUTHENTICATE_URL = f"{BASE_URL}/standard/gstn_/authenticate"
LOGIN_TIME = datetime.datetime(2026, 12, 10, 10, 0)

# portal's API access set to 30 days
API_ACCESS_MINUTES = 43200


class TestReturnsLogin(FrappeTestCase):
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
                "keep_gst_login_till_api_access_ends": 0,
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

    def test_login_stays_active_through_the_day(self):
        # login: token ends in 6 hours, not at the end of API access
        self.travel()
        authenticate_otp(company_gstin=GSTIN, otp="123456")
        self.assertEqual(self.sent_actions(), ["AUTHTOKEN"])
        self.assertEqual(self.session_expiry(), self.at(hours=6))

        # timer waits for the token's last hour
        self.travel(hours=4, minutes=30)
        auto_refresh_authtoken()
        self.assertEqual(self.sent_actions(), [])

        self.mock_token_reply("REFRESHTOKEN", "token-2")
        self.travel(hours=5, minutes=5)
        auto_refresh_authtoken()
        self.assertEqual(self.sent_actions(), ["REFRESHTOKEN"])
        self.assertEqual(self.session_expiry(), self.at(hours=11, minutes=5))

        # a call uses the renewed token and never renews itself
        self.travel(hours=5, minutes=10)
        self.fetch_filing_preference()
        self.assertEqual(self.mock.calls[-1].request.headers["auth-token"], "token-2")
        self.assertEqual(self.sent_actions(), ["GETPREF"])

        # after 8 PM only the option renews
        self.travel(hours=10, minutes=10)
        auto_refresh_authtoken()
        self.assertEqual(self.sent_actions(), [])

        frappe.db.set_single_value("GST Settings", "keep_gst_login_till_api_access_ends", 1)
        auto_refresh_authtoken()
        frappe.db.set_single_value("GST Settings", "keep_gst_login_till_api_access_ends", 0)
        self.assertEqual(self.sent_actions(), ["REFRESHTOKEN"])
        self.assertEqual(self.session_expiry(), self.at(hours=16, minutes=10))

        # token ended at night: ask for OTP
        self.travel(hours=17)
        self.assertRaises(OTPRequestedError, self.fetch_filing_preference)
        self.assertEqual(self.sent_actions(), ["OTPREQUEST"])

    def test_failed_renew_asks_for_otp(self):
        self.travel()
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

        # timer: no certificate download, clears the dead token
        self.travel(hours=5, minutes=5)
        auto_refresh_authtoken()
        self.assertNotIn("gstn_public_certificate", str([call.request.url for call in self.mock.calls]))
        self.assertEqual(self.sent_actions(), ["REFRESHTOKEN"])
        self.assertIsNone(frappe.db.get_value("GST Credential", {"gstin": GSTIN}, "auth_token"))

        # next call asks for OTP without another renew
        self.assertRaises(OTPRequestedError, self.fetch_filing_preference)
        self.assertEqual(self.sent_actions(), ["OTPREQUEST"])

    def test_no_renew_when_returns_api_cannot_run(self):
        self.travel()
        authenticate_otp(company_gstin=GSTIN, otp="123456")
        self.sent_actions()

        self.travel(hours=5, minutes=5)
        with patch("frappe.log_error") as log_error:
            for settings in ({"sandbox_mode": 1}, {"enable_api": 0}):
                with change_settings("GST Settings", settings):
                    auto_refresh_authtoken()

        self.assertEqual(self.sent_actions(), [])
        log_error.assert_not_called()

    def test_failed_renew_keeps_a_new_login(self):
        self.travel()
        authenticate_otp(company_gstin=GSTIN, otp="123456")
        self.sent_actions()

        def otp_login_while_renewing():
            # the user enters a new OTP while GSTN answers the old renew
            frappe.db.set_value("GST Credential", {"gstin": GSTIN}, "auth_token", "token-new")
            return {"status_cd": 0, "error": {"error_cd": "AUTH4038", "message": "Session Expired"}}

        self.replies["REFRESHTOKEN"] = otp_login_while_renewing
        self.travel(hours=5, minutes=5)
        auto_refresh_authtoken()

        self.assertEqual(self.sent_actions(), ["REFRESHTOKEN"])
        self.assertEqual(frappe.db.get_value("GST Credential", {"gstin": GSTIN}, "auth_token"), "token-new")

    def at(self, **offset):
        """Local time this far after the login."""
        return LOGIN_TIME + datetime.timedelta(**offset)

    def travel(self, **offset):
        traveller = time_machine.travel(
            self.at(**offset).replace(tzinfo=ZoneInfo(get_system_timezone())), tick=False
        )
        traveller.start()
        self.addCleanup(traveller.stop)

    def reply_to_authenticate(self, request):
        reply = self.replies[json.loads(request.body)["action"]]
        return 200, {}, json.dumps(reply() if callable(reply) else reply)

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
