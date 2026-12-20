"""A dump the device failed to give is not a screen of the app.

When the device stalls (system_server restarting under load, UiAutomation timing out), a dump
comes back with a null root, an empty tree, or only the status bar and other system UI while
the app is still in front. The live Android gate crawl of ChaosBank recorded such a dump as
"Screen 2" (native, 0 elements): five taps went there, the graph, README and coverage.md
showed it, and invariants.md reported it as a dead end with no way back. Now the crawl reads
it again, and if the device still gives nothing of the app, the tap is an unreadable_screen
line in the "not reached" ledger: no screen, no transition, no invariant about it."""

import json

import pytest

from framework.crawler.app_crawler import AppCrawler
from framework.crawler.errors import CrawlerDriverError
from framework.crawler.parse import parse_screen
from framework.crawler.pipeline import build_kit

APP = "com.vadimtoptunov.chaosbank_android"


@pytest.fixture(autouse=True)
def _heuristic_only(monkeypatch):
    monkeypatch.setenv("MOBISCOUT_ML_AUTOTRAIN", "0")
    monkeypatch.setenv("MOBISCOUT_ML_MODEL", "/nonexistent.pkl")


def _node(rid, bounds, text="", clickable=True, cls="android.view.View", package=APP):
    x1, y1, x2, y2 = bounds
    return (
        f'<node class="{cls}" package="{package}" resource-id="{rid}" text="{text}" content-desc="" '
        f'clickable="{"true" if clickable else "false"}" bounds="[{x1},{y1}][{x2},{y2}]"/>'
    )


def _screen(*nodes):
    return '<hierarchy rotation="0">' + "".join(nodes) + "</hierarchy>"


# What a stalled device hands back: no root at all, or only system UI over the app.
NULL_ROOT = '<hierarchy rotation="0"/>'
SYSTEM_UI_ONLY = _screen(
    _node("com.android.systemui:id/status_bar", (0, 0, 1080, 63), clickable=False, package="com.android.systemui"),
    _node(
        "com.android.systemui:id/clock",
        (40, 10, 140, 53),
        "14:13",
        False,
        "android.widget.TextView",
        "com.android.systemui",
    ),
)

# The ChaosBank Home the gate crawl reached, with the five controls it tapped into the stall.
_GATE_CONTROLS = (
    "home.notificationsBell",
    "home.currencySegment.EUR",
    "home.currencySegment.USD",
    "home.currencySegment.GBP",
    "home.account.EUR",
)
GATE_HOME = _screen(
    _node("", (0, 0, 1080, 2400), clickable=False, cls="androidx.compose.ui.platform.ComposeView"),
    _node("home.title", (0, 80, 1080, 160), "Home", clickable=False, cls="android.widget.TextView"),
    # Distinct shapes (a bell icon, segment buttons, an account card), as on the real Home.
    *(_node(rid, (0, 200 + 150 * i, 200 + 100 * i, 300 + 150 * i)) for i, rid in enumerate(_GATE_CONTROLS)),
    _node("home.account.USD", (0, 1100, 1080, 1300)),
)


class _StallingDevice:
    """The gate crawl's device: Home reads fine, then every tap stalls it — each dump after a
    tap is only system UI, re-reads included — and after the fifth tap the dump times out."""

    def __init__(self):
        self.taps, self.stalled = 0, False

    def current_package(self):
        return APP

    def page_source(self):
        if self.taps > len(_GATE_CONTROLS):
            raise CrawlerDriverError("adb command timed out after 3 attempt(s): exec-out uiautomator dump /dev/tty")
        return SYSTEM_UI_ONLY if self.stalled else GATE_HOME

    def refresh(self, wait=1.0):
        return SYSTEM_UI_ONLY if self.stalled else GATE_HOME

    def back(self):
        pass

    def tap(self, x, y):
        self.taps += 1
        self.stalled = True


def test_the_gate_android_stall_is_one_screen_and_ledger_lines_not_a_phantom_screen_2(tmp_path):
    result = AppCrawler(_StallingDevice(), APP, max_steps=80).crawl()

    home = parse_screen(GATE_HOME).fingerprint
    assert list(result.screens) == [home]
    assert result.transitions == []
    unreadable = [g for g in result.not_explored if g.reason == "unreadable_screen"]
    assert len(unreadable) == len(_GATE_CONTROLS)
    assert all(g.where == {home: 1} for g in unreadable)
    reasons = {g.reason for g in result.not_explored}
    assert reasons == {"unreadable_screen", "device_error"}, "no empty_screen line for a screen that is not there"
    assert result.stop_reason == "device_error"

    summary = build_kit(result, {"package": APP, "output": str(tmp_path), "targets": ["python_pytest"]})
    assert summary["screens"] == 1 and summary["transitions"] == 0
    graph = json.loads((tmp_path / "graph.json").read_text(encoding="utf-8"))
    assert [n["fingerprint"] for n in graph["nodes"]] == [home] and graph["edges"] == []
    invariants = (tmp_path / "invariants.md").read_text(encoding="utf-8")
    assert "dead_ends" not in invariants and "no_return_path" not in invariants
    readme = (tmp_path / "README.md").read_text(encoding="utf-8")
    assert "Screen 2" not in readme
    assert "opens a screen the device returned nothing for" in readme
    coverage = (tmp_path / "coverage.md").read_text(encoding="utf-8")
    assert "#2" not in coverage
    lines = json.loads((tmp_path / "coverage.json").read_text(encoding="utf-8"))["not_explored"]
    assert [line["reason"] for line in lines].count("unreadable_screen") == len(_GATE_CONTROLS)


