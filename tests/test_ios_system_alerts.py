"""iOS system (SpringBoard) alerts are not in the XCUITest page source: a first-launch
"Would Like to Send You Notifications" prompt covers the app, yet the source holds only the
app under it. A crawl that reads only the source taps under the alert, every tap does nothing,
and it records a screen of self-loops as "explored". The Appium alert API does see it
(``switch_to.alert.text``, ``mobile: alert`` getButtons), so the iOS driver checks it on every
dump and answers the alert with the crawl's dialog policy (grant to go on, never "Don't Allow").

Modelled on a live gate (NetNewsWire on an iOS 26 simulator); the app, its screens and the
fake Appium session below are synthetic."""

from typing import List, Optional, Tuple
from unittest import mock

import pytest
from selenium.common.exceptions import NoAlertPresentException

from framework.crawler.app_crawler import AppCrawler
from framework.crawler.appium_driver import IOSCrawlerDriver
from framework.crawler.parse import parse_screen

_BID = "com.example.reader"
_NOTIFY = (
    "\u201cReader\u201d Would Like to Send You Notifications\n"
    "Notifications may include alerts, sounds and icon badges. These can be configured in Settings."
)
_NOTIFY_BUTTONS = ["Don\u2019t Allow", "Allow"]
_LOCATION = "Allow \u201cReader\u201d to use your location?\nShows feeds near you."
_LOCATION_BUTTONS = ["Allow Once", "Allow While Using App", "Don\u2019t Allow"]
_TRACKING = "Allow \u201cReader\u201d to track your activity across other companies\u2019 apps and websites?"
_TRACKING_BUTTONS = ["Ask App Not to Track", "Allow"]
# An alert with no button the crawl may tap: "Settings" leaves the app.
_NO_WAY_ON = "Turn On Location Services to Allow \u201cReader\u201d to Determine Your Location"
_NO_WAY_ON_BUTTONS = ["Settings", "Cancel"]


def _el(itype: str, name: str, y: int) -> str:
    return (
        f'<XCUIElementType{itype} type="XCUIElementType{itype}" name="{name}" label="{name}" '
        f'x="0" y="{y}" width="200" height="40" visible="true" enabled="true"/>'
    )


# What each screen shows: (type, name, y). Buttons are what a tap reaches.
_SCREENS = {
    "feeds": [("StaticText", "Feeds", 60), ("Button", "Settings", 120), ("Button", "Add Feed", 180)],
    "settings": [("StaticText", "Preferences", 60), ("Button", "Account", 120)],
    "account": [("StaticText", "Signed out", 60)],
    "add_feed": [("StaticText", "Feed address", 60)],
}
_LINKS = {("feeds", "Settings"): "settings", ("feeds", "Add Feed"): "add_feed", ("settings", "Account"): "account"}


class _SwitchTo:
    """``driver.switch_to``: ``.alert`` raises, as Selenium does, when no alert is up."""

    def __init__(self, session: "FakeXCUITest") -> None:
        self._session = session

    @property
    def alert(self):
        if not self._session.alerts:
            raise NoAlertPresentException()
        return mock.Mock(text=self._session.alerts[0][0])


