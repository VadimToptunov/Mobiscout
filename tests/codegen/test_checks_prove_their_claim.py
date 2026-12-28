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
from framework.codegen.cross_platform import merge_platform_models
from framework.codegen.framework_model import build_framework_model
from framework.codegen.ir import Selector, SelectorStrategy
from framework.crawler.app_crawler import CrawlElement, CrawlResult, CrawlScreen
from framework.crawler.locator_check import ambiguous_locators, resolve
from framework.crawler.models import Transition
from framework.crawler.page_kit import target_files
from framework.crawler.to_codegen import _chrome, _owned, build_test_model, persistent_chrome
from tests.codegen.test_kit_execution import (
    _emit_pom_kit,
    _emit_python_bdd_kit,
    _fake_app,
    _run_pytest,
    _run_python_bdd,
)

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
    # Each is now located apart by its type (the nav bar, the heading, the tab button), and a
    # bare "Home" that finds all three is no locator at all.
    result, app, model, fm = _built("ios")
    for title in ("Home", "Portfolio", "Card"):
        page = fm.page(title)
        assert not [e for e in page.elements if e.selector.value == title], title
        tab = page.element(f"{title.lower()}_tab")
        # By its label inside the tab bar (IOS-TAB-TRANSIENT-LOCATOR), the name the crawl read behind it.
        assert tab.selector.value == (
            f'//*[@type="XCUIElementTypeTabBar"]//*[@label="{title}" and @type="XCUIElementTypeButton"]'
        )
        assert f'//*[@name="{title}" and @type="XCUIElementTypeButton"]' in [f.value for f in tab.selector.fallbacks]
        assert not tab.assertable
        assert page.identity is not None and page.element(page.identity).selector.value in (
            f"{title.lower()}.root",
            f'//*[@name="{title}" and @type="XCUIElementTypeNavigationBar"]',
        )
    for case in model.cases:  # the flat kits' checks too
        for step in case.steps:
            if step.selector is not None and step.assertion is not None:
                assert step.selector.value not in _TABS, (case.name, step.selector.value)
    for target in _POM_TARGETS:
        files, _ = target_files(target, result, model, app, pom=True)
        tests = "\n".join(t for p, t in files.items() if "page" not in p.lower() or p.endswith(".feature"))
        assert not re.search(r"\bhas_?(home|card|portfolio)\(", tests, re.I), target
        # "Then I see Home" may stay: it checks the nav bar title, the one element its locator finds.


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
            tapped = re.match(r"(?:On [^,]+, t|T)apping (.+?) opens", title)
            if tapped is None:
                continue
            titled += 1
            # The flat kits quote the control ('When I tap "X"'), the page-object kits do not, and
            # name the screen when another page has the same step ("... on the Home screen").
            tap = rf'When I tap "?{re.escape(tapped.group(1))}"?( on the .+ screen)?$'
            assert re.search(tap, body, re.M), f"{target}: '{title}' never taps it:\n{body}"
            assert "When I tap" not in background, f"{target}: the Background acts for '{title}'"
    # The EUR tap's own scenario is a strict prefix of the Transactions state case, which taps it
    # and checks the screen: three stand alone.
    assert titled >= 3, f"{target}: expected the gate's 'Tapping X opens' scenarios"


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
        # The add button and a row both read "＋", and nothing (no id around either) tells them
        # apart: no locator that would find whichever comes first.
        assert not [e for e in fm.page("Home").elements if e.selector.value == "＋"]


@pytest.mark.parametrize("crawl", ["ios_tabs", "compose", "ios_pin", "ios_toggle_rows", "views"])
def test_the_page_object_kit_still_runs_green(crawl, tmp_path):
    # Merged locators, the Toggle-scoped switches and the trimmed checks drive a healthy app.
    result = globals()[f"_{crawl}"]()
    kit = _emit_pom_kit(result, tmp_path)
    proc = _run_pytest(kit, _fake_app(result, "com.x"))
    assert proc.returncode == 0, f"{proc.stdout}\n{proc.stderr}"


