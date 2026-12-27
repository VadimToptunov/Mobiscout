"""Gate chaining (device-free): a login that reveals an OTP that reveals the app
is passed as a *sequence* — each gate by its own waypoint — instead of handing a
revealed gate to normal exploration (which would type junk into it)."""

from framework.crawler.app_crawler import AppCrawler, parse_screen
from framework.crawler.waypoints import Waypoint

APP = "com.example.app"


def _n(text, bounds, cls="android.widget.Button"):
    x1, y1, x2, y2 = bounds
    return (
        f'<node class="{cls}" resource-id="" text="{text}" content-desc="" '
        f'clickable="true" bounds="[{x1},{y1}][{x2},{y2}]"/>'
    )


def _xml(*nodes):
    return '<hierarchy rotation="0">' + "".join(nodes) + "</hierarchy>"


class _ChainDriver:
    """login (input + Log in) -> otp (input + Verify) -> home. Each submit advances."""

    _SCREENS = {
        "login": _xml(_n("Username", (0, 0, 200, 40), cls="android.widget.EditText"), _n("Log in", (0, 50, 100, 90))),
        "otp": _xml(
            _n("Enter the code", (0, 0, 200, 30)),
            _n("code", (0, 40, 200, 80), cls="android.widget.EditText"),
            _n("Verify", (0, 90, 100, 130)),
        ),
        "home": _xml(_n("Welcome to your account", (0, 0, 200, 40))),
    }

    def __init__(self):
        self.state = "login"
        self.typed = []

    def page_source(self):
        return self._SCREENS[self.state]

    def current_package(self):
        return APP

    def back(self):
        pass

    def type_text(self, text):
        self.typed.append(text)

    def _label_at(self, x, y):
        for e in parse_screen(self.page_source()).elements:
            x1, y1, x2, y2 = e.bounds
            if x1 <= x <= x2 and y1 <= y <= y2:
                return e.label
        return ""

    def tap(self, x, y):
        label = self._label_at(x, y).lower()
        if self.state == "login" and label == "log in":
            self.state = "otp"
        elif self.state == "otp" and label == "verify":
            self.state = "home"


def test_pass_gates_chains_login_then_otp():
    driver = _ChainDriver()
    crawler = AppCrawler(
        driver,
        APP,
        waypoints=[
            # OTP first (specific), login second (general) — apply_first_match order.
            Waypoint(
                when={"text_contains": "enter the code"},
                action="fill",
                data={"fields": {"code": "424242"}, "submit": "verify"},
            ),
            Waypoint(when={"has_input": True}, action="fill", data={"fields": {"user": "demo"}, "submit": "log in"}),
        ],
    )
    login = parse_screen(driver.page_source())
    assert crawler._pass_gates(login) is True
    # Chained through BOTH gates to the app — not stranded on the OTP screen.
    assert driver.state == "home"
    # The OTP field got the real code, not a sample value.
    assert "424242" in driver.typed


def test_pass_gates_no_waypoints_is_false():
    driver = _ChainDriver()
    crawler = AppCrawler(driver, APP)
    assert crawler._pass_gates(parse_screen(driver.page_source())) is False
    assert driver.state == "login"


class _PingPongDriver:
    """login -> OTP -> back to login: a wrong or expired code returns to the login screen.
    Every submit is counted — on a real backend each login fill can send an SMS and each
    OTP fill counts toward a lockout."""

    _SCREENS = {
        "login": _xml(
            '<node class="android.widget.EditText" resource-id="user" text="" content-desc="" '
            'clickable="true" bounds="[0,0][200,40]"/>',
            '<node class="android.widget.Button" resource-id="submit" text="" content-desc="" '
            'clickable="true" bounds="[0,50][100,90]"/>',
        ),
        "otp": _xml(
            '<node class="android.widget.EditText" resource-id="code" text="" content-desc="" '
            'clickable="true" bounds="[0,0][200,40]"/>',
            '<node class="android.widget.Button" resource-id="verify" text="" content-desc="" '
            'clickable="true" bounds="[0,50][100,90]"/>',
        ),
    }

    def __init__(self):
        self.state = "login"
        self.submits = {"login": 0, "otp": 0}

    def page_source(self):
        return self._SCREENS[self.state]

    def current_package(self):
        return APP

    def back(self):
        pass

    def tap(self, x, y):
        if 50 <= y <= 90:
            self.submits[self.state] += 1
            self.state = "otp" if self.state == "login" else "login"


def test_two_gates_that_send_each_other_back_are_filled_a_bounded_number_of_times():
    """A fill that gets past its gate does not count toward the cap (a session that re-locks is
    passed as often as it locks), but a chain that comes back to a gate it already filled did
    not clear it: that counts, so login -> OTP -> login never loops."""
    driver = _PingPongDriver()
    waypoints = [
        Waypoint(when={"resource_id": "user"}, action="tap", data={"target": "submit"}),
        Waypoint(when={"resource_id": "code"}, action="tap", data={"target": "verify"}),
    ]
    AppCrawler(driver, APP, max_steps=40, max_depth=4, waypoints=waypoints).crawl()
    cap = AppCrawler._MAX_WAYPOINT_FIRES
    assert driver.submits["login"] <= cap + 1, driver.submits
    assert driver.submits["otp"] <= cap + 1, driver.submits
