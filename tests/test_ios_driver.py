"""IOSCrawlerDriver drives an Appium XCUITest session. The session needs a
simulator, so these mock it and pin the *wire calls* each gesture makes — a tap
that lands on the wrong pixel, a Back swiped from the wrong edge or a scroll that
goes the wrong way all fail silently on a device, and only show up as a crawl
that maps nothing."""

from unittest import mock

import pytest

from framework.crawler import IOSCrawlerDriver, webview

_BID = "com.example.app"
_SIZE = {"width": 390, "height": 844}


@pytest.fixture()
def driver(monkeypatch):
    """A driver over a mocked Appium session, with settling stubbed out (it polls
    page_source and only adds latency here)."""
    with mock.patch("appium.webdriver.Remote") as remote:
        d = IOSCrawlerDriver(bundle_id=_BID)
    d._driver = remote.return_value
    d._driver.get_window_size.return_value = _SIZE
    monkeypatch.setattr(d, "_settle_wait", lambda: None)
    return d


def _scripts(driver):
    """(script, args) for every execute_script the driver issued."""
    return [(c.args[0], c.args[1] if len(c.args) > 1 else None) for c in driver._driver.execute_script.call_args_list]


def test_tap_issues_a_mobile_tap_at_the_point(driver):
    driver.tap(10, 20)
    assert _scripts(driver) == [("mobile: tap", {"x": 10, "y": 20})]


def test_tap_in_a_webview_clicks_the_dom_element(driver, monkeypatch):
    clicked = []
    monkeypatch.setattr(webview, "click_web", lambda drv, web, x, y: clicked.append((x, y)) or True)
    driver._web = {"xml": "<hierarchy/>"}

    driver.tap(10, 20)
    assert clicked == [(10, 20)]
    assert _scripts(driver) == []  # the DOM click replaces the native tap


def test_tap_in_a_webview_never_falls_through_to_a_native_tap(driver, monkeypatch):
    # Web coordinates are CSS/viewport pixels, not device points: a fallthrough taps
    # an arbitrary device pixel — possibly a control the blocklist deliberately skipped.
    monkeypatch.setattr(webview, "click_web", lambda drv, web, x, y: False)
    driver._web = {"xml": "<hierarchy/>"}

    driver.tap(10, 20)
    assert _scripts(driver) == []


def test_back_drags_from_the_left_edge(driver):
    # iOS Back is the left-edge swipe. Starting from the right edge is the
    # forward/Control-Centre side and never pops the screen.
    driver.back()
    ((script, args),) = _scripts(driver)
    assert script == "mobile: dragFromToForDuration"
    assert args["fromX"] == 2 and args["toX"] > args["fromX"]
    assert args["fromY"] == args["toY"] == _SIZE["height"] // 2


@pytest.mark.parametrize("direction", ["down", "up"])
def test_scroll_asks_xcuitest_for_the_requested_direction(driver, direction):
    driver.scroll(direction)
    assert _scripts(driver) == [("mobile: scroll", {"direction": direction})]


@pytest.mark.parametrize("direction,downwards", [("down", True), ("up", False)])
def test_scroll_drag_fallback_swipes_the_right_way(driver, direction, downwards):
    # When XCUITest can't resolve a scrollable it falls back to a drag; inverting it
    # means below-the-fold content is never revealed while the crawl looks healthy.
    def exec_script(script, *args):
        if script == "mobile: scroll":
            raise RuntimeError("no scrollable view")
        return None

    driver._driver.execute_script.side_effect = exec_script
    driver.scroll(direction)

    script, args = _scripts(driver)[-1]
    assert script == "mobile: dragFromToForDuration"
    assert (args["fromY"] > args["toY"]) is downwards


def test_type_text_types_into_the_focused_element(driver):
    driver.type_text("hunter2")
    driver._driver.switch_to.active_element.send_keys.assert_called_once_with("hunter2")


def test_clear_field_clears_the_focused_element(driver):
    # A re-fill must replace, not append — otherwise the negative probe's value and
    # the positive one end up concatenated and neither branch is really exercised.
    driver.clear_field()
    driver._driver.switch_to.active_element.clear.assert_called_once_with()
    driver._driver.switch_to.active_element.send_keys.assert_not_called()


def test_hide_keyboard_reports_the_keyboard_gone(driver):
    driver._driver.is_keyboard_shown.return_value = False
    assert driver.hide_keyboard() is True
    driver._driver.hide_keyboard.assert_called_once_with()
    driver._driver.find_element.assert_not_called()  # no other dismissal needed


def test_hide_keyboard_taps_the_toolbar_done_when_a_number_pad_stays_up(driver):
    # A number pad has no Return key: `mobile: hideKeyboard` returns without error and
    # leaves it up. The keyboard toolbar's Done is the next standard dismissal.
    driver._driver.is_keyboard_shown.side_effect = [True, False]
    assert driver.hide_keyboard() is True
    chain = driver._driver.find_element.call_args.args[1]
    assert "XCUIElementTypeToolbar" in chain and "Done" in chain
    driver._driver.find_element.return_value.click.assert_called_once_with()


def test_hide_keyboard_then_taps_the_navigation_bar_title(driver):
    driver._driver.is_keyboard_shown.side_effect = [True, True, False]
    bar = mock.Mock(rect={"x": 0, "y": 50, "width": 390, "height": 44})
    driver._driver.find_element.side_effect = [Exception("no toolbar Done"), bar]
    assert driver.hide_keyboard() is True
    assert ("mobile: tap", {"x": 195, "y": 72}) in _scripts(driver)


def test_hide_keyboard_reports_a_keyboard_it_cannot_dismiss(driver):
    # Seen live: the call returned, the number pad stayed up over the tab bar, and the
    # crawler tapped the bar under it. The failure must reach the caller.
    driver._driver.is_keyboard_shown.return_value = True
    driver._driver.find_element.side_effect = Exception("no such control")
    assert driver.hide_keyboard() is False


def test_is_keyboard_shown_falls_back_to_the_source(driver):
    driver._driver.is_keyboard_shown.side_effect = Exception("unsupported")
    driver._driver.page_source = '<XCUIElementTypeKeyboard type="XCUIElementTypeKeyboard"/>'
    assert driver.is_keyboard_shown() is True


def test_restart_app_relaunches_with_the_crawl_launch_args(monkeypatch):
    # The app must come back the way the crawl started it (-SkipAuth and the like), or a
    # restart lands on the gate the launch args were there to skip.
    with mock.patch("appium.webdriver.Remote") as remote:
        d = IOSCrawlerDriver(bundle_id=_BID, process_args=["-StartUnlocked", "1"])
    d._driver = remote.return_value
    monkeypatch.setattr(d, "_settle_wait", lambda: None)
    d._driver.execute_script.side_effect = lambda name, *a: (
        {"bundleId": _BID} if name == "mobile: activeAppInfo" else None
    )
    assert d.restart_app() is True
    scripts = [s for s in _scripts(d) if s[0] != "mobile: activeAppInfo"]
    assert scripts[-2:] == [
        ("mobile: terminateApp", {"bundleId": _BID}),
        ("mobile: launchApp", {"bundleId": _BID, "arguments": ["-StartUnlocked", "1"]}),
    ]