# --- Review fixes ------------------------------------------------------------------------------


def _ios_pin() -> CrawlResult:
    """A PIN pad: ten keys sharing the identifier ``pinpad.key``, each labelled by its digit."""
    digits = "1234567890"
    keys = [
        _x(
            "Button",
            "pinpad.key",
            d,
            clk=True,
            bounds=(20 + 120 * (i % 3), 400 + 90 * (i // 3), 130 + 120 * (i % 3), 480 + 90 * (i // 3)),
        )
        for i, d in enumerate(digits)
    ]
    pin = CrawlScreen(
        "pin",
        [_x("StaticText", label="Enter passcode", value="Enter passcode", bounds=(16, 100, 386, 140)), *keys],
        platform="ios",
    )
    accounts = CrawlScreen(
        "accounts",
        [
            _x("StaticText", label="Accounts", value="Accounts", bounds=(16, 100, 386, 140)),
            _x("Button", "home.transfer", "Transfer", clk=True),
        ],
        platform="ios",
    )
    result = CrawlResult(screens={"pin": pin, "accounts": accounts})
    result.transitions.append(Transition("pin", keys[0], "accounts"))
    return result


def test_ios_keys_sharing_an_identifier_keep_their_labels_and_distinct_steps():
    # The identifier names a control whose label is a value only when it is that control's own:
    # the bell's "3", not a keypad's digits — all ten would be "pinpad.key", and one step phrase.
    result = _ios_pin()
    model = build_test_model(result, IOS_APP)
    fm = build_framework_model(result, model, IOS_APP)
    keys = [e.key for e in fm.page("EnterPasscode").elements if e.selector.value.startswith('//*[@name="pinpad.key"')]
    assert keys == [f"e_{d}" for d in "1234567890"], keys
    texts = [s.text for s in build_bdd_model(fm).steps]
    assert len(texts) == len(set(texts)), texts
    for target in _BDD_TARGETS:
        files, _ = target_files(target, result, model, IOS_APP, pom=True)
        features = "\n".join(t for p, t in files.items() if p.endswith(".feature"))
        lines = [ln.strip().split(" ", 1)[1] for ln in features.splitlines() if re.match(r"\s+(Then|And) I see", ln)]
        assert "pinpad.key" not in features and len(lines) == len(set(lines)), (target, lines)


@pytest.mark.parametrize("flavour", ["behave", "pytest_bdd"])
def test_the_pin_pad_bdd_kit_loads_and_runs_green(flavour, tmp_path):
    # One phrase under seven step definitions failed the whole behave kit at load (AmbiguousStep).
    pytest.importorskip(flavour)
    result = _ios_pin()
    kit = _emit_python_bdd_kit(result, tmp_path, flavour)
    proc = _run_python_bdd(kit, _fake_app(result, IOS_APP), flavour)
    assert proc.returncode == 0, f"{proc.stdout}\n{proc.stderr}"


def _ios_toggle_rows() -> CrawlResult:
    """Settings: three SwiftUI toggles from one ``ForEach`` — every row has the identifier
    ``settings.toggleRow`` and its own label; the inner switch has neither."""
    rows = []
    for i, name in enumerate(("Push notifications", "Email updates", "Face ID")):
        y = 200 + 80 * i
        rows.append(_x("Switch", "settings.toggleRow", name, "1", clk=True, bounds=(16, y, 386, y + 60)))
        rows.append(_x("Switch", value="1", clk=True, bounds=(320, y + 10, 371, y + 50)))
    settings = CrawlScreen(
        "settings",
        [_x("StaticText", label="Settings", value="Settings", bounds=(16, 100, 386, 140)), *rows],
        platform="ios",
    )
    home = CrawlScreen(
        "home",
        [
            _x("StaticText", label="Overview", value="Overview", bounds=(16, 100, 386, 140)),
            _x("Button", "home.settings", "Settings", clk=True),
        ],
        platform="ios",
    )
    result = CrawlResult(screens={"home": home, "settings": settings})
    result.transitions.append(Transition("home", home.elements[1], "settings"))
    return result


def test_an_inner_switch_of_rows_sharing_an_identifier_is_located_alone():
    # //*[@name="settings.toggleRow"]//XCUIElementTypeSwitch finds all three switches: the
    # driver taps the first, so "Face ID switch" would toggle push notifications.
    result = _ios_toggle_rows()
    owned = _owned(result.screens["settings"], IOS_APP)
    inner = [e for e in owned if e.class_name == "Switch" and not e.resource_id]
    assert (
        len(
            resolve(
                Selector(SelectorStrategy.XPATH, '//*[@name="settings.toggleRow"]//XCUIElementTypeSwitch'), owned, "ios"
            )
        )
        == 3
    )
    fm = build_framework_model(result, build_test_model(result, IOS_APP), IOS_APP)
    page = fm.page("Settings")
    switches = {e.key: e for e in page.elements if e.key.endswith("_switch")}
    assert sorted(switches) == ["email_updates_switch", "face_id_switch", "push_notifications_switch"], sorted(switches)
    for el, target in zip(
        (switches[k] for k in ("push_notifications_switch", "email_updates_switch", "face_id_switch")), inner
    ):
        assert resolve(el.selector, owned, "ios") == [target], (el.key, el.selector.value)
    assert ambiguous_locators(result, IOS_APP) == []


def test_an_unlabelled_ios_field_pairs_with_android_by_its_placeholder():
    # UIKit text fields have no label: the placeholder is their XCUI value, as an EditText's text.
    def a(rid, text, cls, clk=True, bounds=(0, 100, 300, 150)):
        return CrawlElement(
            f"com.x:id/{rid}" if rid else "", text, "", f"android.widget.{cls}", clk, bounds, package="com.x"
        )

    android = CrawlScreen(
        "login",
        [
            a("", "Welcome back", "TextView", clk=False, bounds=(0, 0, 300, 50)),
            a("email", "Email", "EditText", bounds=(0, 100, 300, 150)),
            a("password", "Password", "EditText", bounds=(0, 200, 300, 250)),
            a("signin", "Sign in", "Button", bounds=(0, 300, 300, 350)),
        ],
    )
    ios = CrawlScreen(
        "login",
        [
            _x("StaticText", label="Welcome back", value="Welcome back", bounds=(0, 0, 300, 50)),
            _x("TextField", "login.email", value="Email", clk=True, bounds=(0, 100, 300, 150)),
            _x("SecureTextField", "login.password", value="Password", clk=True, bounds=(0, 200, 300, 250)),
            _x("Button", "login.signIn", "Sign in", clk=True, bounds=(0, 300, 300, 350)),
        ],
        platform="ios",
    )
    models = {}
    for platform, screen in (("android", android), ("ios", ios)):
        result = CrawlResult(screens={"login": screen})
        models[platform] = build_framework_model(result, build_test_model(result, "com.x"), "com.x")
    fm = merge_platform_models(models)
    page = fm.page("WelcomeBack")
    assert {e.key: sorted(e.selectors) for e in page.elements if e.key in ("email", "password")} == {
        "email": ["android", "ios"],
        "password": ["android", "ios"],
    }, [e.key for e in page.elements]
    forms = [sc for sc in fm.scenarios if sc.name.startswith(("rejects_", "survives_"))]
    assert forms and all(sc.platforms is None for sc in forms), [(sc.name, sc.platforms) for sc in forms]


def _views() -> CrawlResult:
    """A View-based Android app: toolbars, a bottom nav whose labels repeat titles, two controls
    on Overview opening Accounts, and a Pay bills screen pushed without the bottom nav."""

    def v(cls, text="", rid="", desc="", clk=False, bounds=(40, 250, 1000, 320)):
        return CrawlElement(f"com.x:id/{rid}" if rid else "", text, desc, cls, clk, bounds, package="com.x")

    tv, btn = "android.widget.TextView", "android.widget.Button"

    def toolbar(title):
        return [
            v("androidx.appcompat.widget.Toolbar", rid="toolbar", bounds=(0, 60, 1080, 200)),
            v(tv, title, bounds=(40, 90, 500, 170)),
        ]

    def bottom():
        out = [
            v(
                "com.google.android.material.bottomnavigation.BottomNavigationView",
                rid="nav_view",
                bounds=(0, 2000, 1080, 2200),
            )
        ]
        for i, (rid, t) in enumerate(
            (("navigation_home", "Home"), ("navigation_accounts", "Accounts"), ("navigation_settings", "Settings"))
        ):
            item = "com.google.android.material.bottomnavigation.BottomNavigationItemView"
            out.append(v(item, rid=rid, desc=t, clk=True, bounds=(360 * i, 2000, 360 * i + 360, 2200)))
            out.append(
                v(tv, t, rid="navigation_bar_item_large_label_view", bounds=(360 * i + 100, 2120, 360 * i + 260, 2180))
            )
        return out

    overview = CrawlScreen(
        "overview",
        [
            *toolbar("Overview"),
            v(tv, "Welcome, Alex", rid="greeting"),
            v(btn, "Pay bills", rid="pay_bills", clk=True, bounds=(40, 400, 500, 500)),
            v(btn, "Accounts", rid="see_accounts", clk=True, bounds=(540, 400, 1000, 500)),
            v(btn, "3", rid="alerts", clk=True, bounds=(900, 90, 1000, 170)),  # the bell, showing its count
            *bottom(),
        ],
    )
    accounts = CrawlScreen(
        "accounts",
        [
            *toolbar("Accounts"),
            v(tv, "Total balance", rid="total_label"),
            v(btn, "Add account", rid="add_account", clk=True, bounds=(40, 400, 500, 500)),
            *bottom(),
        ],
    )
    settings = CrawlScreen(
        "settings",
        [*toolbar("Settings"), v("android.widget.Switch", rid="dark_mode", desc="Dark mode", clk=True), *bottom()],
    )
    pay = CrawlScreen(
        "pay",
        [
            *toolbar("Pay bills"),
            v(tv, "Send", bounds=(40, 220, 500, 240)),  # a heading reading like the button below
            v(btn, "Send", rid="send", clk=True, bounds=(40, 400, 500, 500)),
            v(tv, "Settings", rid="settings_link", clk=True, bounds=(40, 600, 500, 700)),
        ],
    )
    result = CrawlResult(screens={"overview": overview, "accounts": accounts, "settings": settings, "pay": pay})

    def by(screen, rid):
        return next(e for e in screen.elements if e.resource_id == f"com.x:id/{rid}")

    result.transitions += [
        Transition("overview", by(overview, "navigation_accounts"), "accounts"),
        Transition("overview", by(overview, "navigation_settings"), "settings"),
        Transition("overview", by(overview, "pay_bills"), "pay"),
        Transition("overview", by(overview, "see_accounts"), "accounts"),
    ]
    return result


def _views_built():
    result = _views()
    model = build_test_model(result, "com.x")
    return result, model, build_framework_model(result, model, "com.x")


def test_a_given_never_stands_in_for_another_way_to_the_screen():
    # Accounts' state check reaches it through the "Accounts" button; the Given's step definition
    # reaches it through the tab: folding the button tap into it would leave the button untested.
    _, _, fm = _views_built()
    paths = _arrival_paths(fm)
    state = next(sc for sc in fm.scenarios if sc.name == "accounts_screen_shows_expected_controls")
    assert state.calls[0] != paths["Accounts"][0], (state.calls, paths["Accounts"])
    for sc in fm.scenarios:
        start, _ = _split(fm, sc, paths)
        if start != fm.pages[0].name:
            assert sc.calls[: len(paths[start])] == paths[start], (sc.name, sc.calls, paths[start])
    assert _split(fm, state, paths) == (fm.pages[0].name, state.calls)


def test_a_check_finding_chrome_only_on_another_screen_is_dropped():
    # On Profile the Back button reads "Home": "I see Home" passes there just as well.
    home = CrawlScreen(
        "home",
        [
            _x("StaticText", label="Home", value="Home", bounds=(16, 100, 200, 140)),
            _x("Button", "home.profile", "Profile", clk=True, bounds=(16, 300, 386, 340)),
        ],
        platform="ios",
    )
    profile = CrawlScreen(
        "profile",
        [
            _x("NavigationBar", "Profile", bounds=(0, 60, 402, 160)),
            _x("Button", "BackButton", "Home", clk=True, bounds=(0, 60, 100, 100)),
            _x("StaticText", label="Profile details", value="Profile details"),
        ],
        platform="ios",
    )
    result = CrawlResult(screens={"home": home, "profile": profile})
    result.transitions.append(Transition("home", home.elements[1], "profile"))
    model = build_test_model(result, IOS_APP)
    fm = build_framework_model(result, model, IOS_APP)
    heading = next(e for e in fm.page("Home").elements if e.label == "Home")
    assert not heading.assertable, heading
    asserted = [
        s.selector.value for c in model.cases for s in c.steps if s.assertion is not None and s.selector is not None
    ]
    assert '//*[@label="Home" or @name="Home"]' not in asserted, asserted


def test_a_fallback_finding_chrome_elsewhere_is_dropped_and_the_check_kept():
    # settings_link's id is unique; its text fallback "Settings" is the bottom-nav label elsewhere.
    _, model, fm = _views_built()
    link = fm.page("PayBills").element("settings")
    assert link.selector.value == "com.x:id/settings_link" and link.selector.fallbacks == [], link.selector
    assert link.assertable
    state = next(sc for sc in fm.scenarios if sc.name == "pay_bills_screen_shows_expected_controls")
    assert any(c.op == "has" and c.element == "settings" for c in state.calls), state.calls
    flat = next(c for c in model.cases if c.name == "pay_bills_screen_shows_expected_controls")
    link_steps = [
        s.selector for s in flat.steps if s.selector is not None and s.selector.value == "com.x:id/settings_link"
    ]
    assert link_steps and all(not s.fallbacks for s in link_steps), link_steps


def test_a_fallback_finding_another_element_on_the_screen_is_dropped():
    # The "Send" button's text fallback also finds the "Send" heading: dropped, and the id checks it.
    _, _, fm = _views_built()
    send = next(e for e in fm.page("PayBills").elements if e.selector.value == "com.x:id/send")
    assert send.selector.fallbacks == [], send.selector
    assert send.assertable


def test_android_value_text_is_no_fallback_for_a_control_with_an_id():
    # The bell shows its count, "3": no locator tier may key on today's count.
    _, _, fm = _views_built()
    bell = next(e for e in fm.page("Overview").elements if e.selector.value == "com.x:id/alerts")
    assert bell.selector.fallbacks == [], bell.selector


def test_a_locator_shared_with_chrome_carries_no_check():
    # Two Flutter widgets with one ValueKey: the "Back" one is chrome, so the key proves neither.
    def f(cls, key="", text="", clk=False, bounds=(0, 0, 300, 50)):
        return CrawlElement(key, text, "", cls, clk, bounds, package="com.x")

    screen = CrawlScreen(
        "checkout",
        [
            f("FlutterText", text="Checkout"),
            f("FlutterElevatedButton", "action", "Pay", True, (0, 100, 300, 150)),
            f("FlutterTextButton", "action", "Back", True, (0, 200, 300, 250)),
        ],
    )
    result = CrawlResult(screens={"checkout": screen})
    fm = build_framework_model(result, build_test_model(result, "com.x"), "com.x")
    shared = [e for e in fm.page("Checkout").elements if e.selector.value == "action"]
    assert len(shared) == 1 and not shared[0].assertable, shared