class FakeXCUITest:
    """An Appium XCUITest session over a small app, with system alerts over it that its
    page source never shows (as on a device). A tap while an alert is up lands on the alert's
    dimming overlay and does nothing."""

    def __init__(self, alerts: Optional[List[Tuple[str, List[str]]]] = None, app_alert: str = "") -> None:
        self.alerts = list(alerts or [])
        # "Alert" / "Sheet": the first of ``alerts`` is the app's own UIAlertController (an alert,
        # or an action sheet), which IS in the source. The alert API reports it too.
        self.app_alert = app_alert
        self.screen = "feeds"
        self.stack: List[str] = []
        self.answered: List[str] = []
        self.taps_under_alert = 0
        self.switch_to = _SwitchTo(self)

    @property
    def page_source(self) -> str:
        body = "".join(_el(t, n, y) for t, n, y in _SCREENS[self.screen])
        if self.app_alert and self.alerts:
            title, buttons = self.alerts[0]
            kind = f"XCUIElementType{self.app_alert}"
            body += (
                f'<{kind} type="{kind}" name="{title}" label="{title}" '
                'x="0" y="300" width="402" height="300" visible="true" enabled="true">'
                + "".join(_el("Button", b, 400 + 50 * i) for i, b in enumerate(buttons))
                + f"</{kind}>"
            )
        return (
            '<AppiumAUT><XCUIElementTypeApplication type="XCUIElementTypeApplication" name="Reader" '
            f'label="Reader" bundleId="{_BID}" x="0" y="0" width="402" height="874" visible="true">'
            f"{body}</XCUIElementTypeApplication></AppiumAUT>"
        )

    def execute_script(self, script: str, args: Optional[dict] = None):
        args = args or {}
        if script == "mobile: alert":
            if not self.alerts:
                raise NoAlertPresentException()
            if args["action"] == "getButtons":
                return list(self.alerts[0][1])
            assert args["buttonLabel"] in self.alerts[0][1]
            self.answered.append(args["buttonLabel"])
            self.alerts.pop(0)
            return None
        if script == "mobile: tap":
            if self.alerts:
                self.taps_under_alert += 1
                return None
            for itype, name, y in _SCREENS[self.screen]:
                if itype == "Button" and y <= args["y"] < y + 40 and (self.screen, name) in _LINKS:
                    self.stack.append(self.screen)
                    self.screen = _LINKS[(self.screen, name)]
            return None
        if script == "mobile: dragFromToForDuration":  # the Back edge-swipe
            if not self.alerts and self.stack:
                self.screen = self.stack.pop()
            return None
        if script == "mobile: activeAppInfo":
            return {"bundleId": _BID}
        return None

    def get_window_size(self) -> dict:
        return {"width": 402, "height": 874}

    def update_settings(self, settings: dict) -> None:
        pass

    def is_keyboard_shown(self) -> bool:
        return False

    def quit(self) -> None:
        pass


def _driver(session: FakeXCUITest, monkeypatch) -> IOSCrawlerDriver:
    with mock.patch("appium.webdriver.Remote", return_value=session):
        driver = IOSCrawlerDriver(bundle_id=_BID, answer_system_alerts=True)
    monkeypatch.setattr(driver, "_settle_wait", lambda: None)
    return driver


def _labels(source: str) -> List[str]:
    return [e.label for e in parse_screen(source).elements]


# --- the driver -------------------------------------------------------------------------------


def test_a_system_alert_over_the_app_is_answered_before_the_screen_is_read(monkeypatch):
    session = FakeXCUITest(alerts=[(_NOTIFY, _NOTIFY_BUTTONS)])
    driver = _driver(session, monkeypatch)

    source = driver.page_source()

    assert session.answered == ["Allow"]  # the grant, never "Don't Allow"
    assert not session.alerts
    assert "Settings" in _labels(source)
    assert driver.system_alerts == ["\u201cReader\u201d Would Like to Send You Notifications (tapped Allow)"]


def test_alerts_that_come_one_after_another_are_each_answered_with_a_grant(monkeypatch):
    session = FakeXCUITest(alerts=[(_LOCATION, _LOCATION_BUTTONS), (_NOTIFY, _NOTIFY_BUTTONS)])
    driver = _driver(session, monkeypatch)

    driver.page_source()

    assert not session.alerts
    assert len(session.answered) == 2 and "Don\u2019t Allow" not in session.answered
    assert len(driver.system_alerts) == 2


def test_the_refresh_read_answers_an_alert_too(monkeypatch):
    session = FakeXCUITest(alerts=[(_NOTIFY, _NOTIFY_BUTTONS)])
    driver = _driver(session, monkeypatch)
    monkeypatch.setattr("framework.crawler.appium_driver.time.sleep", lambda s: None)

    driver.refresh()

    assert session.answered == ["Allow"]


def test_the_same_alert_answered_twice_is_recorded_once(monkeypatch):
    session = FakeXCUITest(alerts=[(_NOTIFY, _NOTIFY_BUTTONS)])
    driver = _driver(session, monkeypatch)
    driver.page_source()
    session.alerts.append((_NOTIFY, _NOTIFY_BUTTONS))  # it came back after a relaunch

    driver.page_source()

    assert session.answered == ["Allow", "Allow"]
    assert len(driver.system_alerts) == 1


