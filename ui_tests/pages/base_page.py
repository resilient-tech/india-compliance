from playwright.sync_api import Locator, Page

DESK_SETTLED = """() => {
    const f = window.frappe;
    if (!f?.app) return false;
    if (f.request.ajax_count !== 0) return false;

    return document.body.dataset.ajaxState !== "triggered";
}"""

# the desk fetches each sprite in app_include_icons into #all-symbols after the page loads
ICON_SPRITES_LOADED = """() => {
    const sprites = [...document.scripts].filter((script) => script.text.includes("all-symbols"));
    return document.querySelectorAll("#all-symbols > svg").length >= sprites.length;
}"""

# frappe.utils.icon draws <use href="#id">, which is blank when no sprite holds that id
MISSING_ICONS = """(names) => names.filter((name) => {
    const href = $(frappe.utils.icon(name)).find("use").attr("href");
    return !document.getElementById(href.slice(1));
})"""

# Frappe 16 ships no font-awesome, so an <i class="fa ..."> is blank too
BLANK_ICONS = """(scope) => [
    ...[...scope.querySelectorAll("use")]
        .map((use) => use.getAttribute("href"))
        .filter((href) => !document.getElementById(href.slice(1))),
    ...[...scope.querySelectorAll(".fa")].map((icon) => icon.className),
]"""

TIMEOUT = 15_000
SAVE_METHOD = "frappe.desk.form.save.savedocs"


class BasePage:
    def __init__(self, page: Page):
        self.page = page

    def wait_for_load(self, timeout: int = TIMEOUT) -> None:
        # how long wait_for_load can wait for api replies
        self.page.wait_for_function(DESK_SETTLED, timeout=timeout, polling=100)
        self.page.locator(".layout-main-section:visible > *:visible").first.wait_for(timeout=timeout)

    def reload(self) -> None:
        self.page.reload()
        self.wait_for_load()

    def get_url(self) -> str:
        return self.page.url

    def click_button(self, text: str) -> None:
        self.page.locator(".page-container:visible").get_by_role(
            "button", name=text, exact=True
        ).first.click()
        self.wait_for_load()

    def click_action(self, name: str) -> None:
        self.click_button("Actions")
        self.page.locator('.es-menu [role="menuitem"]', has_text=name).first.click()
        self.wait_for_load()

    def get_modals(self) -> Locator:
        return self.page.locator(".modal:visible")

    def get_missing_icons(self, names: list[str]) -> list[str]:
        self.wait_for_icons()
        return self.page.evaluate(MISSING_ICONS, names)

    def get_blank_icons(self, scope: Locator) -> list[str]:
        self.wait_for_icons()
        return scope.evaluate(BLANK_ICONS)

    def wait_for_icons(self) -> None:
        self.page.wait_for_function(ICON_SPRITES_LOADED, polling=100)
