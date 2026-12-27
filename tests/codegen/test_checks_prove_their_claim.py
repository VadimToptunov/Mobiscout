"""Every generated check proves what it claims (the 2026-12-20 ChaosBank gates).

- iOS: ``HomePage.has_home`` / ``CardPage.has_card`` / ``PortfolioPage.has_portfolio`` used the
  accessibility id the TAB BUTTON on every screen also has (3-4 matches live); Android's
  ``Then I see Home`` matched the bottom-tab label. Fallbacks keyed on values ("3": the bell
  and its badge; "€17,379.28") checked whatever showed that value.
- java_cucumber put "Tapping X opens Transactions" scenarios under a Background that reached
  Transactions through EUR, so the tap in the title was never made.
- iOS: a SwiftUI Toggle's inner switch was located by XPath on @label/@name "0"/"1" — its
  VALUE — and matched nothing; names came from values too (``e_3``, ``e_2000``, ``e_0``).
- One locator under several names (``home``/``home_2``/``home_3``, two ``text("＋")``).

The fixtures are shaped like the gate crawls: the iOS tab app (a tab bar on every screen, a nav
bar and a heading named like the tab) and the Android Compose app (testTags, a bottom bar whose
labels repeat the headings, pushed screens keeping Home beneath them).
"""

import re

import pytest

from framework.codegen.bdd_model import _arrival_paths, _split, build_bdd_model
from framework.codegen.framework_model import build_framework_model
from framework.crawler.app_crawler import CrawlElement, CrawlResult, CrawlScreen
from framework.crawler.locator_check import resolve
from framework.crawler.models import Transition
from framework.crawler.page_kit import target_files
from framework.crawler.to_codegen import _chrome, _owned, build_test_model, persistent_chrome
from tests.codegen.test_kit_execution import _emit_pom_kit, _fake_app, _run_pytest

_BDD_TARGETS = (
    "java_cucumber",
    "kotlin_cucumber",
    "csharp_reqnroll",
    "python_behave",
    "python_pytest_bdd",
    "js_cucumber",
)
_POM_TARGETS = ("python_pytest", "java_testng", "kotlin_appium", "csharp_nunit", "js_webdriverio", *_BDD_TARGETS)
_CHECKS = ("has", "lacks", "text_is", "is_enabled")


@pytest.fixture(autouse=True)
def _heuristic_only(monkeypatch):
    monkeypatch.setenv("MOBISCOUT_ML_AUTOTRAIN", "0")
    monkeypatch.setenv("MOBISCOUT_ML_MODEL", "/nonexistent.pkl")


# --- iOS: the ChaosBank tab app ----------------------------------------------------------------

IOS_APP = "com.x"  # the package the device-free kit runner drives
_TABS = ("Home", "Markets", "Portfolio", "Card")


def _x(cls, ident="", label="", value="", clk=False, bounds=(16, 200, 386, 240)):
    """An XCUITest node as parse reads it: name -> resource_id, label -> content_desc, value -> text."""
    return CrawlElement(ident, value, label, cls, clk, bounds, package=IOS_APP)


def _tab_bar(selected):
    """The tab bar every tab shows; the selected tab's button carries the value "1"."""
    bar = [_x("TabBar", "Tab Bar", "Tab Bar", bounds=(0, 790, 402, 874))]
    for i, tab in enumerate(_TABS):
        value = "1" if tab == selected else ""
        bar.append(_x("Button", tab, tab, value, clk=True, bounds=(25 + 95 * i, 795, 115 + 95 * i, 849)))
    return bar


def _ios_screen(title, root, *content):
    """A tab root: its nav bar and large heading both named like its tab, its content, the tab bar."""
    return CrawlScreen(
        title.lower(),
        [
            _x("Other", root, bounds=(0, 0, 402, 790)),
            _x("NavigationBar", title, bounds=(0, 62, 402, 168)),
            _x("StaticText", title, title, title, bounds=(16, 119, 111, 161)),
            *content,
            *_tab_bar(title),
        ],
        platform="ios",
    )