def test_the_apps_own_alert_is_left_to_the_crawl(monkeypatch):
    # The app's own alert IS in its page source: the crawl maps it and its blocklist guards its
    # buttons ("Delete"). The alert API reports it too, but answering it there would tap past it.
    session = FakeXCUITest(alerts=[("Delete feed?", ["Cancel", "Delete"])], app_alert="Alert")
    driver = _driver(session, monkeypatch)

    source = driver.page_source()

    assert session.answered == []
    assert "Delete" in _labels(source)
    assert driver.system_alerts == []


@pytest.mark.parametrize("buttons", [["Mark All as Read", "Cancel"], ["Continue", "Cancel"]])
def test_the_apps_own_action_sheet_is_left_to_the_crawl(monkeypatch, buttons):
    # WebDriverAgent's alert API reports an app's action sheet as "the alert" too (fb_alertElement
    # looks for an Alert or a Sheet). Answering it there would end the crawl on a sheet with no
    # button the policy allows, or tap its "Continue" past the crawl's blocklist and money guards.
    session = FakeXCUITest(alerts=[("Mark all articles as read?", buttons)], app_alert="Sheet")
    driver = _driver(session, monkeypatch)

    source = driver.page_source()

    assert session.answered == []
    assert buttons[0] in _labels(source)  # mapped like any screen
    assert driver.system_alerts == [] and driver.alerts_answered == 0


def test_a_read_outside_a_crawl_leaves_the_alert_alone(monkeypatch):
    # The IDE's UI tree reads the screen through the same driver: a look must not tap "Allow" and
    # grant a permission on the user's device, nor fail because an alert is up.
    session = FakeXCUITest(alerts=[(_NOTIFY, _NOTIFY_BUTTONS)])
    with mock.patch("appium.webdriver.Remote", return_value=session):
        driver = IOSCrawlerDriver(bundle_id=_BID)

    source = driver.page_source()

    assert session.answered == [] and session.alerts
    assert "Settings" in _labels(source)
    assert driver.system_alerts == []


class _BuiltWith:
    """Stands in for IOSCrawlerDriver: records the keyword arguments it was built with."""

    calls: List[dict] = []

    def __init__(self, **kwargs) -> None:
        _BuiltWith.calls.append(kwargs)


def _no_appium_server(monkeypatch):
    monkeypatch.setattr("framework.crawler.appium_server.ensure_appium", lambda server, **k: (server, None))
    monkeypatch.setattr("framework.health.preflight.preflight", lambda *a, **k: [])


def test_only_a_crawl_has_its_driver_answer_alerts(monkeypatch):
    from framework.cli.crawl_service import build_crawl_driver
    from framework.cli.daemon_commands import JSONRPCServer
    from framework.crawler import pipeline

    _BuiltWith.calls = []
    _no_appium_server(monkeypatch)
    monkeypatch.setattr("framework.crawler.appium_driver.IOSCrawlerDriver", _BuiltWith)
    monkeypatch.setattr("framework.crawler.IOSCrawlerDriver", _BuiltWith)

    pipeline._make_driver({"package": _BID, "platform": "ios"})
    build_crawl_driver(
        package=_BID,
        platform="ios",
        driver="adb",
        serial=None,
        udid=None,
        device_name=None,
        server="http://localhost:4723",
        extra_caps={},
        launch_args=(),
        app_activity=None,
    )
    JSONRPCServer()._session_driver({"platform": "ios", "bundle_id": _BID})  # the IDE's UI tree / taps

    assert [c.get("answer_system_alerts", False) for c in _BuiltWith.calls] == [True, True, False]


def test_no_alert_costs_one_alert_check_and_nothing_else(monkeypatch):
    session = FakeXCUITest()
    driver = _driver(session, monkeypatch)
    calls = []
    real = session.execute_script
    monkeypatch.setattr(session, "execute_script", lambda s, a=None: calls.append(s) or real(s, a))

    driver.page_source()

    assert calls == []  # no getButtons / accept when the alert API reports none
    assert driver.system_alerts == []


