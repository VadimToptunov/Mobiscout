"""A self-contained pytest conftest that lets a *generated* Appium kit run with no device.

Copied into a temp dir next to an emitted kit; on import (conftest loads before any test
is collected) it replaces `appium` / `selenium` in ``sys.modules`` with fakes backed by a
screen state-machine loaded from ``$MOBISCOUT_FAKE_APP`` (a JSON model). The kit then runs
through real pytest — find_element/click/send_keys/is_displayed all resolve against the
model — so "the generated tests pass" becomes an executed claim, not a `py_compile` guess.

The model is derived from the CrawlResult independently of the emitter, so a codegen bug
(asserting an element on a screen the flow never reached, e.g. a missing auth/scroll step)
surfaces as a real NoSuchElementException failure.

Time is virtual: a wait that times out moves ``time.monotonic()`` on by its whole timeout, so a
kit's deadlines meet the time its waits would really take while the run stays instant.

Model JSON: {"start": int, "screens": [[[by, value], ...], ...],
             "transitions": [[from_idx, by, value, to_idx], ...],
             "reveals": [[screen_idx, by, value], ...],  # revealed only after a scroll
             "crashes": [[screen_idx, by, value], ...],  # tapping it kills the app
             "back_works": bool,  # false: Back does nothing (a broken back stack)
             "stale_once": [[by, value(, action)], ...],  # a re-rendering element: the first
                                                # action on it in a session (or the first
                                                # `action`: click, send_keys, clear,
                                                # is_displayed, is_enabled, text) fails stale; a
                                                # re-find works. Each one fired is logged to
                                                # $MOBISCOUT_FAKE_APP.stale.log
             "session_killers": [[screen_idx, by, value], ...],  # tapping it kills the SESSION
                                                                # (an Appium/driver crash): every
                                                                # command fails until a new one opens
             "launch": {"caps": {name: value}, "script": "mobile: ...", "params": {key: value}},
             "gate": screen_idx}  # an app that needs launch arguments: it opens on `gate` unless
                                  # the session's capabilities hold `caps` ("appium:" optional) and
                                  # each relaunch (of a stopped app) is `script` with `params`;
                                  # activate_app is a relaunch without them. Every relaunch is
                                  # logged to $MOBISCOUT_FAKE_APP.launch.log as {"how", "ok"}
             "startup": {"seconds": float, "busy": [by, value], "transient": float},
                                  # an app slow to start: for `seconds` after each start only
                                  # `busy` (its loading indicator) is on screen. For the first
                                  # `transient` seconds every lookup fails as UiAutomator2 does
                                  # while the accessibility tree is not up ("root
                                  # AccessibilityNodeInfo"). A kit's "anything of the app"
                                  # XPath (its launch wait) finds whatever screen is up.
             "swipes": [[screen_idx, direction, screen_idx], ...],  # a swipe (mobile: swipeGesture
                                  # or mobile: swipe) with the finger moving `direction` there
                                  # leads to that screen (a pager's next page)
             "asks_permission": bool}  # the app asks for a runtime permission each time it starts
                                  # (Android 13+ POST_NOTIFICATIONS) and, unless it was granted
                                  # before that start, the system's dialog covers it: nothing of the
                                  # app is found. The dialog belongs to the system, so stopping the
                                  # app does not take it down, nor does a grant made while it is up
                                  # (whether Android takes it down then is not established: the
                                  # fake assumes it does not). The permission starts revoked (a
                                  # fresh install, or `pm clear`); a session with noReset off
                                  # clears the app first and grants only with
                                  # autoGrantPermissions; `mobile: clearApp` revokes it, and
                                  # `mobile: changePermissions` grants it.
"""

import json
import os
import re
import sys
import time
import types

_real_monotonic = time.monotonic
_waited = [0.0]  # virtual seconds the kit's timed-out waits have taken


def _monotonic():
    return _real_monotonic() + _waited[0]


time.monotonic = _monotonic


# The XPath a kit waits on after a (re)launch for anything of its app on screen: the app's first frame.
_READY = re.compile(r"//\*\[@package=|//XCUIElementTypeWindow//\*\[string-length")


# --- exceptions -------------------------------------------------------------
class NoSuchElementException(Exception):
    pass


class TimeoutException(Exception):
    pass