def _ios_tabs() -> CrawlResult:
    home = _ios_screen(
        "Home",
        "home.root",
        _x("Button", "home.notificationsBell", "3", clk=True, bounds=(335, 188, 383, 208)),
        _x("StaticText", "home.notificationsBadge", "3", "3", bounds=(370, 186, 384, 200)),
        _x("StaticText", "home.totalBalance", "€17,379.28", "€17,379.28", bounds=(16, 260, 300, 300)),
        _x("Button", "home.quickAction.transfer", "Transfer", clk=True, bounds=(16, 320, 100, 380)),
    )
    portfolio = _ios_screen(
        "Portfolio",
        "portfolio.root",
        _x("StaticText", "portfolio.totalValue", "$41,210.00", "$41,210.00", bounds=(16, 260, 300, 300)),
    )
    card = _ios_screen(
        "Card",
        "card.root",
        # A SwiftUI Toggle: the identified, labelled row and the bare UISwitch inside it.
        _x("Switch", "card.freezeToggle", "Freeze card", "0", clk=True, bounds=(16, 300, 386, 340)),
        _x("Switch", value="0", clk=True, bounds=(320, 305, 371, 336)),
        _x("Switch", "card.onlinePaymentsToggle", "Online payments", "1", clk=True, bounds=(16, 350, 386, 390)),
        _x("Switch", value="1", clk=True, bounds=(320, 355, 371, 386)),
        _x("TextField", "card.limitField", value="2000", clk=True, bounds=(300, 410, 380, 440)),
    )
    result = CrawlResult(screens={"home": home, "portfolio": portfolio, "card": card})
    for name in ("portfolio", "card"):
        tab = next(e for e in home.elements if e.class_name == "Button" and e.resource_id == name.capitalize())
        result.transitions.append(Transition("home", tab, name))
    return result


# --- Android: the ChaosBank Compose app --------------------------------------------------------

AND_APP = "com.x"


def _a(rid="", text="", clk=False, bounds=(40, 300, 1040, 400), cls="android.view.View"):
    return CrawlElement(rid, text, "", cls, clk, bounds, package=AND_APP)


def _tagged(rid, label, bounds):
    """A Compose tappable: a clickable View with a testTag, its label on a child TextView."""
    x1, y1, x2, y2 = bounds
    return [
        _a(rid, clk=True, bounds=bounds),
        _a(text=label, bounds=(x1 + 5, y1 + 5, x2 - 5, y2 - 5), cls="android.widget.TextView"),
    ]


def _beneath():
    """Home's root as it stays in the tree beneath a pushed route."""
    return [
        _a("android:id/content", bounds=(0, 0, 1080, 2220), cls="android.widget.FrameLayout"),
        _a("home.root", bounds=(0, 66, 1080, 1934), cls="android.widget.ScrollView"),
    ]


def _heading():
    return _a(text="Home", bounds=(55, 121, 561, 219), cls="android.widget.TextView")


def _home_layer():
    """Home as Compose draws it."""
    return [
        *_beneath(),
        _heading(),
        *_tagged("home.notificationsBell", "🔔", (900, 121, 1000, 219)),
        *_tagged("home.currencySegment.EUR", "EUR", (55, 260, 300, 340)),
        *_tagged("home.quickAction.addMoney", "＋", (55, 700, 250, 800)),
        *_tagged("home.quickAction.card", "Card", (300, 700, 500, 800)),
        *_tagged("home.seeAllActivity", "See all", (800, 900, 1000, 960)),
        *_tagged("home.activity.t01", "＋", (55, 1000, 1000, 1100)),
    ]


def _bottom_bar():
    tabs = [
        ("tabBar.home", "Home"),
        ("tabBar.markets", "Markets"),
        ("tabBar.portfolio", "Portfolio"),
        ("tabBar.card", "Card"),
    ]
    return [
        el for i, (rid, label) in enumerate(tabs) for el in _tagged(rid, label, (270 * i, 1950, 270 * i + 260, 2200))
    ]


def _pushed(root, title, *content):
    """A route pushed over Home: Home's root (and here and there its heading) stays beneath."""
    return CrawlScreen(
        root.split(".")[0],
        [
            *_beneath(),
            *content,
            _a("nav.back", clk=True, bounds=(0, 240, 120, 320)),
            _a(root, bounds=(0, 220, 1080, 2220), cls="android.widget.ScrollView"),
            _a(text=title, bounds=(140, 240, 600, 300), cls="android.widget.TextView"),
        ],
        toolkit="compose",
    )


def _compose() -> CrawlResult:
    home = CrawlScreen("home", [*_home_layer(), *_bottom_bar()], toolkit="compose")
    transactions = _pushed("transactions.root", "Transactions", _heading())
    transactions.elements += _tagged("transactions.filter.all", "All", (40, 400, 300, 480))
    notifications = _pushed("notifications.root", "Notifications")
    notifications.elements += _tagged("notifications.row.n1", "Transfer received", (40, 400, 1040, 480))
    result = CrawlResult(screens={"home": home, "transactions": transactions, "notifications": notifications})
    by_id = {e.resource_id: e for e in home.elements if e.resource_id}
    # The gate's graph: several Home controls recorded as opening Transactions.
    for rid in ("home.currencySegment.EUR", "home.quickAction.card", "home.seeAllActivity", "tabBar.markets"):
        result.transitions.append(Transition("home", by_id[rid], "transactions"))
    result.transitions.append(Transition("home", by_id["home.notificationsBell"], "notifications"))
    return result