# --- the crawl ---------------------------------------------------------------------------------


def test_the_crawl_answers_a_first_launch_alert_and_explores_the_app_behind_it(monkeypatch):
    session = FakeXCUITest(alerts=[(_NOTIFY, _NOTIFY_BUTTONS)])
    driver = _driver(session, monkeypatch)

    result = AppCrawler(driver, _BID, max_steps=40, max_depth=6).crawl()

    assert session.taps_under_alert == 0
    labels = {(t[1].label, t[0] != t[2]) for t in result.transitions}
    assert ("Settings", True) in labels and ("Add Feed", True) in labels
    assert len(result.screens) == 4
    assert result.system_alerts == ["\u201cReader\u201d Would Like to Send You Notifications (tapped Allow)"]


def test_a_prompt_with_nothing_to_grant_is_dismissed_with_not_now_as_a_nag_is(monkeypatch):
    # "Not Now" is how the crawl already gets past an in-app nag (obstacles._NAG_DISMISS); a
    # system prompt with only that and "Settings" must not end the crawl.
    session = FakeXCUITest(alerts=[("Sign in to Apple Account\nEnter the password.", ["Not Now", "Settings"])])
    driver = _driver(session, monkeypatch)

    result = AppCrawler(driver, _BID, max_steps=40, max_depth=6).crawl()

    assert session.answered == ["Not Now"]
    assert session.taps_under_alert == 0
    assert len(result.screens) == 4 and not result.not_explored
    assert result.system_alerts == ["Sign in to Apple Account (tapped Not Now)"]


def test_the_tracking_prompt_is_declined_as_consent_is(monkeypatch):
    session = FakeXCUITest(alerts=[(_TRACKING, _TRACKING_BUTTONS)])
    driver = _driver(session, monkeypatch)

    driver.page_source()

    assert session.answered == ["Ask App Not to Track"]


def test_an_alert_the_crawl_may_not_answer_ends_it_with_nothing_tapped_under_it(monkeypatch):
    # No button the policy allows ("Settings" leaves the app; "Cancel" is not one the crawl taps on
    # a dialog): the crawl must not tap under the alert, and must not call the app explored.
    title = _NO_WAY_ON
    session = FakeXCUITest(alerts=[(title, _NO_WAY_ON_BUTTONS)])
    driver = _driver(session, monkeypatch)

    result = AppCrawler(driver, _BID, max_steps=40, max_depth=6).crawl()

    assert session.taps_under_alert == 0
    assert session.answered == []
    assert result.transitions == []
    assert result.stop_reason != "explored"
    assert [(g.reason, g.what) for g in result.not_explored] == [("system_alert", title)]
    assert title in (result.ended_early or "")


def test_an_alert_that_will_not_go_away_ends_the_crawl_rather_than_tap_under_it(monkeypatch):
    session = FakeXCUITest(alerts=[(_NOTIFY, _NOTIFY_BUTTONS)])
    real = session.execute_script

    def accept_does_not_take(script, args=None):
        if script == "mobile: alert" and args and args.get("action") == "accept":
            session.answered.append(args["buttonLabel"])
            return None  # the alert stays up
        return real(script, args)

    monkeypatch.setattr(session, "execute_script", accept_does_not_take)

    result = AppCrawler(_driver(session, monkeypatch), _BID, max_steps=40, max_depth=6).crawl()

    assert session.taps_under_alert == 0
    assert result.transitions == []
    assert [g.reason for g in result.not_explored] == ["system_alert"]


def test_a_tap_an_alert_took_is_made_again_not_recorded_as_going_nowhere(monkeypatch):
    # The alert comes up after the read the tap was planned on (an app that asks a beat after
    # launch, or after a fetch), so the tap lands on it; the read after the tap answers it. That
    # tap went nowhere because of the alert: recorded, it would read as a Settings self-loop and
    # the whole Settings branch would go unexplored while the crawl reported "explored".
    session = FakeXCUITest()
    real = session.execute_script

    def prompt_before_the_first_tap(script, args=None):
        if script == "mobile: tap" and not session.answered and not session.alerts:
            session.alerts.append((_NOTIFY, _NOTIFY_BUTTONS))
        return real(script, args)

    monkeypatch.setattr(session, "execute_script", prompt_before_the_first_tap)

    result = AppCrawler(_driver(session, monkeypatch), _BID, max_steps=40, max_depth=6).crawl()

    assert session.taps_under_alert == 1 and session.answered == ["Allow"]
    assert not [t for t in result.transitions if t[0] == t[2]]  # no self-loop recorded for it
    assert any(t[1].label == "Account" and t[0] != t[2] for t in result.transitions)
    assert len(result.screens) == 4


