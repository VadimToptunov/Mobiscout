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

    def __init__(self, alerts: Optional[List[Tuple[str, List[str]]]] = None, app_alert: bool = False) -> None:
        self.alerts = list(alerts or [])
        self.app_alert = app_alert  # the app's own UIAlertController, which IS in the source
        self.screen = "feeds"
        self.stack: List[str] = []
        self.answered: List[str] = []
        self.taps_under_alert = 0
        self.switch_to = _SwitchTo(self)

    @property
    def page_source(self) -> str:
        body = "".join(_el(t, n, y) for t, n, y in _SCREENS[self.screen])
        if self.app_alert:
            body += (
                '<XCUIElementTypeAlert type="XCUIElementTypeAlert" name="Delete feed?" label="Delete feed?" '
                'x="40" y="300" width="300" height="160" visible="true" enabled="true">'
                + _el("Button", "Cancel", 400)
                + _el("Button", "Delete", 440)
                + "</XCUIElementTypeAlert>"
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
        driver = IOSCrawlerDriver(bundle_id=_BID)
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
    session = FakeXCUITest(alerts=[("Delete feed?", ["Cancel", "Delete"])], app_alert=True)
    driver = _driver(session, monkeypatch)

    source = driver.page_source()

    assert session.answered == []
    assert "Delete" in _labels(source)
    assert driver.system_alerts == []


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


def test_an_alert_the_crawl_may_not_answer_ends_it_with_nothing_tapped_under_it(monkeypatch):
    # No button the dialog policy allows ("Not Now" declines, "Settings" leaves the app): the
    # crawl must not tap under the alert, and must not call the app explored.
    title = "Sign in to Apple Account"
    session = FakeXCUITest(alerts=[(f"{title}\nEnter the password for your account.", ["Not Now", "Settings"])])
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

    assert "the crawl answered it: \u201cReader\u201d Would Like to Send You Notifications (tapped Allow)" in readme
    assert "autoClickAlertSelector" in readme  # Before you run: how the tests get past it


def test_the_kit_names_the_alert_that_stopped_the_crawl(monkeypatch, tmp_path, _heuristic_only):
    title = "Sign in to Apple Account"
    session = FakeXCUITest()
    real = session.execute_script

    def tap_then_prompt(script, args=None):
        out = real(script, args)
        if script == "mobile: tap" and session.screen == "settings":
            session.alerts = [(title, ["Not Now", "Settings"])]  # it stays: the crawl may not answer it
        return out

    monkeypatch.setattr(session, "execute_script", tap_then_prompt)
    result = AppCrawler(_driver(session, monkeypatch), _BID, max_steps=40, max_depth=6).crawl()
    assert result.screens and session.taps_under_alert == 0

    readme = _kit_readme(result, tmp_path)

    assert f"the system alert **{title}** came up over it" in readme
    assert "explored everything" not in readme