class WebDriverException(Exception):
    """Selenium's base driver error. The kit catches it to ride out a transient
    "Timed out waiting for the root AccessibilityNodeInfo" from an animating screen, so
    the stub has to expose it or the emitted module won't even import."""

    pass


class StaleElementReferenceException(WebDriverException):
    """The screen re-rendered between finding an element and acting on it."""

    pass


# --- AppiumBy (real wire strings, so model keys match the kit's find_element) ---
class AppiumBy:
    ID = "id"
    ACCESSIBILITY_ID = "accessibility id"
    XPATH = "xpath"
    CLASS_NAME = "class name"
    NAME = "name"
    ANDROID_UIAUTOMATOR = "-android uiautomator"
    IOS_PREDICATE = "-ios predicate string"
    IOS_CLASS_CHAIN = "-ios class chain"


class _Options:
    """Accepts every `options.x = y` and `set_capability` the generated setup makes, and keeps
    the capabilities set, for the session request (see ``_remote``)."""

    def __setattr__(self, k, v):
        object.__setattr__(self, k, v)

    def set_capability(self, k, v):
        self.__dict__.setdefault("capabilities", {})[k] = v


class _Element:
    def __init__(self, driver, by, value):
        self._driver, self._by, self._value = driver, by, value
        self.id = f"{by}:{value}"

    def click(self):
        self._driver._check()
        self._driver._go_stale(self._by, self._value, "click")
        self._driver._apply_transition(self._by, self._value)

    def send_keys(self, *args, **_k):
        self._driver._go_stale(self._by, self._value, "send_keys")
        self._driver._typed[(self._by, self._value)] = str(args[0]) if args else ""

    def clear(self):
        self._driver._go_stale(self._by, self._value, "clear")

    def is_displayed(self):
        self._driver._go_stale(self._by, self._value, "is_displayed")
        return True

    def is_enabled(self):
        self._driver._go_stale(self._by, self._value, "is_enabled")
        return True

    @property
    def text(self):
        self._driver._go_stale(self._by, self._value, "text")
        return ""