class FakeTabbedXCUITest(FakeXCUITest):
    """The same app behind a tab bar: Feeds | Search, side by side at the bottom."""

    _TABS = (("Feeds", 0, "feeds"), ("Search", 201, "search"))
    _TAB_Y = 800

    @property
    def page_source(self) -> str:
        body = "".join(_el(t, n, y) for t, n, y in _TAB_SCREENS[self.screen])
        tabs = "".join(
            f'<XCUIElementTypeButton type="XCUIElementTypeButton" name="{n}" label="{n}" x="{x}" '
            f'y="{self._TAB_Y}" width="200" height="50" visible="true" enabled="true"/>'
            for n, x, _ in self._TABS
        )
        return (
            '<AppiumAUT><XCUIElementTypeApplication type="XCUIElementTypeApplication" name="Reader" '
            f'label="Reader" bundleId="{_BID}" x="0" y="0" width="402" height="874" visible="true">{body}'
            '<XCUIElementTypeTabBar type="XCUIElementTypeTabBar" name="Tab Bar" x="0" y="800" width="402" '
            f'height="74" visible="true" enabled="true">{tabs}</XCUIElementTypeTabBar>'
            "</XCUIElementTypeApplication></AppiumAUT>"
        )

    def execute_script(self, script: str, args: Optional[dict] = None):
        if script == "mobile: tap" and not self.alerts and (args or {}).get("y", 0) >= self._TAB_Y:
            self.stack = []
            self.screen = next(s for _, x, s in self._TABS if x <= args["x"] < x + 200)
            return None
        return super().execute_script(script, args)


_TAB_SCREENS = {
    "feeds": [("StaticText", "Your feeds", 60)],
    "search": [("StaticText", "Find a feed", 60), ("SearchField", "Feed name", 120)],
}


def test_a_tab_tap_an_alert_took_is_made_again(monkeypatch):
    # The same race on the tab bar: the alert takes the Search tab's tap. Recorded, the tab would
    # read as leading back to Feeds, and Search would never be mapped.
    session = FakeTabbedXCUITest()
    real = session.execute_script

    def prompt_before_the_search_tab(script, args=None):
        if script == "mobile: tap" and args["x"] > 200 and not session.answered and not session.alerts:
            session.alerts.append((_NOTIFY, _NOTIFY_BUTTONS))
        return real(script, args)

    monkeypatch.setattr(session, "execute_script", prompt_before_the_search_tab)

    result = AppCrawler(_driver(session, monkeypatch), _BID, max_steps=40, max_depth=6).crawl()

    assert session.taps_under_alert == 1 and session.answered == ["Allow"]
    search = [t for t in result.transitions if t[1].label == "Search"]
    assert search and all(t[0] != t[2] for t in search)
    assert len(result.screens) == 2


def test_a_tap_an_alert_takes_every_time_is_made_again_once(monkeypatch):
    # An alert before every tap: each control is tapped again once, then recorded as it went, and
    # the crawl ends.
    session = FakeXCUITest()
    real = session.execute_script

    def prompt_before_every_tap(script, args=None):
        if script == "mobile: tap" and not session.alerts:
            session.alerts.append((_NOTIFY, _NOTIFY_BUTTONS))
        return real(script, args)

    monkeypatch.setattr(session, "execute_script", prompt_before_every_tap)

    result = AppCrawler(_driver(session, monkeypatch), _BID, max_steps=40, max_depth=6).crawl()

    assert session.taps_under_alert == 4  # Settings and Add Feed, twice each
    assert {t[1].label for t in result.transitions} == {"Settings", "Add Feed"}


