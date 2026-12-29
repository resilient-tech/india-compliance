import frappe
import frappe.defaults
import requests
from frappe.utils.user import get_users_with_role

from india_compliance.gst_india.utils import is_production_api_enabled

API_URL = "https://api.taxrail.dev"

# the same API, for networks that allow only our earlier domain
FALLBACK_API_URL = "https://asp.resilient.tech/v2"

# for calls that set USES_OLD_API: sandbox, and the NIC fallback
OLD_API_URL = "https://asp.resilient.tech"

API_URL_CACHE_KEY = "gst_api_url"
NOTIFICATION_KEY = "needs_api_access_notification"


def get_api_url():
    return frappe.cache.get_value(API_URL_CACHE_KEY) or find_api_url() or API_URL


def find_api_url():
    # found before sending: a failed request may have been carried out, so it isn't sent again
    for url in (API_URL, FALLBACK_API_URL):
        if is_reachable(url):
            frappe.cache.set_value(API_URL_CACHE_KEY, url)
            return url


def is_reachable(url):
    try:
        response = requests.get(f"{url}/client-ip", timeout=5)
    except requests.exceptions.RequestException:
        # a read timeout too: a firewall may accept the connection and never answer
        return False

    # a firewall's block page doesn't have this
    return "x-amzn-RequestId" in response.headers


def forget_api_url():
    frappe.cache.delete_value(API_URL_CACHE_KEY)


def recheck_api_url():
    """Go back to the main address once it's allowed, else ask System Managers to allow it."""
    if is_production_api_enabled():
        url = find_api_url()
        if url == FALLBACK_API_URL:
            for user in get_users_with_role("System Manager"):
                frappe.defaults.set_user_default(NOTIFICATION_KEY, 1, user=user)

        # neither could be reached, so nothing is known to be fixed
        if url != API_URL:
            return

    frappe.defaults.clear_default(NOTIFICATION_KEY)


@frappe.whitelist(methods=["POST"])
def disable_api_access_notification():
    frappe.defaults.clear_user_default(NOTIFICATION_KEY)