_HOME = _screen(
    _node("home.title", (0, 0, 900, 80), "Home", clickable=False, cls="android.widget.TextView"),
    _node("home.details", (0, 100, 300, 200), "Details"),
    _node("home.settings", (0, 300, 300, 400), "Settings"),
)
_DETAILS = _screen(_node("details.title", (0, 0, 900, 80), "Details", clickable=False, cls="android.widget.TextView"))
_SETTINGS = _screen(
    _node("settings.title", (0, 0, 900, 80), "Settings", clickable=False, cls="android.widget.TextView")
)


class _OneBadDump:
    """Home -> Details, Home -> Settings; the first dump after opening Details is ``bad``, and the
    device answers normally on the re-read."""

    def __init__(self, bad):
        self.cur, self.nav, self.bad, self.pending_bad = "home", [], bad, False

    def current_package(self):
        return APP

    def page_source(self):
        if self.pending_bad:
            self.pending_bad = False
            return self.bad
        return {"home": _HOME, "details": _DETAILS, "settings": _SETTINGS}[self.cur]

    def refresh(self, wait=1.0):
        return self.page_source()

    def back(self):
        if self.nav:
            self.cur = self.nav.pop()

    def tap(self, x, y):
        if self.cur == "home" and y in (150, 350):
            self.nav.append("home")
            self.cur = "details" if y == 150 else "settings"
            self.pending_bad = self.cur == "details"


@pytest.mark.parametrize("bad", [NULL_ROOT, SYSTEM_UI_ONLY], ids=["null_root", "system_ui_only"])
def test_one_failed_dump_mid_crawl_is_read_again_and_the_crawl_carries_on(bad):
    driver = _OneBadDump(bad)
    result = AppCrawler(driver, APP, max_steps=40).crawl()

    fps = {parse_screen(xml).fingerprint for xml in (_HOME, _DETAILS, _SETTINGS)}
    assert set(result.screens) == fps
    assert {(t[0], t[2]) for t in result.transitions} == {
        (parse_screen(_HOME).fingerprint, parse_screen(_DETAILS).fingerprint),
        (parse_screen(_HOME).fingerprint, parse_screen(_SETTINGS).fingerprint),
    }
    assert result.not_explored == []
    assert result.stop_reason == "explored"


# Android's BiometricPrompt: a SystemUI window over the app's still-resumed activity. The dump
# of the active window holds only com.android.systemui nodes, yet the device answered — it is
# a gate, and a configured biometric waypoint must still see it and pass it.
_SUI = "com.android.systemui"
_VAULT_HOME = _screen(
    _node("home.title", (0, 0, 900, 80), "Home", clickable=False, cls="android.widget.TextView"),
    _node("home.vault", (0, 100, 300, 200), "Open vault", cls="android.widget.Button"),
)
_BIOMETRIC_PROMPT = _screen(
    _node("", (0, 1200, 1080, 2400), clickable=False, cls="android.widget.FrameLayout", package=_SUI),
    _node(f"{_SUI}:id/title", (100, 1300, 980, 1380), "Unlock vault", False, "android.widget.TextView", _SUI),
    _node(
        f"{_SUI}:id/indicator",
        (100, 1400, 980, 1460),
        "Touch the fingerprint sensor",
        False,
        "android.widget.TextView",
        _SUI,
    ),
    _node(f"{_SUI}:id/button_negative", (100, 2200, 400, 2300), "Cancel", True, "android.widget.Button", _SUI),
)
_VAULT = _screen(
    _node("vault.title", (0, 0, 900, 80), "Vault", clickable=False, cls="android.widget.TextView"),
    _node("vault.balance", (0, 100, 900, 200), "1,000", clickable=False, cls="android.widget.TextView"),
)


class _BiometricGatedDevice:
    """Home -> 'Open vault' shows the system BiometricPrompt; a fingerprint opens the Vault."""

    def __init__(self):
        self.cur, self.nav = "home", []

    def current_package(self):
        return APP

    def page_source(self):
        return {"home": _VAULT_HOME, "prompt": _BIOMETRIC_PROMPT, "vault": _VAULT}[self.cur]

    def refresh(self, wait=1.0):
        return self.page_source()

    def back(self):
        if self.cur == "prompt":
            self.cur = "home"
        elif self.nav:
            self.cur = self.nav.pop()

    def tap(self, x, y):
        if self.cur == "home" and 100 <= y <= 200:
            self.nav.append("home")
            self.cur = "prompt"
        elif self.cur == "prompt" and y >= 2200:
            self.cur = "home"
            self.nav.pop()

    def execute_script(self, script, args=None):
        if script == "mobile: fingerprint" and self.cur == "prompt":
            self.cur = "vault"


def test_a_system_biometric_prompt_a_waypoint_matches_is_a_gate_not_a_stall():
    from framework.crawler.waypoints import Waypoint

    biometric = Waypoint(when={"text_contains": "fingerprint"}, action="biometric", data={"platform": "android"})
    result = AppCrawler(_BiometricGatedDevice(), APP, max_steps=30, waypoints=[biometric]).crawl()

    assert parse_screen(_VAULT).fingerprint in result.screens, "the screen behind the biometric gate is reached"
    assert [w.action for w in result.auth_sequence] == ["biometric"]
    assert "unreadable_screen" not in {g.reason for g in result.not_explored}
