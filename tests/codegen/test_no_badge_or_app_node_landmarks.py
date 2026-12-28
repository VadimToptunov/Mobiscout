"""A build badge names no screen and checks nothing; the app node proves no arrival (Ф-15, Ф-13).

Live gate (ChaosBank, 2026-12-20). iOS: the build badge ("sandbox · 1.0 · clean") sits above
every tab's heading but was on 4 of the crawl's 9 screens, too few to count as chrome, so it
named Home and the three Markets states (``Sandbox10Clean*Page``, "Then I see sandbox · 1.0 ·
clean"); a tap that stayed on its screen asserted ``has_chaos_bank()`` — the application node,
on screen whatever happens. Android: every Compose tappable (the bell, the accounts, the quick
actions) classified as generic, so the badge — a clickable TextView, a "button" — was the Home
test's only check, and the page got a ``tap_sandbox_1_0_clean()``.

The fixtures are the two gate crawls' own inventories (tests/fixtures/gate_2026_12_20).
"""

import json
import re
from pathlib import Path

import pytest

from framework.codegen.framework_model import build_framework_model
from framework.codegen.ir import ActionType
from framework.crawler.app_crawler import CrawlElement, CrawlResult, CrawlScreen
from framework.crawler.models import Transition
from framework.crawler.page_kit import target_files
from framework.crawler.to_codegen import build_test_model

_FIXTURES = Path(__file__).parent.parent / "fixtures" / "gate_2026_12_20"
_ACTIONS = {"tap", "enter", "back"}
_POM_TARGETS = ("python_pytest", "java_cucumber", "csharp_nunit")


@pytest.fixture(autouse=True)
def _heuristic_only(monkeypatch):
    monkeypatch.setenv("MOBISCOUT_ML_AUTOTRAIN", "0")
    monkeypatch.setenv("MOBISCOUT_ML_MODEL", "/nonexistent.pkl")


def _gate(name):
    """A gate crawl replayed from its kit's inventory: its screens, in crawl order, and its taps."""
    data = json.loads((_FIXTURES / f"chaosbank_{name}.json").read_text(encoding="utf-8"))
    app, platform = data["app_package"], data["platform"]
    package = app if platform == "android" else ""
    result = CrawlResult()
    for screen in data["screens"]:
        elements = [
            CrawlElement(rid, text, desc, cls, bool(clk), tuple(b), package=package, scrollable=bool(sc))
            for cls, rid, text, desc, clk, sc, b in screen["elements"]
        ]
        fp = screen["fingerprint"]
        result.screens[fp] = CrawlScreen(fp, elements, platform=platform, toolkit=screen["toolkit"])
    fps = list(result.screens)
    for src, index, dst in data["transitions"]:
        result.transitions.append(Transition(fps[src], result.screens[fps[src]].elements[index], fps[dst]))
    return result, app


def _models(name):
    result, app = _gate(name)
    model = build_test_model(result, app)
    return result, app, model, build_framework_model(result, model, app)


def _tests_text(result, app, model):
    """Every POM target's tests, features and step definitions — not its page objects, which
    locate the badge and the app node (harmless until something checks or taps them)."""
    out = []
    for target in _POM_TARGETS:
        files, _ = target_files(target, result, model, app, True)
        out += [text for path, text in files.items() if "page" not in path.lower()]
    return "\n".join(out)


def _checked(fm):
    """(page, element label) of every check the scenarios make on an element."""
    return [
        (sc.name, c.page, fm.page(c.page).element(c.element).label)
        for sc in fm.scenarios
        for c in sc.calls
        if c.op not in _ACTIONS and c.element is not None
    ]


# --- iOS gate: the badge on 4 of 9 screens --------------------------------------------------------


def test_ios_pages_are_named_by_their_headings_not_the_build_badge():
    _, _, _, fm = _models("ios")
    names = [p.name for p in fm.pages]
    assert not any("sandbox" in n.lower() for n in names), names
    assert names[0] == "Home"
    # Watchlist, Stocks and Crypto are segments of one Markets screen (screen_union): one page.
    assert [n for n in names if n.startswith("Markets")] == ["Markets"]
    # The detail each ticker row opens is headed by its ticker (the record): one Asset page, named
    # by its root id (asset.root), whichever row opened it — and recognised by that root.
    assert not {"AAPL", "NVDA", "BTC"} & set(names), names
    assert [n for n in names if n.startswith("Asset")] == ["Asset"]
    assert fm.page("Asset").identity == "asset_root"
    assert {p.title for p in fm.pages} >= {"Home", "Markets", "Asset", "Notifications", "Exchange"}