def test_an_alert_that_comes_up_mid_crawl_is_answered_and_no_tap_under_it_is_recorded(monkeypatch):
    session = FakeXCUITest()
    driver = _driver(session, monkeypatch)
    real_tap = session.execute_script

    def tap_then_prompt(script, args=None):
        out = real_tap(script, args)
        if script == "mobile: tap" and session.screen == "settings" and not session.answered:
            session.alerts.append((_NOTIFY, _NOTIFY_BUTTONS))  # opening Settings asks for notifications
        return out

    monkeypatch.setattr(session, "execute_script", tap_then_prompt)

    result = AppCrawler(driver, _BID, max_steps=40, max_depth=6).crawl()

    assert session.taps_under_alert == 0
    assert session.answered == ["Allow"]
    assert any(t[1].label == "Account" and t[0] != t[2] for t in result.transitions)


@pytest.mark.parametrize(
    "buttons,expected",
    [
        (["Don\u2019t Allow", "Allow"], "Allow"),
        (["OK"], "OK"),
        (["Not Now", "Settings"], None),
        (["Don't Allow"], None),
    ],
)
def test_the_alert_button_is_chosen_by_the_crawls_dialog_policy(buttons, expected):
    from framework.crawler.obstacles import safe_dialog_button

    assert safe_dialog_button(buttons) == expected


@pytest.mark.parametrize(
    "buttons,expected",
    [
        (_NOTIFY_BUTTONS, "Allow"),  # a permission: granted
        (_TRACKING_BUTTONS, "Ask App Not to Track"),  # consent: declined, never "Allow"
        (["Not Now", "Settings"], "Not Now"),  # a nag: dismissed
        (["Not Now", "Save Password"], "Not Now"),
        (["OK"], "OK"),
        (_NO_WAY_ON_BUTTONS, None),  # "Settings" leaves the app
        (["Don\u2019t Allow"], None),
    ],
)
def test_a_system_alert_is_answered_by_the_crawls_obstacle_policy(buttons, expected):
    from framework.crawler.obstacles import system_alert_button

    assert system_alert_button(buttons) == expected


# --- the kit's reports -------------------------------------------------------------------------


@pytest.fixture()
def _heuristic_only(monkeypatch):
    monkeypatch.setenv("MOBISCOUT_ML_AUTOTRAIN", "0")
    monkeypatch.setenv("MOBISCOUT_ML_MODEL", "/nonexistent.pkl")


def _kit_readme(result, tmp_path) -> str:
    from framework.crawler.pipeline import build_kit

    build_kit(result, {"package": _BID, "output": str(tmp_path), "targets": ["python_pytest"], "platform": "ios"})
    return (tmp_path / "README.md").read_text(encoding="utf-8")


def test_the_kit_says_which_alert_the_crawl_answered(monkeypatch, tmp_path, _heuristic_only):
    session = FakeXCUITest(alerts=[(_NOTIFY, _NOTIFY_BUTTONS)])
    result = AppCrawler(_driver(session, monkeypatch), _BID, max_steps=40, max_depth=6).crawl()

    readme = _kit_readme(result, tmp_path)

    assert "the crawl answered it: \u201cReader\u201d Would Like to Send You Notifications (tapped Allow)." in readme
    assert "fresh install shows it" not in readme  # the crawl did not establish that
    assert "autoClickAlertSelector" in readme  # Before you run: how the tests get past it


def test_the_kit_names_the_alert_that_stopped_the_crawl(monkeypatch, tmp_path, _heuristic_only):
    title = _NO_WAY_ON
    session = FakeXCUITest()
    real = session.execute_script

    def tap_then_prompt(script, args=None):
        out = real(script, args)
        if script == "mobile: tap" and session.screen == "settings":
            session.alerts = [(title, _NO_WAY_ON_BUTTONS)]  # it stays: the crawl may not answer it
        return out

    monkeypatch.setattr(session, "execute_script", tap_then_prompt)
    result = AppCrawler(_driver(session, monkeypatch), _BID, max_steps=40, max_depth=6).crawl()
    assert result.screens and session.taps_under_alert == 0

    readme = _kit_readme(result, tmp_path)

    assert f"the system alert **{title}** came up over it" in readme
    assert "explored everything" not in readme