# --- helpers -----------------------------------------------------------------------------------

_CRAWLS = {"ios": (_ios_tabs, IOS_APP), "android": (_compose, AND_APP)}


def _built(platform):
    make, app = _CRAWLS[platform]
    result = make()
    model = build_test_model(result, app)
    return result, app, model, build_framework_model(result, model, app)


def _screen_of(result, fm, page_name):
    fp = fm.page(page_name).fingerprint
    return result.screens[fp]


def _checked_elements(fm):
    """(page, element key) of every check a scenario makes: its queries and each page identity it proves."""
    out = set()
    for sc in fm.scenarios:
        for c in sc.calls:
            if c.op in _CHECKS and c.element is not None:
                out.add((c.page, c.element))
            elif c.op == "is_displayed" and fm.page(c.page).identity is not None:
                out.add((c.page, fm.page(c.page).identity))
    return out


# --- NONUNIQUE-FALSE-GREEN ---------------------------------------------------------------------


@pytest.mark.parametrize("platform", ["ios", "android"])
def test_every_check_finds_its_element_alone_and_no_chrome(platform):
    result, app, _, fm = _built(platform)
    chrome = persistent_chrome(result, app, _chrome(result, app))[_screen_of(result, fm, fm.pages[0].name).platform]
    checked = _checked_elements(fm)
    assert checked, "expected checks"
    for page_name, key in checked:
        page = fm.page(page_name)
        el = page.element(key)
        owned = _owned(_screen_of(result, fm, page_name), app)
        for tier in [el.selector, *el.selector.fallbacks]:
            hits = resolve(tier, [*owned, *owned.hidden], platform)
            assert hits is None or len(hits) == 1, f"{page.class_name}.{key}: {tier.value!r} finds {len(hits)}"
            assert not resolve(tier, chrome, platform), f"{page.class_name}.{key}: {tier.value!r} finds chrome"


def test_ios_tab_named_headings_carry_no_check():
    # "Home"/"Card"/"Portfolio" is also the tab button on every tab: the gate's has_home matched 3.
    result, app, model, fm = _built("ios")
    for title in ("Home", "Portfolio", "Card"):
        page = fm.page(title)
        named = [e for e in page.elements if e.selector.value == title]
        assert named and not any(e.assertable for e in named), (title, named)
        assert page.identity is not None and page.element(page.identity).selector.value == f"{title.lower()}.root"
    for case in model.cases:  # the flat kits' checks too
        for step in case.steps:
            if step.selector is not None and step.assertion is not None:
                assert step.selector.value not in _TABS, (case.name, step.selector.value)
    for target in _POM_TARGETS:
        files, _ = target_files(target, result, model, app, pom=True)
        tests = "\n".join(t for p, t in files.items() if "page" not in p.lower() or p.endswith(".feature"))
        assert not re.search(r"\bhas_?(home|card|portfolio)\(", tests, re.I), target
        assert not re.search(r"I see (Home|Card|Portfolio)$", tests, re.M), target


def test_android_heading_shared_with_the_bottom_tab_is_no_check():
    # Android's "Then I see Home" was text("Home"): the heading and the bottom-tab label alike.
    result, app, model, fm = _built("android")
    home = fm.page("Home")
    assert home.identity is not None and home.element(home.identity).selector.value != "Home"
    assert not any(e.assertable for e in home.elements if e.selector.value == "Home")
    for target in _BDD_TARGETS:
        files, _ = target_files(target, result, model, app, pom=True)
        features = "\n".join(t for p, t in files.items() if p.endswith(".feature"))
        assert "I see Home\n" not in features, target


def test_value_keyed_fallbacks_are_dropped():
    # The bell's label is its badge's "3" (the badge shows "3" too); the balance is today's data.
    result, app, _, fm = _built("ios")
    values = {f.value for p in fm.pages for e in p.elements for f in e.selector.fallbacks}
    assert not any(re.search(r'@label="(3|€17,379\.28|\$41,210\.00)"', v) for v in values), values
    bell = fm.page("Home").element("home_notifications_bell")
    assert bell.selector.value == "home.notificationsBell" and bell.selector.fallbacks == []


# --- CUCUMBER-TITLE-WITHOUT-ACTION -------------------------------------------------------------