def test_ios_kit_neither_checks_nor_taps_the_badge_or_the_app_node():
    result, app, model, fm = _models("ios")
    for scenario, page, label in _checked(fm):
        assert "sandbox" not in label and label != "ChaosBank", (scenario, page, label)
    for case in model.cases:
        for step in case.steps:
            if step.selector is not None:
                values = {s.value for s in [step.selector, *step.selector.fallbacks]}
                assert not any("sandbox" in v or "build.badge" in v for v in values), (case.name, values)
                if step.action is ActionType.ASSERT:
                    assert "ChaosBank" not in values, (case.name, values)
    text = _tests_text(result, app, model)
    squashed = re.sub(r"[^a-z0-9]", "", text.lower())
    for word in ("sandbox", "buildbadge", "haschaosbank", "seechaosbank"):
        assert word not in squashed, word
    assert "I see ChaosBank" not in text


def test_ios_badge_is_no_page_identity():
    _, _, _, fm = _models("ios")
    for page in fm.pages:
        if page.identity is not None:
            label = page.element(page.identity).label
            assert "sandbox" not in label and label != "ChaosBank", (page.name, label)


# --- Android gate: Compose tappables, the badge the only "button" ----------------------------------


def test_android_home_checks_its_real_controls_not_the_badge():
    _, _, _, fm = _models("android")
    home = fm.pages[0]
    assert home.name == "Home"
    state = next(sc for sc in fm.scenarios if sc.name == "home_screen_shows_expected_controls")
    checked = {fm.page(c.page).element(c.element).label for c in state.calls if c.op == "has"}
    assert {
        "home.notificationsBell",
        "home.account",  # the accounts: one list, not EUR and USD apart
        "home.quickAction.transfer",
        "home.quickAction.exchange",
    } <= checked, checked
    assert not any("sandbox" in label or "badge" in label for label in checked), checked


def test_android_badge_gets_no_tap_method_no_step_and_no_check():
    result, app, model, fm = _models("android")
    assert not any("sandbox" in e.label for p in fm.pages for e in p.elements)  # build metadata, no locator
    for target in _POM_TARGETS:
        files, _ = target_files(target, result, model, app, True)
        squashed = re.sub(r"[^a-z0-9]", "", "\n".join(files.values()).lower())
        assert "tapsandbox" not in squashed, target
    assert "sandbox" not in re.sub(r"[^a-z0-9]", "", _tests_text(result, app, model).lower())


def test_real_controls_keep_their_tap_methods():
    _, _, _, fm = _models("android")
    taps = {e.label for e in fm.pages[0].elements if e.role == "tap"}
    assert {"home.notificationsBell", "home.quickAction.card", "home.seeAllActivity"} <= taps, taps


# --- the rules on a minimal crawl ---------------------------------------------------------------


_APP = "com.x"


def _el(rid="", text="", clk=False, bounds=(40, 300, 1040, 400), cls="android.view.View"):
    return CrawlElement(rid, text, "", cls, clk, bounds, package=_APP)


def _badge():
    return _el("build.badge", "sandbox · 1.0 · clean", True, (700, 100, 1040, 160), "android.widget.TextView")


def _two_screens(badge_opens_debug: bool):
    """Home and Settings, the badge on both; with ``badge_opens_debug`` the crawl tapped the badge
    and it opened a debug menu, so it is a control there."""
    home = CrawlScreen(
        "home",
        [
            _badge(),
            _el(text="Home", bounds=(40, 100, 400, 160), cls="android.widget.TextView"),
            _el("home.settings", clk=True),
        ],
    )
    settings = CrawlScreen(
        "settings",
        [_badge(), _el(text="Settings", bounds=(40, 100, 400, 160), cls="android.widget.TextView")],
    )
    result = CrawlResult(screens={"home": home, "settings": settings})
    result.transitions = [Transition("home", _el("home.settings", clk=True), "settings")]
    if badge_opens_debug:
        debug = CrawlScreen(
            "debug", [_el(text="Debug menu", bounds=(40, 100, 400, 160), cls="android.widget.TextView")]
        )
        result.screens["debug"] = debug
        result.transitions.append(Transition("home", _badge(), "debug"))
    return result


