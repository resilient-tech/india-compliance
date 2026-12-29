from ui_tests.pages.base_page import BasePage

PAGE_METHOD = "**/api/method/india_compliance.gst_india.page.india_compliance_account."
GSP_API = "https://asp.resilient.tech/v1/"

# the account page opens its sign-up form only when these find no api secret or session saved
SAVED_ACCOUNT_METHODS = ("get_api_secret", "get_auth_session")


class AccountPage(BasePage):
    def open_signed_out(self) -> "AccountPage":
        for method in SAVED_ACCOUNT_METHODS:
            self.stub_method(method, None)

        return self.open()

    def open_signed_in(self) -> "AccountPage":
        self.stub_method("get_api_secret", "ui-test-key")
        self.stub_method("set_api_secret", None)

        return self.open()

    def open(self) -> "AccountPage":
        # a Vue app with no desk layout for wait_for_load() to wait on
        self.page.goto("/desk/india-compliance-account")

        return self

    def stub_method(self, method: str, message) -> None:
        self.page.route(PAGE_METHOD + method, lambda route: route.fulfill(json={"message": message}))

    def stub_gsp(self, endpoint: str, message=None, *, status: int = 200, **reply) -> None:
        # the browser calls the GSP from the site's origin, so the reply must allow it
        self.page.route(
            GSP_API + endpoint,
            lambda route: route.fulfill(
                status=status,
                json={"message": message, **reply},
                headers={"Access-Control-Allow-Origin": "*"},
            ),
        )