class _Driver:
    def __init__(self, model, caps=None):
        self._screens = [{tuple(loc) for loc in scr} for scr in model.get("screens", [])]
        self._transitions = {(t[0], t[1], t[2]): t[3] for t in model.get("transitions", [])}
        self._reveals = {}
        for r in model.get("reveals", []):
            self._reveals.setdefault(r[0], set()).add((r[1], r[2]))
        self._crashes = {(c[0], c[1], c[2]) for c in model.get("crashes", [])}
        self._killers = {(k[0], k[1], k[2]) for k in model.get("session_killers", [])}
        self._dead = False
        self._running = True
        self._history = []  # screens a transition left, for back()
        self._back_works = model.get("back_works", True)
        self._start = model.get("start", 0)
        self._revealed = set()  # (screen, by, value) unlocked by a scroll
        self._typed = {}  # (by, value) -> text, to model input validation
        self._stale_once = [tuple(entry) for entry in model.get("stale_once", [])]
        self._launch = model.get("launch")
        self._gate = model.get("gate")
        self.current = self._start
        given = {k.replace("appium:", "", 1): v for k, v in (caps or {}).items()}
        if self._launch:
            if any(given.get(k.replace("appium:", "", 1)) != v for k, v in self._launch["caps"].items()):
                self.current = self._gate
        self._startup = model.get("startup") or {}
        self._ready_at = self._shaky_until = 0.0  # virtual time the app is up / answers lookups
        self._swipes = {(w[0], w[1]): w[2] for w in model.get("swipes", [])}
        self._asks = model.get("asks_permission", False)
        self._dialog = False  # the system's permission dialog is over the app
        # noReset off: the driver clears the app's data first, and grants only with autoGrantPermissions.
        self._granted = given.get("noReset") is not True and bool(given.get("autoGrantPermissions"))
        # The session starts the app unless autoLaunch is off.
        self._running = given.get("autoLaunch", True) is not False
        if self._running:
            self._started()

    def _started(self):
        """The app has just started: it asks for its permission, and unless that was granted
        before, the system's dialog comes up over it. A slow one ("startup") loads first."""
        if self._asks and not self._granted:
            self._dialog = True
        self._ready_at = _monotonic() + self._startup.get("seconds", 0)
        self._shaky_until = _monotonic() + self._startup.get("transient", 0)

    def _lookup(self):
        """A lookup while the app's accessibility tree is not up fails as UiAutomator2's does."""
        self._check()
        if self._running and _monotonic() < self._shaky_until:
            raise WebDriverException("Timed out after 10000ms waiting for the root AccessibilityNodeInfo")

    def _relaunch(self, how, ok):
        """Start the stopped app: where it opens depends on whether it got its launch arguments."""
        with open(os.environ["MOBISCOUT_FAKE_APP"] + ".launch.log", "a", encoding="utf-8") as log:
            log.write(json.dumps({"how": how, "ok": ok}) + "\n")
        self._running = True
        self._started()
        self._history = []
        self.current = self._start if ok else self._gate
        self._revealed.clear()
        self._typed.clear()

    # navigation
    def _valid_input(self):
        """Model a validating form: a submit only advances when what was typed is
        plausible. Enough for negative-case tests (invalid input must stay on the form)
        to diverge from positive journeys without a full form spec."""
        for (_by, value), text in self._typed.items():
            v = str(value).lower()
            if ("email" in v or "mail" in v) and "@" not in text:
                return False
            if "password" in v and len(text) < 4:
                return False
            if "otp" in v and not (text.isdigit() and len(text) == 6):
                return False  # a one-time code is 6 digits
        return True

    def _check(self):
        if self._dead:
            raise WebDriverException("invalid session id: the session is gone")

    def _go_stale(self, by, value, action):
        """The first action (of that kind) on a re-rendering element finds the reference expired."""
        for entry in self._stale_once:
            if entry[:2] == (by, value) and entry[2:] in ((), (action,)):
                self._stale_once.remove(entry)
                with open(os.environ["MOBISCOUT_FAKE_APP"] + ".stale.log", "a", encoding="utf-8") as log:
                    log.write(f"{action} {by}={value}\n")
                raise StaleElementReferenceException(f"{by}={value} has expired from the internal cache")

    def _apply_transition(self, by, value):
        if (self.current, by, value) in self._killers:
            self._dead = True
            return
        if (self.current, by, value) in self._crashes:
            self._running = False
            return
        nxt = self._transitions.get((self.current, by, value))
        if nxt is not None and self._valid_input():
            self._history.append(self.current)
            self.current = nxt
            self._typed.clear()

    def _present(self, by, value):
        if not self._running or self._dialog:
            return False
        if _monotonic() < self._ready_at:  # still loading: its indicator is all there is
            return [by, value] == self._startup.get("busy")
        if by == "xpath" and _READY.match(str(value)):  # a kit's "anything of the app on screen"
            return bool(self._screens[self.current])
        if (by, value) in self._screens[self.current]:
            return True
        return (self.current, by, value) in self._revealed

    # webdriver surface used by generated kits
    def query_app_state(self, *_a, **_k):
        self._check()
        return 4 if self._running else 1  # running in the foreground / not running

    def terminate_app(self, *_a, **_k):
        self._check()
        self._running = False

    def activate_app(self, *_a, **_k):
        self._check()
        if self._launch:
            if not self._running:  # a running app just comes to the front
                self._relaunch("activateApp", False)
            return
        if not self._running:
            self._started()
        self._running = True
        self._history = []
        self.current = self._start
        self._revealed.clear()
        self._typed.clear()

    def find_element(self, by, value):
        self._lookup()
        if self._present(by, value):
            return _Element(self, by, value)
        if self._dialog:
            raise NoSuchElementException(f"{by}={value}: a permission dialog covers the app")
        raise NoSuchElementException(f"{by}={value} not on screen {self.current}")

    def find_elements(self, by, value):
        self._lookup()
        return [_Element(self, by, value)] if self._present(by, value) else []

    def execute_script(self, name, *args):
        if name == "mobile: changePermissions":
            self._granted = True  # what is already on screen stays (see "asks_permission")
            return None
        if self._asks and name == "mobile: clearApp":
            self._granted = False  # pm clear revokes the app's runtime permissions too
            if not self._launch:
                self._running = False
        if (
            self._asks
            and not self._launch
            and name in ("mobile: launchApp", "mobile: startActivity", "mobile: activateApp")
        ):
            if not self._running:
                self._running = True
                self._started()
            return None
        if self._launch and name in ("mobile: clearApp", "mobile: terminateApp"):
            self._running = False
        if self._launch and name in ("mobile: launchApp", "mobile: startActivity", "mobile: activateApp"):
            params = args[0] if args else {}
            if not self._running:  # a running app ignores launch arguments: it comes to the front
                wanted = self._launch["params"] if name == self._launch["script"] else None
                self._relaunch(name, wanted is not None and all(params.get(k) == v for k, v in wanted.items()))
            return None
        if name in ("mobile: swipeGesture", "mobile: swipe"):
            nxt = self._swipes.get((self.current, (args[0] if args else {}).get("direction")))
            if nxt is not None:
                self._history.append(self.current)
                self.current = nxt
            return None
        # A scroll reveals this screen's below-the-fold elements.
        if "scroll" in str(name).lower():
            for loc in self._reveals.get(self.current, ()):
                self._revealed.add((self.current, loc[0], loc[1]))
        return None

    def press_keycode(self, *_a, **_k):
        pass

    def back(self):
        if self._back_works and self._history:
            self.current = self._history.pop()
            self._typed.clear()

    def get_window_size(self):
        return {"width": 1080, "height": 1920}

    def quit(self):
        pass


