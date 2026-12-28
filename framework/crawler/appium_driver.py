"""
Appium-backed CrawlerDriver — drives the crawler against a real iOS (or Android)
Appium session, so the same autonomous crawler that walks Android over adb can
walk an iOS app over the XCUITest driver.

The crawler only needs four things (the CrawlerDriver protocol): read the UI
tree, tap a point, go back, and name the foreground app. On iOS those map to:

    page_source()     -> driver.page_source          (XCUITest XML)
    tap(x, y)         -> mobile: tap
    back()            -> left-edge swipe (iOS has no system Back button)
    current_package() -> mobile: activeAppInfo -> bundleId

parse_screen() already understands the XCUITest XML this returns, so the rest of
the pipeline (inventory, IR, codegen) is unchanged.

A system (SpringBoard) alert — a permission prompt — is NOT in that XML: the source
holds only the app under it, so a crawl reading the source alone taps under the alert
and every tap does nothing. The alert API does see it, so in a crawl
(``answer_system_alerts``) every read checks it first and answers it with the crawl's
system-alert policy (see _answer_system_alerts).
"""

from __future__ import annotations

import time
import xml.etree.ElementTree as ET
from typing import List, Optional, Tuple, cast

from framework.crawler.errors import SystemAlertError
from framework.crawler.obstacles import system_alert_button
from framework.crawler.settle import settle_until_stable


