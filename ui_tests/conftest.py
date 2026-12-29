import os
from pathlib import Path

import frappe
import pytest
from dotenv import load_dotenv
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Playwright

BENCH_PATH = Path(__file__).parents[3]
ENV_FILE = Path(__file__).parents[1] / ".env"

load_dotenv(ENV_FILE, override=True)

SITE = os.environ.get("SITE", "ic_test.localhost")
SITE_PORT = os.environ.get("SITE_PORT", "8000")
USER = os.environ.get("FRAPPE_USER", "Administrator")
PASSWORD = os.environ.get("ADMIN_PASSWORD", "admin")

# Rewritten on every run, and left on disk so `playwright codegen --load-storage`
# can open an authenticated recorder.
AUTH_STATE = Path(__file__).parent / ".auth" / "admin.json"
VIEWPORT = {"width": 1400, "height": 960}

NOTIFICATION_KEYS = (
    "needs_audit_trail_notification",
    "needs_item_tax_template_notification",
    "needs_new_gst_category_notification",
)


def pytest_sessionstart(session):
    sites_path = os.environ.get("FRAPPE_SITES_PATH") or str(BENCH_PATH / "sites")

    if not Path(sites_path, SITE).is_dir():
        pytest.exit(
            f"No site {SITE} under {sites_path}. Set SITE, or FRAPPE_SITES_PATH if the "
            "bench is not three levels above this file.",
            returncode=1,
        )

    # frappe logs to "../logs", which exists only when run from bench's sites/; print logs instead
    os.environ.setdefault("FRAPPE_STREAM_LOGGING", "1")

    frappe.init(SITE, sites_path=sites_path)

    if not (frappe.conf.allow_tests or os.environ.get("CI")):
        pytest.exit(
            f"Testing is disabled for {SITE}. Enable it with:\n"
            f"    bench --site {SITE} set-config allow_tests true",
            returncode=1,
        )

    frappe.connect()
    frappe.db.sql("SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED")

    for key in NOTIFICATION_KEYS:
        frappe.defaults.clear_default(key)
        frappe.defaults.clear_user_default(key)

    frappe.db.set_value("User", USER, "simultaneous_sessions", 10)
    frappe.db.commit()  # nosemgrep
    frappe.clear_cache()


def pytest_sessionfinish(session, exitstatus):
    frappe.destroy()


# ---- once per run (scope="session"): pytest calls each fixture on first use and reuses the result


@pytest.fixture(scope="session")
def base_url() -> str:
    return os.environ.get("BASE_URL") or f"http://{SITE}:{SITE_PORT}"


@pytest.fixture(scope="session")
def save_login_cookie(playwright: Playwright, base_url: str) -> str:
    api = playwright.request.new_context(base_url=base_url, fail_on_status_code=True)

    try:
        api.post("/api/method/login", form={"usr": USER, "pwd": PASSWORD})
        AUTH_STATE.parent.mkdir(parents=True, exist_ok=True)
        api.storage_state(path=AUTH_STATE)
    except PlaywrightError as error:
        pytest.fail(
            f"Could not log in as {USER} at {base_url}: {error}\n\n"
            f"Is a server running?  bench --site {SITE} serve --port {SITE_PORT}"
        )
    finally:
        api.dispose()

    return str(AUTH_STATE)


# overrides pytest-playwright's fixture; the same-named parameter is the plugin's default
@pytest.fixture(scope="session")
def browser_type_launch_args(browser_type_launch_args: dict) -> dict:
    if not os.environ.get("CI"):
        return browser_type_launch_args

    return {
        **browser_type_launch_args,
        "args": [
            *browser_type_launch_args.get("args", []),
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--disable-gpu",
        ],
    }


# overrides pytest-playwright's fixture; the same-named parameter is the plugin's default
@pytest.fixture(scope="session")
def browser_context_args(browser_context_args: dict, save_login_cookie: str) -> dict:
    return {**browser_context_args, "viewport": VIEWPORT, "storage_state": save_login_cookie}