class _WebDriverWait:
    def __init__(self, driver, timeout=0, poll_frequency=0.5, *_a, **_k):
        self._driver = driver
        self._timeout = float(timeout)
        self._poll = float(poll_frequency) or 0.5  # Selenium's own default

    def until(self, method, message=""):
        # Polls like Selenium's: the condition, then a poll's sleep — on the virtual clock, so a
        # condition that acts after some seconds in the wait (a scroll) gets its chance.
        last, deadline = None, _monotonic() + self._timeout
        while True:
            try:
                value = method(self._driver)
                if value:
                    return value
            except NoSuchElementException as exc:
                last = exc
            _waited[0] += self._poll
            if _monotonic() > deadline:
                raise TimeoutException(message or (str(last) if last else "condition not met"))


def _install(model):
    driver_holder = {"model": model}

    def _remote(*_a, options=None, **_k):
        # $MOBISCOUT_FAKE_CAPS: append each session request's capabilities there (a JSON line).
        if os.environ.get("MOBISCOUT_FAKE_CAPS"):
            with open(os.environ["MOBISCOUT_FAKE_CAPS"], "a", encoding="utf-8") as f:
                f.write(json.dumps(getattr(options, "capabilities", {})) + "\n")
        return _Driver(driver_holder["model"], getattr(options, "capabilities", {}))

    appium = types.ModuleType("appium")
    appium_webdriver = types.ModuleType("appium.webdriver")
    appium_webdriver.Remote = _remote
    appium.webdriver = appium_webdriver
    common = types.ModuleType("appium.webdriver.common")
    appiumby = types.ModuleType("appium.webdriver.common.appiumby")
    appiumby.AppiumBy = AppiumBy
    opts_android = types.ModuleType("appium.options.android")
    opts_android.UiAutomator2Options = _Options
    opts_ios = types.ModuleType("appium.options.ios")
    opts_ios.XCUITestOptions = _Options

    sel = types.ModuleType("selenium")
    sel_common = types.ModuleType("selenium.common")
    sel_exc = types.ModuleType("selenium.common.exceptions")
    sel_exc.NoSuchElementException = NoSuchElementException
    sel_exc.TimeoutException = TimeoutException
    sel_exc.WebDriverException = WebDriverException
    sel_exc.StaleElementReferenceException = StaleElementReferenceException
    sel_wd = types.ModuleType("selenium.webdriver")
    sel_support = types.ModuleType("selenium.webdriver.support")
    sel_ui = types.ModuleType("selenium.webdriver.support.ui")
    sel_ui.WebDriverWait = _WebDriverWait

    for name, mod in {
        "appium": appium,
        "appium.webdriver": appium_webdriver,
        "appium.webdriver.common": common,
        "appium.webdriver.common.appiumby": appiumby,
        "appium.options": types.ModuleType("appium.options"),
        "appium.options.android": opts_android,
        "appium.options.ios": opts_ios,
        "selenium": sel,
        "selenium.common": sel_common,
        "selenium.common.exceptions": sel_exc,
        "selenium.webdriver": sel_wd,
        "selenium.webdriver.support": sel_support,
        "selenium.webdriver.support.ui": sel_ui,
    }.items():
        sys.modules[name] = mod


with open(os.environ["MOBISCOUT_FAKE_APP"], encoding="utf-8") as _f:
    _install(json.load(_f))
