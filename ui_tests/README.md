# UI Tests

Browser tests for the Desk, written with
[Playwright&#39;s Python bindings](https://playwright.dev/python/docs/intro)
and run by `pytest`. `bench run-tests` cannot run them — it is frappe's
unittest runner and finds no `TestCase`.

## Install

`bench setup requirements --dev` installs `pytest`, `pytest-playwright`,
`pytest-timeout` and `python-dotenv` from `pyproject.toml`. It does **not**
install a browser — pip ships the driver, not the binary. Download it once:

```bash
bench setup requirements --dev
./env/bin/playwright install chromium
```

## One-time setup

Use a throwaway test site; the tests create and delete invoices on it.

```bash
bench --site <site> set-config allow_tests true
bench --site <site> execute india_compliance.tests.before_tests
```

## Configure

```bash
cp .env.example .env
```

Set `SITE` and `SITE_PORT` in `.env`. It wins over the same variables in your shell.

## Run

Keep `bench start` running (for redis), and serve the test site on its own port in another terminal:

```bash
bench --site <site> serve --port <port>
```

Then, from `apps/india_compliance`:

```bash
source ../../env/bin/activate

# everything
pytest

# a single file
pytest ui_tests/tests/test_purchase_invoice.py

# a single test
pytest ui_tests/tests/test_purchase_invoice.py::TestPurchaseInvoice::test_in_state_supplier_gets_cgst_and_sgst
```

### Run with a visible browser (headed mode)

The browser is headless by default. Add `--headed` to watch the run in a
visible window:

```bash
# everything, in a visible browser
pytest --headed

# one file, slowed down enough to follow
pytest --headed --slowmo 1000 ui_tests/tests/test_purchase_invoice.py --timeout=0
```

`--slowmo` takes a delay in milliseconds, applied before every action. To
stop on a line and step through the rest in the Playwright Inspector, call
`page.pause()` inside the test.

### Traces, video and screenshots

`--tracing=retain-on-failure --video=retain-on-failure --screenshot=only-on-failure` are already set in `pyproject.toml`, so a failing test leaves its artifacts under `test-results/`.

```bash
playwright show-trace test-results/<test-name>/trace.zip
```

To keep the artifacts for passing tests too, override on the command line:

```bash
pytest --tracing=on --video=on --screenshot=on
```

## Writing a test

Wrappers around Playwright locators live in `pages/base_page.py` (`BasePage`,
the Desk) and `pages/form_page.py` (`FormPage`, one open form).

Every test class inherits `UITest` (`ui_tests/base.py`), which gives it
`self.open_form("Purchase Invoice")`: the form, open on a logged-in desk.

```python
import frappe

from ui_tests.base import UITest
from ui_tests.utils.transaction import fill_items_table


class TestPurchaseInvoice(UITest):
    @classmethod
    def setup_class(cls):
        cls.supplier = frappe.get_doc("Supplier", "_Test Registered Supplier")
        cls.item = frappe.get_doc("Item", "_Test Trading Goods 1")

    def test_something(self):
        form = self.open_form("Purchase Invoice")
        form.fill_fields(
            {"supplier": self.supplier.name, "bill_no": "UI-TEST-001"}
        )
        fill_items_table(
            form, [{"item_code": self.item.name, "qty": 1, "rate": 100}]
        )
        form.save()
```

Read records with `frappe.get_doc` in `setup_class`; pytest calls it once per
class, after the database is connected.
**CI has only what `india_compliance.tests.before_tests` seeds from
`tests/test_records.json`** — a record you created by hand locally does not
exist there, and the test fails with `DoesNotExistError`.

Assert anything a client script computes **before** the save. Move it after,
and a server hook setting the same field will make a broken client script
look fine.

`UITest` also cleans up: it records every document the browser saves and,
after the last test of the class, cancels it if submitted and deletes it.
Tests in one class see each other's documents, like the server tests. A class
that defines its own `teardown_class` must call `super().teardown_class()`.

## Recording with codegen

Codegen opens two windows — a browser, and an inspector that writes out the
test as you click. Record from the `ui_tests` directory:

```bash
cd <bench>/apps/india_compliance/ui_tests
```

**First time** — creates `.auth/admin.json`. Log in as
Administrator in the window that opens, then close it; the session is written
to that file:

```bash
playwright codegen --save-storage=.auth/admin.json \
  "http://<site>:<port>/login?redirect-to=/desk"
```

**Every time after** — load that session, and the recorder opens straight on
an authenticated desk:

```bash
playwright codegen --load-storage=.auth/admin.json \
  "http://<site>:<port>/desk"
```

What comes out is a draft, not a test — a flat script of raw locators.
Refactor it onto `BasePage` and `FormPage` before committing: the recorded
locators break on the next layout change, the page objects do not.
