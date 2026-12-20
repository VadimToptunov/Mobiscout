"""AndroidAppiumDriver: capability building and the CrawlerDriver protocol,
exercised with an injected fake session (no Appium server / device needed)."""

import pytest

from framework.crawler.appium_android import (
    AndroidAppiumDriver,
    _build_client_config,
    build_uiautomator2_options,
)
from framework.crawler.errors import CrawlerDriverError


def test_client_config_exposes_direct_connection():
    # Appium-Python-Client 6.x reads client_config.direct_connection inside
    # webdriver.Remote; a base selenium ClientConfig lacks it and every
    # Android-over-Appium session raised AttributeError. The config we build must
    # carry that attribute (i.e. be Appium's own config when available), so a real
    # device / cloud-grid session opens instead of aborting on construction.
    cc = _build_client_config("http://127.0.0.1:4723")
    assert cc is not None
    assert hasattr(cc, "direct_connection")


def test_options_are_uiautomator2_android():
    caps = build_uiautomator2_options(
        "com.example.app",
        app_activity=".Main",
        udid="emulator-5554",
        extra_caps={"bstack:options": {"deviceName": "Pixel 8"}},
    ).to_capabilities()
    assert caps["platformName"].lower() == "android"
    assert caps["appium:automationName"].lower() == "uiautomator2"
    assert caps["appium:appPackage"] == "com.example.app"
    assert caps["appium:appActivity"] == ".Main"
    assert caps["appium:udid"] == "emulator-5554"
    assert caps["appium:noReset"] is True
    # extra caps are passed through verbatim (cloud grids etc.)
    assert caps["bstack:options"] == {"deviceName": "Pixel 8"}


class _ActiveElement:
    def __init__(self, calls):
        self._calls = calls

    def send_keys(self, text):
        self._calls.append(("send_keys", text))


class _SwitchTo:
    def __init__(self, calls):
        self.active_element = _ActiveElement(calls)


class _FakeSession:
    def __init__(self):
        self.calls = []
        self.page_source = "<hierarchy/>"
        self.current_package = "com.example.app"
        self.switch_to = _SwitchTo(self.calls)

    def update_settings(self, s):
        self.calls.append(("settings", s))

    def execute_script(self, name, args):
        self.calls.append(("script", name, args))

    def get_window_size(self):
        return {"width": 1080, "height": 1920}

    def back(self):
        self.calls.append(("back",))

    def quit(self):
        self.calls.append(("quit",))


def _driver():
    return AndroidAppiumDriver("com.example.app", settle=0, _session=_FakeSession())


def test_sets_idle_timeout_on_start():
    d = _driver()
    assert ("settings", {"waitForIdleTimeout": 100}) in d._driver.calls


def test_tap_uses_click_gesture():
    d = _driver()
    d.tap(10, 20)
    assert ("script", "mobile: clickGesture", {"x": 10, "y": 20}) in d._driver.calls


def test_back_and_page_source_and_package():
    d = _driver()
    d.back()
    assert ("back",) in d._driver.calls
    assert d.page_source() == "<hierarchy/>"
    assert d.current_package() == "com.example.app"


def test_quit_delegates():
    d = _driver()
    d.quit()
    assert ("quit",) in d._driver.calls


# --- The three methods the crawler relies on (previously missing, so the crawler's
# hasattr-guarded type_text/scroll/refresh silently no-op'd on Appium-Android). ---


def test_type_text_sends_keys_to_active_element():
    d = _driver()
    d.type_text("hello world")
    assert ("send_keys", "hello world") in d._driver.calls


def test_scroll_uses_scroll_gesture():
    d = _driver()
    d.scroll("down")
    scripts = [c for c in d._driver.calls if c[0] == "script" and c[1] == "mobile: scrollGesture"]
    assert scripts, "scroll must issue a mobile: scrollGesture"
    assert scripts[0][2]["direction"] == "down"


def test_refresh_rereads_page_source():
    d = _driver()
    assert d.refresh(wait=0) == "<hierarchy/>"


def test_crawler_required_methods_are_present():
    # The crawler calls these guarded by hasattr; before the fix they were absent,
    # so form-fill / scroll / async-await silently did nothing on Appium-Android.
    d = _driver()
    for name in ("type_text", "scroll", "refresh"):
        assert callable(getattr(d, name, None)), f"AndroidAppiumDriver.{name} is missing"


# --- Adaptive settle (replacing the blind fixed sleep) on pure-native sessions. ---


class _CountingSession(_FakeSession):
    """A fake session that counts native source dumps, so a test can prove the
    adaptive settle dumps once and the next page_source() reuses that frame."""

    def __init__(self):
        super().__init__()
        self.dumps = 0
        self._frame = "<hierarchy><node/></hierarchy>"

    @property  # type: ignore[override]
    def page_source(self):
        self.dumps += 1
        return self._frame

    @page_source.setter
    def page_source(self, value):
        self._frame = value


def _counting_driver():
    return AndroidAppiumDriver("com.example.app", settle=0, _session=_CountingSession())


def test_native_gesture_caches_dump_for_next_page_source():
    # A native tap settles by polling the dump, then the crawler's immediate next
    # page_source() must serve that settled frame — the screen is dumped once, not twice.
    d = _counting_driver()
    d.tap(5, 5)
    dumps_after_tap = d._driver.dumps
    assert dumps_after_tap >= 1  # settle actually read the UI (no blind sleep)
    src = d.page_source()
    assert src == "<hierarchy><node/></hierarchy>"
    assert d._driver.dumps == dumps_after_tap, "page_source re-dumped instead of serving the settle cache"


def test_webview_session_settle_does_not_native_dump():
    # Once a session has served web content, settling must keep the fixed wait:
    # native-dumping a WebView is the slow, wedge-prone path page_source avoids.
    d = _counting_driver()
    d._web_served = True
    d.tap(5, 5)
    assert d._driver.dumps == 0, "a WebView-capable session must not native-dump while settling"


def test_wedge_short_circuits_further_dumps():
    # Once wedged, the 40s bound must be paid once, not again on every later call.
    d = _counting_driver()
    d._wedged = True
    with pytest.raises(CrawlerDriverError):
        d._native_source()
    assert d._driver.dumps == 0, "a wedged session must fail instantly without another dump thread"


def test_hide_keyboard_reports_whether_the_keyboard_is_gone():
    # The hide call is best-effort (it raises with no keyboard up), so whether the IME
    # actually went away is checked afterwards rather than assumed.
    d = _driver()
    d._driver.hide_keyboard = lambda: None
    d._driver.is_keyboard_shown = lambda: True
    assert d.hide_keyboard() is False
    d._driver.is_keyboard_shown = lambda: False
    assert d.hide_keyboard() is True
