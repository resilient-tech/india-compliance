from playwright.sync_api import Locator, Page, expect

from ui_tests.pages.base_page import TIMEOUT

# the colour of Frappe's own solid red button, whatever its theme tokens are
RED_BUTTON_COLOUR = """() => {
    const button = frappe.ui.button({ variant: "solid", theme: "red" }).appendTo(document.body);
    const colour = button.css("background-color");
    button.remove();
    return colour;
}"""


def wait_for_input_value(locator: Locator, value: str, timeout: int = TIMEOUT) -> None:
    expect(locator).to_have_value(value, timeout=timeout)


def wait_for_network_idle(page: Page, timeout: int = TIMEOUT) -> None:
    page.wait_for_load_state("networkidle", timeout=timeout)


def dismiss_modals(form, timeout: int = TIMEOUT) -> list[str]:
    modals = form.get_modals()
    closed: list[str] = []

    while count := modals.count():
        modal = modals.last
        closed.append((modal.locator(".modal-title").first.inner_text() or "").strip())
        modal.locator(".btn-modal-close").first.click()
        expect(modals).to_have_count(count - 1, timeout=timeout)

    return closed


def expect_red_button(button: Locator) -> None:
    # frappe.warn themes its destructive button the same way
    expect(button).to_have_attribute("data-theme", "red")
    expect(button).to_have_css("background-color", button.page.evaluate(RED_BUTTON_COLOUR))