@pytest.mark.parametrize("opens", [False, True])
def test_a_badge_on_two_screens_names_neither(opens):
    result = _two_screens(opens)
    model = build_test_model(result, _APP)
    fm = build_framework_model(result, model, _APP)
    assert [p.name for p in fm.pages][:2] == ["Home", "Settings"]
    files, _ = target_files("python_pytest", result, model, _APP, True)
    # Build metadata, never a locator nor a tap — not even when a tap on it opened a debug menu
    # (the debug menu's own test is skipped, saying why).
    pages = "\n".join(text for path, text in files.items() if path.startswith("pages/"))
    assert "sandbox" not in pages and "build.badge" not in pages
    assert "tap_sandbox" not in "\n".join(files.values())


def test_a_tap_that_stays_on_its_screen_never_checks_the_app_node():
    # Ф-13: an iOS tap that stayed on Markets (a segment) was "proven" by the application node.
    def screen(title, *extra):
        return [
            CrawlElement("ChaosBank", "", "ChaosBank", "Application", False, (0, 0, 402, 874)),
            CrawlElement("", "", "", "Window", False, (0, 0, 402, 874)),
            CrawlElement(title, title, title, "StaticText", False, (16, 119, 145, 161)),
            *extra,
        ]

    segment = CrawlElement("markets.segment.stocks", "", "Stocks", "Button", True, (143, 192, 259, 227))
    open_markets = CrawlElement("home.markets", "", "Open markets", "Button", True, (16, 300, 386, 340))
    home = CrawlScreen("home", screen("Home", open_markets), platform="ios")
    markets = CrawlScreen("markets", screen("Markets", segment), platform="ios")
    result = CrawlResult(screens={"home": home, "markets": markets})
    result.transitions = [Transition("home", open_markets, "markets"), Transition("markets", segment, "markets")]
    model = build_test_model(result, "")
    fm = build_framework_model(result, model, "")
    for case in model.cases:
        for step in case.steps:
            if step.action is ActionType.ASSERT and step.selector is not None:
                assert "ChaosBank" not in {s.value for s in [step.selector, *step.selector.fallbacks]}, case.name
    for scenario, page, label in _checked(fm):
        assert label != "ChaosBank", (scenario, page)
    assert all(p.identity is None or p.element(p.identity).label != "ChaosBank" for p in fm.pages)
    # Markets is still proven by its own heading, not skipped for want of a landmark.
    markets_page = fm.page("Markets")
    assert markets_page.element(markets_page.identity).label == "Markets"


def _opened_from_home(rows):
    """Home, whose History button opens a screen titled "List" holding ``rows``."""
    button = _el("home.history", "History", True, cls="android.widget.Button")
    home = CrawlScreen("home", [_el(text="Home", bounds=(40, 100, 400, 160), cls="android.widget.TextView"), button])
    title = _el(text="List", bounds=(40, 100, 400, 160), cls="android.widget.TextView")
    result = CrawlResult(screens={"home": home, "list": CrawlScreen("list", [title, *rows])})
    result.transitions = [Transition("home", button, "list")]
    return result


def _list_checks(rows):
    result = _opened_from_home(rows)
    fm = build_framework_model(result, build_test_model(result, _APP), _APP)
    return {label for _, page, label in _checked(fm) if page == "List"}


def _row(rid, y, child_text, cls="android.view.View"):
    return [
        _el(rid, "", True, (0, y, 1080, y + 140), cls),
        _el(text=child_text, bounds=(40, y + 10, 600, y + 70), cls="android.widget.TextView"),
    ]


def test_compose_tappables_never_push_a_real_button_out_of_the_cap():
    # Nine tagged settings rows above a real "Log out" Button: the rows only fill what the
    # Button leaves of the cap.
    rows = [part for i, n in enumerate("abcdefghi") for part in _row(f"settings.{n}", 200 + i * 150, n.upper())]
    logout = _el("settings.logout", "Log out", True, (40, 1700, 1040, 1800), "android.widget.Button")
    assert "Log out" in _list_checks([*rows, logout])


@pytest.mark.parametrize(
    "rows",
    [
        # Compose rows tagged with a record key: a check pins one account's transactions.
        [
            part
            for i, t in enumerate(("8f3a2c91", "1b77de02", "c0ffee11"))
            for part in _row(f"txn_{t}", 300 + i * 150, "M")
        ],
        # Native rows sharing one id: a check on "the row" fails on an empty list.
        [part for i in range(5) for part in _row("com.x:id/row", 400 + i * 150, "M", "android.widget.LinearLayout")],
    ],
    ids=["record_keyed_tags", "shared_row_id"],
)
def test_data_rows_get_no_check(rows):
    checked = _list_checks(rows)
    assert not any("txn" in label or "row" in label for label in checked), checked
