from unittest.mock import patch

import frappe
import frappe.defaults
import requests
import responses
from frappe.tests import IntegrationTestCase, change_settings
from frappe.utils.user import get_users_with_role

from india_compliance.exceptions import GatewayTimeoutError, GSPServerError
from india_compliance.gst_india.api_classes.api_url import (
    API_URL,
    API_URL_CACHE_KEY,
    FALLBACK_API_URL,
    NOTIFICATION_KEY,
    forget_api_url,
    get_api_url,
    recheck_api_url,
)
from india_compliance.gst_india.api_classes.taxpayer_base import StaticResourcesAPI

BLOCKED = requests.exceptions.ConnectionError("blocked")


class TestAPIURL(IntegrationTestCase):
    def setUp(self):
        forget_api_url()
        self.addCleanup(forget_api_url)

    def set_reachable(self, main, fallback=True):
        for url, is_reachable in ((API_URL, main), (FALLBACK_API_URL, fallback)):
            responses.upsert(
                responses.GET,
                f"{url}/client-ip",
                status=401,
                headers={"x-amzn-RequestId": "test"},
                body='{"success": false}' if is_reachable else BLOCKED,
            )

    def is_notified(self):
        user = get_users_with_role("System Manager")[0]
        return frappe.defaults.get_user_default(NOTIFICATION_KEY, user)

    @responses.activate
    @change_settings("GST Settings", {"enable_api": 1, "sandbox_mode": 0})
    def test_site_behind_a_firewall(self):
        # blocked: use the fallback, found once
        self.set_reachable(main=False)
        self.assertEqual(get_api_url(), FALLBACK_API_URL)
        self.assertEqual(get_api_url(), FALLBACK_API_URL)
        self.assertEqual(len(responses.calls), 2)

        # still blocked: ask to allow the main address
        recheck_api_url()
        self.assertEqual(get_api_url(), FALLBACK_API_URL)
        self.assertTrue(self.is_notified())

        # allowed: go back to it
        self.set_reachable(main=True)
        recheck_api_url()
        self.assertEqual(get_api_url(), API_URL)
        self.assertFalse(self.is_notified())

    @responses.activate
    @change_settings("GST Settings", {"enable_api": 1, "sandbox_mode": 0})
    def test_reminder_only_while_it_is_needed(self):
        self.set_reachable(main=False)
        recheck_api_url()
        self.assertTrue(self.is_notified())

        # neither answers: nothing is known to be fixed
        self.set_reachable(main=False, fallback=False)
        forget_api_url()
        recheck_api_url()
        self.assertTrue(self.is_notified())

        # disabled, or sandbox, which uses the old API
        self.set_reachable(main=False)
        with patch(f"{recheck_api_url.__module__}.is_production_api_enabled", return_value=False):
            recheck_api_url()

        self.assertFalse(self.is_notified())

    @responses.activate
    def test_block_page_is_not_the_api(self):
        self.set_reachable(main=False)
        responses.upsert(responses.GET, f"{API_URL}/client-ip", body="Blocked by your administrator")
        self.assertEqual(get_api_url(), FALLBACK_API_URL)

    @responses.activate
    def test_firewall_that_never_answers(self):
        self.set_reachable(main=True)
        responses.replace(responses.GET, f"{API_URL}/client-ip", body=requests.exceptions.ReadTimeout())
        self.assertEqual(get_api_url(), FALLBACK_API_URL)

    @responses.activate
    def test_nothing_is_remembered_while_offline(self):
        self.set_reachable(main=False, fallback=False)
        self.assertEqual(get_api_url(), API_URL)

        self.set_reachable(main=False)
        self.assertEqual(get_api_url(), FALLBACK_API_URL)

    @responses.activate
    @change_settings("GST Settings", {"enable_api": 1, "sandbox_mode": 0})
    def test_failed_request_is_never_sent_again(self):
        cases = (
            # may have reached the portal
            (requests.exceptions.ReadTimeout("timed out"), GatewayTimeoutError, API_URL),
            (BLOCKED, GSPServerError, FALLBACK_API_URL),
            # never sent, but no other address to try
            (requests.exceptions.ConnectTimeout("timed out"), GatewayTimeoutError, API_URL),
        )

        for error, exception, next_url in cases:
            with self.subTest(error=type(error).__name__):
                forget_api_url()
                self.set_reachable(main=True)
                sent = responses.upsert(responses.GET, f"{API_URL}/gst/public-keys/nic", body=error)

                self.assertRaises(exception, StaticResourcesAPI().get_nic_public_key)
                self.assertEqual(sent.call_count, 1)

                # the next call looks for a working address
                self.set_reachable(main=False)
                self.assertEqual(get_api_url(), next_url)

    @responses.activate
    @change_settings("GST Settings", {"enable_api": 1, "sandbox_mode": 0})
    def test_unsent_request_goes_to_the_other_address(self):
        for blocked, allowed in ((API_URL, FALLBACK_API_URL), (FALLBACK_API_URL, API_URL)):
            with self.subTest(blocked=blocked):
                frappe.cache.set_value(API_URL_CACHE_KEY, blocked)
                self.set_reachable(main=allowed == API_URL, fallback=allowed == FALLBACK_API_URL)
                path = "/gst/public-keys/nic"
                error = requests.exceptions.ConnectTimeout("timed out")
                tried = responses.upsert(responses.GET, blocked + path, body=error)
                sent = responses.upsert(
                    responses.GET, allowed + path, json={"success": True, "data": {"public_key": allowed}}
                )

                self.assertEqual(StaticResourcesAPI().get_nic_public_key(), allowed)
                self.assertEqual((tried.call_count, sent.call_count), (1, 1))
                self.assertEqual(get_api_url(), allowed)
