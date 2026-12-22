import json
import re
from collections import defaultdict
from pathlib import Path

from playwright.sync_api import expect

import india_compliance
from ui_tests.base import UITest
from ui_tests.pages.account_page import AccountPage

APP_PATH = Path(india_compliance.__file__).parent
CLIENT_CODE = ("*.js", "*.vue", "*.html")
BUILT_CODE = {"dist", "node_modules"}
MENU_FILES = ("*/sidebar/*/*.json", "*/workspace/*/*.json", "dock/*/*.json")

ICON_CALL = re.compile(r"frappe\.utils\.icon\(\s*([^,)]+)")
# PRT and GSTR-1 columns hand the name to get_icon(value, column, data, icon)
GET_ICON_CALL = re.compile(r"get_icon\(\.\.\.args, ([^)]+)\)")
# the helper's body runs to the brace at its own indent
GET_ICON_HELPER = re.compile(
    r"^(?P<indent> *)(?:function )?get_icon\((?:\w+, )*(?P<parameter>\w+)\) \{$(?P<body>.*?)^(?P=indent)\}",
    re.MULTILINE | re.DOTALL,
)
QUOTED_NAME = re.compile(r"""(["'`])([\w-]+)\1""")

FONT_AWESOME = re.compile(r"\bfa-[\w$]")
HAS_ERROR = re.compile(r"\bhas-error\b")


class TestIcons(UITest):
    def test_every_icon_name_is_in_the_desk_icon_set(self):
        names, unreadable = find_icon_names()
        assert not unreadable, (
            "frappe.utils.icon() gets a name this test can't read; teach find_icon_names where it comes from:\n"
            + "\n".join(unreadable)
        )

        missing = self.open_desk().get_missing_icons(sorted(names))
        assert not missing, (
            "No icon by this name in the desk's icon set, so it draws a blank spot:\n"
            + "\n".join(f"  {name}: {', '.join(names[name])}" for name in missing)
        )

    def test_account_email_field_draws_its_state_icons(self):
        account = AccountPage(self.page).open_signed_out()
        email = self.page.get_by_placeholder("Email")
        email_field = self.page.locator(".frappe-control", has=email)
        state_icon = email_field.locator(".suffix-icon")

        # invalid
        email.fill("someone")
        expect(email_field).to_have_class(HAS_ERROR)
        expect(state_icon.locator("svg, .fa")).to_have_count(1)
        blank = account.get_blank_icons(state_icon)

        # valid
        email.fill("someone@example.com")
        expect(email_field).not_to_have_class(HAS_ERROR)
        expect(state_icon.locator("svg, .fa")).to_have_count(1)
        blank += account.get_blank_icons(state_icon)

        assert not blank, f"The email field on the account page draws blank icons: {blank}"


def test_client_code_has_no_font_awesome():
    found = [
        f"  {path.relative_to(APP_PATH.parent)}:{number}: {line.strip()}"
        for path, text in read_client_code()
        for number, line in enumerate(text.splitlines(), start=1)
        if FONT_AWESOME.search(line)
    ]
    assert not found, "Frappe 16 ships no font-awesome, so these draw a blank spot:\n" + "\n".join(found)


def find_icon_names() -> tuple[dict[str, list[str]], list[str]]:
    names = defaultdict(list)
    unreadable = []

    for path, text in read_client_code():
        # a get_icon helper's names come from its callers, which GET_ICON_CALL reads
        passed_on = {
            call.start()
            for helper in GET_ICON_HELPER.finditer(text)
            for call in ICON_CALL.finditer(text, helper.start("body"), helper.end("body"))
            if call[1].strip() == helper["parameter"]
        }

        for pattern in (ICON_CALL, GET_ICON_CALL):
            for call in pattern.finditer(text):
                if quoted := QUOTED_NAME.fullmatch(call[1].strip()):
                    names[quoted[2]].append(get_place(path, text, call))
                elif call.start() not in passed_on:
                    unreadable.append(f"  {get_place(path, text, call)}: {call[0]}")

    for pattern in MENU_FILES:
        paths = sorted(APP_PATH.glob(pattern))
        assert paths, f"No menu files match {pattern}"

        for path in paths:
            menu = json.loads(path.read_text())
            icons = [menu.get("header_icon"), menu.get("icon")]
            for icon in icons + [item.get("icon") for item in menu.get("items", [])]:
                if icon:
                    names[icon].append(str(path.relative_to(APP_PATH.parent)))

    return names, unreadable


def read_client_code():
    for pattern in CLIENT_CODE:
        for path in sorted(APP_PATH.rglob(pattern)):
            if BUILT_CODE.isdisjoint(path.relative_to(APP_PATH).parts):
                yield path, path.read_text()


def get_place(path: Path, text: str, match: re.Match) -> str:
    line = text.count("\n", 0, match.start()) + 1
    return f"{path.relative_to(APP_PATH.parent)}:{line}"