class IOSCrawlerDriver:
    """iOS CrawlerDriver: owns an Appium XCUITest session end to end."""

    # Seconds after a tap within which another app it opened (a browser for a link) is in front:
    # the crawler looks at the foreground again then, so a hand-off is not taken for a transition.
    handoff_wait = 1.0

    def __init__(
        self,
        bundle_id: str,
        udid: Optional[str] = None,
        platform: str = "ios",
        platform_version: Optional[str] = None,
        device_name: str = "iPhone 17",
        server: str = "http://localhost:4723",
        settle: float = 0.4,
        process_args: Optional[List[str]] = None,
        answer_system_alerts: bool = False,
    ) -> None:
        # Imported lazily so the package works without Appium installed (adb-only
        # users never pay for it, and unit tests can stub the driver).
        from appium import webdriver
        from appium.options.ios import XCUITestOptions

        self.bundle_id = bundle_id
        self._process_args = list(process_args or [])
        self._settle_max = settle
        self._cache: Optional[Tuple[float, str]] = None  # (monotonic ts, source)
        self._web: Optional[dict] = None  # active WebView snapshot (Mode 2), or None
        self._web_served = False  # have we ever served web content (gates the launch-race readiness poll)
        # Whether a read answers a system alert over the app (see _answer_system_alerts). Only a
        # crawl asks for it: tapping an alert's button changes the device (it grants a permission),
        # and a read-only look at the screen (the IDE's UI tree) must not.
        self.answer_system_alerts = answer_system_alerts
        # Each system alert answered so far, as "<title> (tapped <button>)" (CrawlResult.system_alerts).
        self.system_alerts: List[str] = []
        # How many times a read has answered a system alert. An alert that came up after the
        # crawl's last read swallowed whatever it tapped next: the crawl compares this before and
        # after a tap, so that tap is made again rather than recorded as going nowhere.
        self.alerts_answered = 0

        options = XCUITestOptions()
        options.platform_name = "iOS"
        options.automation_name = "XCUITest"
        options.bundle_id = bundle_id
        options.device_name = device_name
        if udid:
            options.udid = udid
        if platform_version:
            options.platform_version = platform_version
        # Launch arguments passed to the app on start — how many apps reach a
        # testable state (skip onboarding/auth, deep-link a screen, enable a test
        # mode). Without them the crawl is stuck on a gate.
        # A booted simulator is reused instead of shutting it down each run.
        options.set_capability("noReset", True)
        if process_args:
            options.set_capability("processArguments", {"args": list(process_args)})
            # processArguments only apply to a FRESH launch. With shouldTerminateApp
            # False (the reuse default), Appium attaches to an already-running app
            # and silently ignores the args — so a crawl with -SkipAuth/-DeepLink
            # stays stuck on the gate. Force a relaunch when args are supplied.
            options.set_capability("forceAppLaunch", True)
            options.set_capability("shouldTerminateApp", True)
        else:
            options.set_capability("shouldTerminateApp", False)
        # Don't block session creation waiting for the app to go quiescent — a
        # live-updating app (streaming prices) never does, so this otherwise
        # stalls every launch to its timeout.
        options.set_capability("waitForQuiescence", False)
        # WebView "Mode 2": let XCUITest surface an inspectable WKWebView as a
        # WEBVIEW_* context so the crawler can walk the DOM. The context probe is
        # only run on screens whose native tree actually contains a WebView (see
        # page_source), so this connect timeout is paid there, never on a native
        # screen. A small bound keeps that probe cheap.
        options.set_capability("webviewConnectTimeout", 2000)
        options.set_capability("ensureWebviewsHavePages", True)

        self._driver = webdriver.Remote(server, options=options)
        self._tune_for_speed()

    def _tune_for_speed(self) -> None:
        """Push WDA into its fast path. The dominant iOS cost is that XCUITest
        waits for the app to be *idle* before every command and returns a verbose,
        full-depth element snapshot — brutal on a live-updating app. These settings
        stop the idle wait, bound the snapshot, and compact the response, cutting
        per-step latency dramatically. Best-effort: an older server simply ignores
        keys it doesn't know."""
        try:
            self._driver.update_settings(
                {
                    "waitForIdleTimeout": 0,  # #1 win: never wait for "idle" (never happens on live apps)
                    "animationCoolOffTimeout": 0,
                    "shouldUseCompactResponses": True,  # smaller WDA payloads
                    "snapshotMaxDepth": 40,  # bound deep trees (ChaosBank screens are ~100+ elements)
                    "customSnapshotTimeout": 5,  # fail fast instead of hanging on a snapshot
                    "maxTypingFrequency": 60,  # type faster
                }
            )
        except Exception:
            pass

    def page_source(self) -> str:
        native = self._answer_system_alerts(self._native_source())

        # WebView Mode 2: only when the native tree actually hosts a WebView do we
        # pay the context-switch probe and serve its DOM as uiautomator XML (so the
        # crawler walks the web content). Gating on the native marker keeps the
        # probe off every pure-native screen — the contexts call is not free.
        if "XCUIElementTypeWebView" in native:
            from framework.crawler import webview

            snap = webview.web_snapshot(self._driver, ready_polls=0 if self._web_served else 3)
            if snap:
                self._web = snap
                self._web_served = True
                return cast(str, snap["xml"])
        self._web = None
        return native

    def _native_source(self) -> str:
        """Native WDA source (cheap on iOS) — from the settle cache when fresh."""
        if self._cache and (time.monotonic() - self._cache[0]) < 1.0:
            native = self._cache[1]
            self._cache = None
            return native
        source: str = self._driver.page_source
        return source

    # Alerts answered in a row before a read gives up waiting for the app (a location prompt
    # followed by a notifications one is two).
    _MAX_ALERTS = 3

    def _answer_system_alerts(self, native: str) -> str:
        """``native``, or — when a system alert was over the app — the source read after answering
        it. The alert is answered with the button the crawl's policy picks (obstacles.
        system_alert_button: decline tracking, grant a permission, dismiss a prompt with "Not
        Now") and recorded in ``system_alerts``. Raises SystemAlertError when the policy allows
        none of its buttons: a tap from here would land on the alert, not the app.

        The app's own alert or action sheet is left alone: it is in the source, so the crawl maps
        it like any screen and its tap guard keeps it off a "Delete" button.

        Does nothing unless ``answer_system_alerts``: a read outside a crawl changes nothing."""
        if not self.answer_system_alerts:
            return native
        for _ in range(self._MAX_ALERTS):
            alert = self._system_alert()
            if alert is None or self._app_shows_alert(native):
                return native
            title, buttons = alert
            button = system_alert_button(buttons)
            if button is None:
                raise SystemAlertError(title, buttons)
            try:
                self._driver.execute_script("mobile: alert", {"action": "accept", "buttonLabel": button})
            except Exception:
                continue  # gone by itself, or the tap did not take: the next look says which
            self.alerts_answered += 1
            note = f"{title} (tapped {button})"
            if note not in self.system_alerts:
                self.system_alerts.append(note)
            self._cache = None  # read before the alert went away
            self._settle_wait()
            native = self._native_source()
        # Still one up after as many answers as the crawl gives: never hand back a screen to tap
        # under it.
        alert = self._system_alert()
        if alert is not None and not self._app_shows_alert(native):
            raise SystemAlertError(*alert)
        return native

    def _system_alert(self) -> Optional[Tuple[str, List[str]]]:
        """The alert over the screen — its title (first line) and button labels — or None when
        there is none. One alert-API call when there is none; the buttons are asked for only when
        there is."""
        try:
            text = str(self._driver.switch_to.alert.text or "")
        except Exception:
            return None  # NoAlertPresentException: nothing over the app
        try:
            buttons = self._driver.execute_script("mobile: alert", {"action": "getButtons"})
        except Exception:
            return None  # gone between the two calls
        title = text.strip().splitlines()[0] if text.strip() else "(untitled)"
        return title, [str(b) for b in buttons or []]

    # The element types of the app's own alerts and action sheets. WebDriverAgent's alert API
    # reports both as "the alert" (XCUIApplication+FBAlert fb_alertElement looks for an Alert or a
    # Sheet), so a "..." menu or a "Mark all as read?" confirmation (UIAlertController
    # .actionSheet, SwiftUI confirmationDialog) reads as one there.
    _APP_ALERT_TYPES = ("Alert", "Sheet")

    def _app_shows_alert(self, native: str) -> bool:
        """Whether the app under test's own tree holds an alert or an action sheet, which the alert
        API reports too. That one is the app's: the crawl maps it like any screen, and its blocklist
        and money guards decide what to tap on it. A system alert lives in SpringBoard, not in the
        app's tree."""
        try:
            root = ET.fromstring(native)
        except ET.ParseError:
            return False
        for app in root.iter():
            kind = app.get("type") or app.tag
            if not kind.endswith("Application") or app.get("bundleId", self.bundle_id) != self.bundle_id:
                continue
            if any((node.get("type") or node.tag).endswith(self._APP_ALERT_TYPES) for node in app.iter()):
                return True
        return False

    def _remember(self, source: str) -> None:
        self._cache = (time.monotonic(), source)

    def _settle_wait(self) -> None:
        # max_wait is deliberately below the iOS source-dump latency (~0.6s): a
        # single dump already exceeds it, so settle confirms the new screen with
        # ONE dump instead of two — halving per-gesture cost, which dominates the
        # crawl. On a fast-dump backend (adb, ~50ms) the same cap still fits two
        # dumps, so it keeps its full two-snapshot stability check there. A rare
        # mid-animation frame is recovered by _read_content_screen / _await_content.
        settle_until_stable(lambda: self._driver.page_source, self._remember, max_wait=self._settle_max)

    def window_size(self) -> dict:
        """Logical screen size in points. `mobile: tap` takes points, while a
        `simctl … screenshot` is in native pixels (3× on iPhone) — the caller needs
        this to map a pixel coordinate from the mirror back into tap points."""
        return self._driver.get_window_size()

    def tap(self, x: int, y: int) -> None:
        # In a WebView, resolve the tap to the DOM element and click it there.
        from framework.crawler import webview

        if self._web:
            if webview.click_web(self._driver, self._web, x, y):
                self._settle_wait()
            # A web screen's coordinates are CSS/viewport pixels, not device points
            # (see build_web_screen), so falling through to a native coordinate tap
            # here would hit an arbitrary device pixel — possibly a control the
            # crawl-safety blocklist deliberately skipped. Do nothing instead: the
            # crawler sees no navigation and moves on.
            return
        self._driver.execute_script("mobile: tap", {"x": x, "y": y})
        self._settle_wait()

    def type_text(self, text: str) -> None:
        # In a WebView, type into the focused DOM input (real key events).
        from framework.crawler import webview

        if self._web and webview.type_web(self._driver, self._web, text):
            self._settle_wait()
            return
        # Type into the field the previous tap focused (waypoint form-filling).
        try:
            self._driver.switch_to.active_element.send_keys(text)
        except Exception:
            pass
        self._settle_wait()

    def clear_field(self) -> None:
        # Clear the focused field so a re-fill replaces rather than appends. In a
        # WebView clear the focused DOM input; otherwise clear the active element.
        from framework.crawler import webview

        if self._web and webview.clear_web(self._driver, self._web):
            self._settle_wait()
            return
        try:
            self._driver.switch_to.active_element.clear()
        except Exception:
            pass
        self._settle_wait()

    def is_keyboard_shown(self) -> bool:
        """Whether a software keyboard is up. Asks XCUITest; if that call fails, looks
        for the keyboard element in the source instead."""
        try:
            return bool(self._driver.is_keyboard_shown())
        except Exception:
            try:
                return "XCUIElementTypeKeyboard" in self._driver.page_source
            except Exception:
                return False

    def hide_keyboard(self) -> bool:
        """Dismiss the keyboard after form-filling so it doesn't cover the control the
        crawler taps next — submit sits under the keyboard on most forms, and the tab
        bar always does. Returns whether the keyboard is gone.

        `mobile: hideKeyboard` taps a Return/Done key, and a number pad has none: it
        returns without error and the pad stays up. So the result is checked, and the
        other standard dismissals are tried in turn: the keyboard toolbar's Done, then
        a tap on the navigation bar's title area (a non-input area)."""
        try:
            self._driver.hide_keyboard()
        except Exception:
            pass
        self._settle_wait()
        for dismiss in (self._tap_keyboard_done, self._tap_title_area):
            if not self.is_keyboard_shown():
                return True
            try:
                dismiss()
            except Exception:
                pass  # no such control on this screen
            self._settle_wait()
        return not self.is_keyboard_shown()

    def _tap_keyboard_done(self) -> None:
        # Only a toolbar's Done (the keyboard accessory bar): a navigation bar's Done
        # commits or closes the screen.
        from appium.webdriver.common.appiumby import AppiumBy

        chain = '**/XCUIElementTypeToolbar/**/XCUIElementTypeButton[`name == "Done"`]'
        self._driver.find_element(AppiumBy.IOS_CLASS_CHAIN, chain).click()

    def _tap_title_area(self) -> None:
        # The middle of the navigation bar is its title; its buttons sit at the edges.
        from appium.webdriver.common.appiumby import AppiumBy

        rect = self._driver.find_element(AppiumBy.IOS_CLASS_CHAIN, "**/XCUIElementTypeNavigationBar").rect
        x, y = int(rect["x"] + rect["width"] / 2), int(rect["y"] + rect["height"] / 2)
        self._driver.execute_script("mobile: tap", {"x": x, "y": y})

    def back(self) -> None:
        # iOS has no hardware Back; the near-universal gesture is an edge swipe
        # from the left. dragFromToForDuration works on the simulator too.
        try:
            size = self._driver.get_window_size()
            y = size["height"] // 2
            self._driver.execute_script(
                "mobile: dragFromToForDuration",
                {"fromX": 2, "fromY": y, "toX": size["width"] // 2, "toY": y, "duration": 0.3},
            )
        except Exception:
            pass
        self._settle_wait()

    def scroll(self, direction: str = "down") -> None:
        # Reveal off-screen content. Prefer XCUITest's native `mobile: scroll`
        # (reliably scrolls the first scrollable view); fall back to a manual drag
        # for cases it can't resolve a scrollable. A screen that already fits on
        # one page simply doesn't move — harmless.
        try:
            self._driver.execute_script("mobile: scroll", {"direction": direction})
        except Exception:
            try:
                size = self._driver.get_window_size()
                x, y = size["width"] // 2, size["height"] // 2
                if direction in ("right", "left"):  # a pager's next / previous page
                    near, far = int(size["width"] * 0.85), int(size["width"] * 0.15)
                    from_x, to_x = (near, far) if direction == "right" else (far, near)
                    drag = {"fromX": from_x, "fromY": y, "toX": to_x, "toY": y, "duration": 0.4}
                else:
                    lo, hi = int(size["height"] * 0.75), int(size["height"] * 0.25)
                    from_y, to_y = (lo, hi) if direction == "down" else (hi, lo)
                    drag = {"fromX": x, "fromY": from_y, "toX": x, "toY": to_y, "duration": 0.4}
                self._driver.execute_script("mobile: dragFromToForDuration", drag)
            except Exception:
                pass
        self._settle_wait()

    def refresh(self, wait: float = 0.35) -> str:
        # A second, longer look for screens whose content loads asynchronously
        # (SwiftUI `.task` / `onAppear` fetches). Those settle "stable but empty"
        # on the first read; waiting a beat and re-reading catches the real content.
        time.sleep(wait)
        self._cache = None
        return self._answer_system_alerts(self._driver.page_source)

    def current_package(self) -> str:
        try:
            info = self._driver.execute_script("mobile: activeAppInfo")
            return info.get("bundleId", "") if isinstance(info, dict) else ""
        except Exception:
            return ""

    def launch(self, package: Optional[str] = None, tries: int = 8) -> bool:
        """Bring the app to the foreground and wait until it's actually there.

        Mirrors the adb driver so the crawler's recovery can re-launch a drifted or
        backgrounded iOS app (Back can't). Activates the app (launching it if not
        running), falling back to ``mobile: launchApp``, then polls activeAppInfo.
        """
        bundle = package or self.bundle_id
        try:
            self._driver.activate_app(bundle)
        except Exception:
            try:
                self._driver.execute_script("mobile: launchApp", {"bundleId": bundle})
            except Exception:
                pass
        for _ in range(tries):
            if self.current_package() == bundle:
                self._settle_wait()
                return True
            time.sleep(0.3)  # let a launch animation / splash settle
        return self.current_package() == bundle

    def restart_app(self) -> bool:
        """Terminate the app under test and launch it again with the crawl's launch args.

        The crawler's cold launch on iOS: the crawl starts with it, gets back to its start screen
        with it, and uses it to get rid of a keyboard that nothing dismisses over the tab bar.
        Returns whether the app came back to the foreground."""
        try:
            self._driver.execute_script("mobile: terminateApp", {"bundleId": self.bundle_id})
        except Exception:
            pass  # not running: the launch below starts it either way
        try:
            self._driver.execute_script(
                "mobile: launchApp", {"bundleId": self.bundle_id, "arguments": list(self._process_args)}
            )
        except Exception:
            return False
        self._cache = None  # the cached source is from before the restart
        return self.launch()

    def open_url(self, uri: str, package: Optional[str] = None, tries: int = 6) -> bool:
        """Open a deeplink URI in the app under test so a seed crawl starts on the
        target screen (mobile: deepLink routes it straight to the bundle).

        Returns whether the app under test actually came to the foreground, like the
        adb/Android drivers — the caller skips a seed on False. A URI the app doesn't
        claim (an https link it has no association for) opens Safari while the command
        still succeeds, so reporting True there would crawl a seed off-app.
        """
        try:
            self._driver.execute_script("mobile: deepLink", {"url": uri, "bundleId": self.bundle_id})
        except Exception:
            try:
                self._driver.get(uri)
            except Exception:
                return False
        self._settle_wait()
        bundle = package or self.bundle_id
        for _ in range(tries):
            if self.current_package() == bundle:
                return True
            time.sleep(0.3)
        return self.current_package() == bundle

    def quit(self) -> None:
        try:
            self._driver.quit()
        except Exception:
            pass