def _scenarios(feature: str):
    """(title, own steps, background steps) of each scenario of a feature file."""
    background = re.search(r"Background:\n((?:    .+\n)+)", feature)
    bg = background.group(1) if background else ""
    for block in re.split(r"\n  (?=Scenario)", feature)[1:]:
        title, _, body = block.partition("\n")
        yield title.split(": ", 1)[1], body, bg


@pytest.mark.parametrize("pom", [True, False])
@pytest.mark.parametrize("target", _BDD_TARGETS)
def test_a_scenario_titled_for_a_tap_makes_that_tap(target, pom):
    result, app, model, fm = _built("android")
    files, _ = target_files(target, result, model, app, pom=pom)
    features = [t for p, t in files.items() if p.endswith(".feature")]
    titled = 0
    for feature in features:
        for title, body, background in _scenarios(feature):
            tapped = re.match(r"Tapping (\S+) opens", title)
            if tapped is None:
                continue
            titled += 1
            # The flat kits quote the control ('When I tap "X"'), the page-object kits do not.
            tap = rf'When I tap "?{re.escape(tapped.group(1))}"?$'
            assert re.search(tap, body, re.M), f"{target}: '{title}' never taps it:\n{body}"
            assert "When I tap" not in background, f"{target}: the Background acts for '{title}'"
    assert titled >= 4, f"{target}: expected the gate's 'Tapping X opens' scenarios"


def test_a_given_reaches_the_screen_by_the_scenarios_own_taps():
    # "Given I am on <screen>" stands in for a scenario's taps only when its step definition
    # takes those very taps, and never for a scenario whose taps are what it tests.
    _, _, _, fm = _built("android")
    paths = _arrival_paths(fm)
    folded = 0
    for sc in fm.scenarios:
        start, _ = _split(fm, sc, paths)
        if start == fm.pages[0].name:
            continue
        folded += 1
        assert not sc.arrival, sc.name
        assert sc.calls[: len(paths[start])] == paths[start], (sc.name, sc.calls, paths[start])
    assert folded, "expected a state check folded into its Given"


# --- BROKEN-SWITCH-LOCATOR / IOS-VALUE-AS-NAME / duplicates ------------------------------------


def test_an_ios_switch_is_never_located_or_named_by_its_value():
    result, app, model, fm = _built("ios")
    card = fm.page("Card")
    for e in card.elements:
        for tier in [e.selector, *e.selector.fallbacks]:
            assert not re.search(r'@(label|name)="[01]"', tier.value), (e.key, tier.value)
    inner = card.element("freeze_card_switch")
    assert inner.selector.value == '//*[@name="card.freezeToggle"]//XCUIElementTypeSwitch'
    assert inner.role == "tap" and inner.label == "Freeze card switch"
    assert card.element("online_payments_switch").selector.value.startswith('//*[@name="card.onlinePaymentsToggle"]//')


def test_ios_names_and_steps_never_come_from_values():
    result, app, model, fm = _built("ios")
    keys = {e.key for p in fm.pages for e in p.elements}
    assert not keys & {"e_3", "e_2000", "e_0", "e_1"}, keys
    # The bell's label is its badge's "3": a value, so its identifier names it; the field has no label.
    assert {"home_notifications_bell", "card_limit_field", "freeze_card_switch"} <= keys
    steps = [s.text for s in build_bdd_model(fm).steps]
    assert not any(re.fullmatch(r"I (see|tap) (3|2000|0|1)", t) for t in steps), steps


@pytest.mark.parametrize("platform", ["ios", "android"])
def test_one_locator_is_one_page_element(platform):
    _, _, _, fm = _built(platform)
    for page in fm.pages:
        locators = [(e.selector.strategy, e.selector.value) for e in page.elements]
        dupes = {loc for loc in locators if locators.count(loc) > 1}
        assert not dupes, f"{page.class_name}: {dupes}"
    if platform == "android":
        plus = [e for e in fm.page("Home").elements if e.selector.value == "＋"]
        assert len(plus) == 1 and not plus[0].assertable  # the add button and a row both read "＋"


@pytest.mark.parametrize("platform", ["ios", "android"])
def test_the_page_object_kit_still_runs_green(platform, tmp_path):
    # Merged locators, the Toggle-scoped switch and the trimmed checks drive a healthy app.
    result = _CRAWLS[platform][0]()
    kit = _emit_pom_kit(result, tmp_path)
    proc = _run_pytest(kit, _fake_app(result, "com.x"))
    assert proc.returncode == 0, f"{proc.stdout}\n{proc.stderr}"
