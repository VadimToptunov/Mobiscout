"""Page objects locate lists as collections, nothing by its data, and every locator alone.

Live gates of 2026-12-27 (ChaosBank iOS/Android, Now in Android, AntennaPod, NetNewsWire,
Wonderous). The screens below are minimal synthetic models of what those crawls recorded,
not their dumps:

- PER-ROW-LOCATORS / PER-ROW-DATA-LOCATORS / NIA-5 / NNW-4: every row of a data list (a
  ticker, a transaction, a topic, a feed) got a locator of its own, named after its data
  (``markets_asset_aapl``, ``e_4_820_55``), and a test asserted them one by one.
- BUILD-BADGE-LOCATOR: the build badge ("sandbox · 1.0 · clean") was a locator on every page.
- NONUNIQUE-TAB-LOCATORS: the Home tab's accessibility id "Home" also found the navigation
  bar and the heading; ``tap_card_3`` was the Card tab only because it came first.
- AP-9: a page carried the whole layout tree (``drawer_layout``), the label inside each tab
  next to the tab (``home``/``home_2``), names cut mid-word, and a data-value identity
  (``e_0_episodes_0_minutes_left``).
- WND-5 / NNW-4: pages were named after a button ("Open main menu") or the data a screen showed
  ("Manton Reece").

The review of that fix (PR #698) found where the first cut went too far or not far enough; those
regressions are pinned here too: a form in a ScrollView became a "list" and lost its fields, a tap on
a list's row was replayed on the first row, menus and master-detail screens were renamed "<list>
item", Compose screens without ids lost their names, a carousel's label stayed a check, and a list
made every row count as covered.
"""

import re

import pytest

from framework.codegen.bdd_model import build_bdd_model, render_feature
from framework.codegen.framework_java import render_java
from framework.codegen.framework_model import _element_key, build_framework_model
from framework.codegen.framework_python import render_python
from framework.codegen.ir import SelectorStrategy
from framework.crawler.app_crawler import CrawlElement, CrawlResult, CrawlScreen
from framework.crawler.coverage_report import _exercised
from framework.crawler.locator_check import resolve
from framework.crawler.models import Transition
from framework.crawler.to_codegen import _looks_like_data, _owned, build_test_model

_APP = "com.example.bank"


@pytest.fixture(autouse=True)
def _heuristic_only(monkeypatch):
    monkeypatch.setenv("MOBISCOUT_ML_AUTOTRAIN", "0")
    monkeypatch.setenv("MOBISCOUT_ML_MODEL", "/nonexistent.pkl")


def _el(cls, rid="", text="", desc="", clickable=False, bounds=(0, 0, 0, 0), parent=-1, platform="android", **kw):
    e = CrawlElement(rid, text, desc, cls, clickable, bounds, package=_APP if platform == "android" else "", **kw)
    e.parent = parent
    return e


def _built(screens, taps=(), platform="android"):
    """(result, framework model) of ``screens`` (lists of elements, in crawl order) and ``taps``
    ((from screen, element index, to screen))."""
    result = CrawlResult()
    for i, elements in enumerate(screens):
        result.screens[f"s{i}"] = CrawlScreen(f"s{i}", elements, platform=platform)
    for src, index, dst in taps:
        result.transitions.append(Transition(f"s{src}", screens[src][index], f"s{dst}"))
    model = build_test_model(result, _APP)
    return result, model, build_framework_model(result, model, _APP)


def _locators(fm):
    return [s.value for p in fm.pages for e in p.elements for s in [e.selector, *e.selector.fallbacks]]


# --- iOS: ChaosBank Markets (record-keyed rows) and its tab bar --------------------------------


def _ios_markets():
    """Markets: a heading, three record-keyed ticker rows (a price inside each), the build badge,
    and a tab bar whose Home tab shares "Home" with nothing here — but Markets does."""
    e = [
        _el("Application", "ChaosBank", "", "ChaosBank", bounds=(0, 0, 402, 874), platform="ios"),  # 0
        _el("Other", "markets.root", bounds=(0, 0, 402, 874), parent=0, platform="ios"),  # 1
        _el("NavigationBar", "Markets", bounds=(0, 60, 402, 110), parent=1, platform="ios"),  # 2
        _el("StaticText", "Markets", "Markets", "Markets", bounds=(16, 70, 200, 100), parent=2, platform="ios"),  # 3
        _el("Other", "build.badge", "", "sandbox · 1.0 · clean", True, (250, 70, 390, 100), 1, "ios"),  # 4
    ]
    for n, (ticker, price) in enumerate([("AAPL", "$212.40"), ("NVDA", "$131.20"), ("BTC", "$97,010.00")]):
        top = 200 + n * 60
        row = len(e)
        e.append(_el("Button", f"markets.asset.{ticker}", "", ticker, True, (16, top, 386, top + 56), 1, "ios"))
        e.append(
            _el(
                "StaticText",
                f"markets.asset.{ticker}.price",
                price,
                price,
                False,
                (300, top, 386, top + 20),
                row,
                "ios",
            )
        )
    tabs = len(e)
    e.append(_el("TabBar", "Tab Bar", "", "Tab Bar", bounds=(0, 790, 402, 874), parent=0, platform="ios"))
    for n, name in enumerate(["Home", "Markets", "Card"]):
        value = "1" if name == "Markets" else ""
        e.append(_el("Button", name, value, name, True, (n * 134, 790, n * 134 + 134, 840), tabs, "ios"))
    return e


def test_ios_record_keyed_rows_are_one_collection_named_after_the_list():
    _, _, fm = _built([_ios_markets()], platform="ios")
    page = fm.pages[0]
    lists = [e for e in page.elements if e.collection]
    assert [e.key for e in lists] == ["markets_asset"]
    assert lists[0].selector.value == '//*[starts-with(@name, "markets.asset.") and @type="XCUIElementTypeButton"]'
    # No row has a locator or a name of its own.
    assert not any(t in v for v in _locators(fm) for t in ("AAPL", "NVDA", "BTC", "212.40"))
    assert not any(re.search(r"aapl|nvda|btc|212", e.key) for e in page.elements)


def test_ios_build_badge_is_no_locator():
    _, _, fm = _built([_ios_markets()], platform="ios")
    assert not any("badge" in v or "sandbox" in v for v in _locators(fm))


def test_ios_every_locator_finds_its_element_alone():
    result, _, fm = _built([_ios_markets()], platform="ios")
    screen = result.screens["s0"]
    owned = _owned(screen, _APP)
    for e in fm.pages[0].elements:
        if not e.collection:
            hits = resolve(e.selector, [*owned, *owned.hidden], "ios")
            assert hits is None or len(hits) == 1, (e.key, e.selector.value, len(hits))


def test_ios_tab_sharing_its_name_with_the_heading_is_located_by_type_and_named_a_tab():
    _, _, fm = _built([_ios_markets()], platform="ios")
    tab = next(
        e
        for e in fm.pages[0].elements
        # behind its label in the tab bar (IOS-TAB-TRANSIENT-LOCATOR)
        if any(
            t.value.startswith('//*[@name="Markets" and @type="XCUIEl' 'ementTypeButton"]')
            for t in [e.selector, *e.selector.fallbacks]
        )
    )
    assert tab.key == "markets_tab"  # never "1", its XCUI value when selected


# --- Android: ChaosBank Home (keyed rows with amounts) ------------------------------------------


def _android_home():
    e = [
        _el("android.widget.FrameLayout", "android:id/content", bounds=(0, 0, 1080, 2220)),  # 0
        _el("android.view.View", "home.root", bounds=(0, 0, 1080, 2220), parent=0),  # 1
        _el("android.widget.TextView", "", "Home", bounds=(40, 100, 400, 180), parent=1),  # 2
        _el("android.widget.TextView", "build.badge", "sandbox · 1.0 · clean", "", True, (700, 100, 1040, 160), 1),
        _el("android.widget.EditText", "home.limitField", "2000", "", True, (40, 300, 1040, 400), 1),  # 4
    ]
    for n, (tx, amount) in enumerate([("t01", "-€12.50"), ("t02", "+€2,000.00"), ("t03", "-€4.20")]):
        top = 600 + n * 160
        row = len(e)
        e.append(_el("android.view.View", f"home.activity.{tx}", "", "", True, (40, top, 1040, top + 150), 1))
        e.append(_el("android.widget.TextView", "", "Coffee", "", False, (80, top + 20, 600, top + 70), row))
        e.append(_el("android.widget.TextView", "", amount, "", False, (700, top + 20, 1000, top + 70), row))
    return e


def test_android_keyed_rows_with_amounts_are_one_collection():
    _, _, fm = _built([_android_home()])
    page = fm.pages[0]
    lists = [e for e in page.elements if e.collection]
    assert [e.key for e in lists] == ["home_activity"]
    assert 'starts-with(@resource-id, "home.activity.")' in lists[0].selector.value
    assert not any(t in v for v in _locators(fm) for t in ("t01", "t02", "12.50", "Coffee"))
    assert not any("badge" in v or "sandbox" in v for v in _locators(fm))


def test_swiftui_rows_of_several_parts_are_counted_one_item_per_row():
    # F7: SwiftUI gives every part of a row its identifier — an Image and three texts per row.
    e = [_el("Other", "home.root", bounds=(0, 0, 402, 874), platform="ios")]
    for n, (tx, amount) in enumerate([("t01", "-€12.50"), ("t02", "+€2,000.00"), ("t03", "-€4.20")]):
        top = 300 + n * 60
        rid = f"home.activity.{tx}"
        e.append(_el("Image", rid, "", "cup", False, (16, top, 56, top + 40), 0, "ios"))
        for k, (text, x) in enumerate([("Coffee", 70), ("Card", 70), (amount, 300)]):
            e.append(_el("StaticText", rid, text, text, False, (x, top + k * 10, x + 80, top + k * 10 + 10), 0, "ios"))
    _, _, fm = _built([e], platform="ios")
    (activity,) = [x for x in fm.pages[0].elements if x.collection]
    hits = resolve(activity.selector, e, "ios")
    assert len(hits) == 3 and {h.class_name for h in hits} == {"Image"}, activity.selector.value


def test_a_field_is_named_by_its_id_never_the_value_it_holds():
    _, _, fm = _built([_android_home()])
    keys = [e.key for e in fm.pages[0].elements]
    assert "home_limit_field" in keys and "e_2000" not in keys


def test_collection_renders_item_accessors_and_an_indexed_tap():
    screens = [_android_home(), [_el("android.widget.TextView", "", "Payment", bounds=(40, 100, 400, 180))]]
    _, _, fm = _built(screens, taps=[(0, 8, 1)])  # the second transaction opens its details
    page = fm.page(fm.pages[0].name)
    files = render_python(fm)
    source = files[f"pages/{re.sub(r'(?<!^)(?=[A-Z])', '_', page.name).lower()}_page.py"]
    for method in (
        "def tap_home_activity(self, index)",
        "def home_activity_count(self)",
        "def home_activity_item(self, index)",
        "def home_activity_item_with_text(self, text)",
    ):
        assert method in source, method
    assert "def _tap_item(self, name, index)" in files["pages/base_page.py"]
    tests = "\n".join(t for p, t in files.items() if p.startswith("tests/"))
    assert ".tap_home_activity(1)" in tests
    java = "\n".join(render_java(fm).values())
    assert ".tapHomeActivity(1);" in java and "public int homeActivityCount()" in java
    feature = "\n".join(render_feature(f, "Bank") for f in build_bdd_model(fm).features)
    assert "I tap item 2 of" in feature


def test_no_collection_leaves_the_base_page_without_list_helpers():
    _, _, fm = _built([[_el("android.widget.Button", "login.submit", "Sign in", "", True, (0, 0, 100, 50))]])
    assert "_tap_item" not in render_python(fm)["pages/base_page.py"]


# --- Now in Android: topics with a per-row control ------------------------------------------------


def _nia_interests():
    e = [
        _el("android.view.View", "interests:topics", bounds=(0, 300, 1080, 1800), scrollable=True),  # 0
    ]
    for n, topic in enumerate(["Headlines", "UI", "Compose"]):
        top = 320 + n * 200
        row = len(e)
        e.append(_el("android.view.View", "", "", "", True, (0, top, 1080, top + 180), 0))
        e.append(_el("android.widget.TextView", "", topic, "", True, (60, top + 60, 700, top + 110), row))
        e.append(_el("android.view.View", "", "", "Follow interest", True, (900, top + 50, 1000, top + 130), row))
    return e


def _nia_followed():
    return [
        _el("android.view.View", "", bounds=(0, 0, 1080, 2000)),
        _el("android.widget.TextView", "", "Topic followed", bounds=(40, 40, 600, 110), parent=0),
        _el("android.widget.Button", "", "OK", "", True, (40, 300, 300, 380), 0),
    ]


def test_per_row_control_and_titles_are_collections():
    _, _, fm = _built([_nia_interests()])
    page = fm.pages[0]
    lists = {e.key: e.selector.value for e in page.elements if e.collection}
    assert lists.get("follow_interest") is not None
    assert '//*[@resource-id="interests:topics"]//android.widget.TextView' in lists.values()
    singles = [e for e in page.elements if not e.collection]
    assert not any(e.selector.value in ("Follow interest", "Headlines", "UI", "Compose") for e in singles)
    assert not any(e.selector.value.startswith("(//") for e in singles)  # no positional row buttons


def test_a_tap_on_a_row_is_replayed_on_that_row_not_the_first():
    # NIA-5: the crawl tapped the THIRD topic's "Follow interest" (a locator every row shares).
    screens = [_nia_interests(), _nia_followed()]
    _, _, fm = _built(screens, taps=[(0, 9, 1)])
    follow = fm.pages[0].element("follow_interest")
    assert follow.targets == {2: "TopicFollowed"}
    taps = [c for sc in fm.scenarios for c in sc.calls if c.op == "tap" and c.element == "follow_interest"]
    assert taps and all(c.value == "2" for c in taps), taps


def _markets(tickers, list_id="markets.list"):
    """A Markets state: two segments and record-keyed ticker rows, in this state's order."""
    e = [
        _el("android.view.View", "markets.root", bounds=(0, 0, 1080, 2000)),
        _el("android.widget.TextView", "", "Markets", bounds=(40, 40, 400, 110), parent=0),
        _el("android.view.View", "markets.segment.watchlist", "Watchlist", "", True, (40, 150, 500, 230), 0),
        _el("android.view.View", "markets.segment.stocks", "Stocks", "", True, (540, 150, 1040, 230), 0),
        _el("android.view.View", list_id, bounds=(0, 250, 1080, 2000), parent=0),
    ]
    for n, (ticker, price) in enumerate(tickers):
        top = 260 + n * 160
        row = len(e)
        e.append(_el("android.view.View", f"markets.asset.{ticker}", "", "", True, (40, top, 1040, top + 150), 4))
        e.append(_el("android.widget.TextView", "", ticker, "", False, (80, top + 20, 400, top + 70), row))
        e.append(_el("android.widget.TextView", "", price, "", False, (700, top + 20, 1000, top + 70), row))
    return e


def _asset(ticker, name):
    return [
        _el("android.view.View", "asset.root", bounds=(0, 0, 1080, 2000)),
        _el("android.widget.TextView", "", ticker, bounds=(40, 40, 400, 110), parent=0),
        _el("android.widget.TextView", "asset.symbol", name, bounds=(40, 140, 600, 200), parent=0),
        _el("android.view.View", "asset.buyButton", "Buy", "", True, (40, 900, 1040, 1000), 0),
    ]


def test_a_tap_on_a_row_uses_its_index_in_the_state_it_was_tapped_in():
    # Watchlist lists NVDA first; Stocks lists it second. The crawl tapped it on Stocks.
    watch = _markets([("NVDA", "$131.20"), ("AAPL", "$212.40")])
    stocks = _markets([("MSFT", "$420.10"), ("NVDA", "$131.20")])
    result = CrawlResult()
    for fp, elements in (("w", watch), ("s", stocks), ("d", _asset("NVDA", "NVIDIA Corp."))):
        result.screens[fp] = CrawlScreen(fp, elements)
    result.transitions += [Transition("w", watch[3], "s"), Transition("s", stocks[2], "w")]
    result.transitions.append(Transition("s", stocks[8], "d"))  # markets.asset.NVDA, row 2 of Stocks
    fm = build_framework_model(result, build_test_model(result, _APP), _APP)
    assert fm.pages[0].element("markets_asset").targets == {1: fm.pages[1].name}
    for sc in fm.scenarios:
        calls = [(c.op, c.element, c.value) for c in sc.calls]
        if ("tap", "markets_asset", "1") in calls:
            # NVDA is the second row only once Stocks is picked.
            assert calls.index(("tap", "stocks", None)) < calls.index(("tap", "markets_asset", "1"))
    assert not any(
        c.op == "tap" and c.element == "markets_asset" and c.value != "1" for sc in fm.scenarios for c in sc.calls
    )


def test_a_row_tap_the_crawl_does_not_single_out_is_skipped_saying_why():
    # A step that carries no element (a model read back from JSON) on a locator every row shares.
    result, model, _ = _built([_nia_interests(), _nia_followed()], taps=[(0, 9, 1)])
    for case in model.cases:
        for step in case.steps:
            step.element = None
    fm = build_framework_model(result, model, _APP)
    # The tap the crawl recorded still says which row it was (item 3); the steps do not.
    taps = [c.value for sc in fm.scenarios for c in sc.calls if c.op == "tap" and c.element == "follow_interest"]
    assert set(taps) <= {"2"}, taps
    reasons = [sc.skip for sc in fm.skipped if "follow" in sc.name or "topic_followed" in sc.name]
    assert reasons and all("does not say which item" in r for r in reasons), reasons


def test_a_list_covers_only_the_item_a_test_calls_on():
    # F8: "has(list)" checks the first item, "tap_x(2)" taps the third — not every row.
    screens = [_nia_interests(), _nia_followed()]
    result, _, fm = _built(screens, taps=[(0, 9, 1)])
    used, acted, _ = _exercised(fm)
    topics = screens[0]
    tapped = {
        topics[i].content_desc + str(topics[i].bounds[1]) for i in range(len(topics)) if id(topics[i]) in acted["s0"]
    }
    assert tapped == {"Follow interest" + str(topics[9].bounds[1])}, tapped
    follows = [e for e in topics if e.content_desc == "Follow interest"]
    assert sum(id(e) in used["s0"] for e in follows) == 1  # the tapped one; "has" checks the topic titles


# --- forms and menus are no data lists ------------------------------------------------------------


def _signup(button_inside):
    """An Android Views sign-up form: three fields (own ids) of one size in a ScrollView with an id,
    a "Sign up" button (no id) inside it or pinned below it."""
    e = [
        _el("android.widget.FrameLayout", "com.example.shop:id/root", bounds=(0, 0, 1080, 2000)),
        _el("android.widget.TextView", "", "Create account", bounds=(40, 40, 700, 120), parent=0),
        _el(
            "android.widget.ScrollView",
            "com.example.shop:id/form_scroll",
            bounds=(0, 150, 1080, 1700),
            parent=0,
            scrollable=True,
        ),
    ]
    for n, (rid, hint) in enumerate([("full_name", "Full name"), ("email", "Email"), ("password", "Password")]):
        top = 200 + n * 160
        e.append(
            _el("android.widget.EditText", f"com.example.shop:id/{rid}", hint, "", True, (40, top, 1040, top + 130), 2)
        )
    bounds, parent = ((40, 700, 1040, 830), 2) if button_inside else ((40, 1750, 1040, 1880), 0)
    e.append(_el("android.widget.Button", "", "Sign up", "", True, bounds, parent))
    welcome = [
        _el("android.widget.FrameLayout", "com.example.shop:id/root", bounds=(0, 0, 1080, 2000)),
        _el(
            "android.widget.TextView",
            "com.example.shop:id/welcome_title",
            "Welcome",
            bounds=(40, 40, 700, 120),
            parent=0,
        ),
    ]
    return [e, welcome], [(0, 6, 1)]


@pytest.mark.parametrize("button_inside", [True, False])
def test_a_form_in_a_scroll_view_keeps_its_fields_and_its_submit(button_inside):
    screens, taps = _signup(button_inside)
    _, _, fm = _built(screens, taps)
    page = fm.pages[0]
    assert not any(e.collection for e in page.elements)
    roles = {e.key: e.role for e in page.elements}
    assert {roles.get(k) for k in ("full_name", "email", "password")} == {"input"}, roles
    assert roles.get("sign_up") == "tap", roles
    enters = {c.element for sc in fm.scenarios for c in sc.calls if c.op == "enter"}
    assert enters == {"full_name", "email", "password"}
    assert not any("no stable locator" in (sc.skip or "") for sc in fm.skipped), [sc.skip for sc in fm.skipped]


def test_a_menu_in_a_recycler_view_is_no_list_and_its_screens_keep_their_names():
    p = "com.example.app:id/"
    settings = [
        _el("android.widget.FrameLayout", f"{p}root", bounds=(0, 0, 1080, 2000)),
        _el("android.widget.TextView", "", "Settings", bounds=(40, 40, 400, 110), parent=0),
        _el(
            "androidx.recyclerview.widget.RecyclerView",
            f"{p}recycler_view",
            bounds=(0, 150, 1080, 2000),
            parent=0,
            scrollable=True,
        ),
    ]
    for n, name in enumerate(["Notifications", "Privacy", "Storage", "About"]):
        top = 150 + n * 200
        row = len(settings)
        settings.append(_el("android.widget.LinearLayout", "", "", "", True, (0, top, 1080, top + 200), 2))
        settings.append(
            _el("android.widget.TextView", f"{p}title", name, "", False, (40, top + 60, 800, top + 140), row)
        )

    def detail(title):
        return [
            _el("android.widget.FrameLayout", f"{p}root", bounds=(0, 0, 1080, 2000)),
            _el("android.widget.ImageButton", "", "", "Navigate up", True, (0, 0, 150, 150), 0),
            _el("android.widget.TextView", "", title, bounds=(160, 40, 600, 110), parent=0),
            _el("android.widget.Switch", f"{p}{title.lower()}_switch", "", "", True, (900, 300, 1040, 380), 0),
        ]

    _, _, fm = _built([settings, detail("Notifications"), detail("Privacy")], taps=[(0, 3, 1), (0, 5, 2)])
    assert [p.title for p in fm.pages] == ["Settings", "Notifications", "Privacy"]
    assert not any(e.collection for p in fm.pages for e in p.elements)


def test_topic_toggles_beside_layout_of_their_class_are_a_collection_of_their_own():
    # F10 (NIA For You): each topic row holds a clickable title and a clickable toggle View (its
    # content-desc the topic) beside non-clickable Views of the same class.
    e = [_el("android.view.View", "forYou:topicSelection", bounds=(0, 500, 1080, 1200), scrollable=True)]
    for n, topic in enumerate(["Headlines", "UI", "Compose"]):
        top = 600 + n * 190
        row = len(e)
        e.append(_el("android.view.View", "", bounds=(60, top, 920, top + 150), parent=0))
        e.append(_el("android.view.View", "", bounds=(100, top + 10, 230, top + 140), parent=row))
        e.append(_el("android.widget.TextView", "", topic, "", True, (270, top + 50, 730, top + 100), row))
        e.append(_el("android.view.View", "", "", topic, True, (800, top + 40, 870, top + 110), row))
    _, _, fm = _built([e])
    lists = {x.key: x.selector.value for x in fm.pages[0].elements if x.collection}
    assert lists == {
        "for_you_topic_selection": '//*[@resource-id="forYou:topicSelection"]//android.widget.TextView',
        "for_you_topic_selection_view": (
            '//*[@resource-id="forYou:topicSelection"]//*[@class="android.view.View" and @clickable="true"]'
        ),
    }
    assert not any(t in v for v in _locators(fm) for t in ("Headlines", "UI", "Compose"))


# --- NetNewsWire: table cells showing counts, one a pixel taller ---------------------------------


def _nnw_feeds():
    e = [
        _el("NavigationBar", "Feeds", bounds=(0, 60, 402, 110), platform="ios"),  # 0
        _el("StaticText", "Feeds", "Feeds", "Feeds", bounds=(16, 70, 200, 100), parent=0, platform="ios"),  # 1
        _el("Table", bounds=(0, 110, 402, 800), platform="ios"),  # 2
    ]
    for n, (feed, count) in enumerate([("Daring Fireball", 48), ("Julia Evans", 20), ("Michael Tsai", 100)]):
        top = 120 + n * 51
        label = f"{feed} {count} unread"
        cell = len(e)
        e.append(_el("Cell", label, "", label, True, (16, top, 386, top + 51 + (n == 2)), 2, "ios"))
        e.append(
            _el("StaticText", str(count), str(count), str(count), False, (340, top + 10, 380, top + 40), cell, "ios")
        )
    return e


def test_table_cells_are_one_collection_whatever_their_rounding():
    _, _, fm = _built([_nnw_feeds()], platform="ios")
    page = fm.pages[0]
    assert [e.selector.value for e in page.elements if e.collection] == ['//*[@type="XCUIElementTypeCell"]']
    assert not any("unread" in v for v in _locators(fm))


def test_a_single_result_is_located_by_its_type_never_by_the_text_it_shows():
    # NNW-4: one search result, its accessibility id the article's text.
    text = "Unread, Manton Reece, , For a minor update, iOS 27.3 broke a couple things, 27 Dec 2026"
    results = [
        _el("Other", "scopeBar", bounds=(0, 60, 402, 110), platform="ios"),
        _el("Table", bounds=(0, 110, 402, 800), platform="ios"),
        _el("Cell", text, "", text, True, (0, 120, 402, 220), 1, "ios"),
        _el(
            "Other",
            "On My iPhone 404 unread Expanded",
            "",
            "On My iPhone 404 unread Expanded",
            bounds=(16, 230, 386, 260),
            platform="ios",
        ),
    ]
    _, _, fm = _built([results], platform="ios")
    lists = [e for e in fm.pages[0].elements if e.collection]
    assert [e.selector.value for e in lists] == ['//*[@type="XCUIElementTypeCell"]']
    assert not any("Manton" in v or "unread" in v for v in _locators(fm)), _locators(fm)


def test_a_heading_that_repeats_a_rows_name_still_names_its_screen():
    # A feed opened from its row is headed by the feed's name: a name, as a settings row's
    # "Privacy" heads the Privacy screen. It is never renamed "<list> item".
    article = [
        _el("NavigationBar", "Daring Fireball", bounds=(0, 60, 402, 110), platform="ios"),
        _el(
            "StaticText",
            "Daring Fireball",
            "Daring Fireball",
            "Daring Fireball",
            bounds=(16, 70, 300, 100),
            parent=0,
            platform="ios",
        ),
        _el("Button", "Share", "", "Share", True, (340, 70, 390, 100), platform="ios"),
    ]
    feeds = _nnw_feeds()
    feeds.append(
        _el(
            "StaticText",
            "Daring Fireball",
            "Daring Fireball",
            "Daring Fireball",
            bounds=(64, 125, 300, 150),
            parent=3,
            platform="ios",
        )
    )
    _, _, fm = _built([feeds, article], taps=[(0, 3, 1)], platform="ios")
    assert [p.title for p in fm.pages] == ["Feeds", "Daring Fireball"]


def test_the_details_a_lists_items_open_are_one_page_named_by_its_root_not_the_record():
    # PER-ROW-LOCATORS follow-up: AAPL's, NVDA's and BTC's detail screens are one screen (asset.root)
    # headed by the ticker tapped — the record, not a name.
    tickers = [("AAPL", "$212.40", "Apple Inc."), ("NVDA", "$131.20", "NVIDIA Corp."), ("BTC", "$97,010.00", "Bitcoin")]
    markets = _markets([(t, price) for t, price, _ in tickers])
    screens = [markets] + [_asset(t, name) for t, _, name in tickers]
    taps = [(0, 5 + 3 * n, n + 1) for n in range(3)]
    _, _, fm = _built(screens, taps)
    assert [p.name for p in fm.pages] == ["Markets", "Asset"]
    asset = fm.page("Asset")
    assert asset.identity == "asset_root"
    assert fm.pages[0].element("markets_asset").targets == {0: "Asset", 1: "Asset", 2: "Asset"}
    keys = [e.key for e in asset.elements]
    assert "asset_symbol" in keys  # shows each record's own name: named by its id
    assert not any(t in v for v in _locators(fm) for t in ("AAPL", "NVDA", "BTC", "Apple", "NVIDIA"))
    assert not any(re.search(r"aapl|nvda|btc|apple|nvidia", k) for k in keys + [sc.name for sc in fm.scenarios])


# --- AntennaPod: layout chrome, tab labels, cut names, data identities --------------------------


def _ap_screen(title, extra):
    nav = [
        _el("android.widget.FrameLayout", "de.example:id/drawer_layout", bounds=(0, 0, 1080, 2220)),  # 0
        _el("android.widget.FrameLayout", "de.example:id/main_content_view", bounds=(0, 0, 1080, 2220), parent=0),
        _el("android.widget.TextView", "", title, bounds=(40, 100, 600, 180), parent=1),  # 2
        _el("android.view.ViewGroup", "de.example:id/bottomNavigationView", bounds=(0, 2000, 1080, 2150), parent=1),
    ]
    for n, tab in enumerate(["Home", "Queue", "Inbox"]):
        x = n * 360
        item = len(nav)
        nav.append(
            _el(
                "android.widget.FrameLayout",
                f"de.example:id/nav_{tab.lower()}",
                "",
                tab,
                tab != title,
                (x, 2000, x + 360, 2150),
                3,
            )
        )
        nav.append(
            _el(
                "android.widget.ImageView",
                "de.example:id/navigation_bar_item_icon_view",
                bounds=(x + 150, 2010, x + 210, 2070),
                parent=item,
            )
        )
        nav.append(
            _el(
                "android.widget.TextView",
                "de.example:id/navigation_bar_item_small_label_view",
                tab,
                bounds=(x + 120, 2080, x + 240, 2120),
                parent=item,
            )
        )
    return nav + extra


def _antennapod():
    home = _ap_screen(
        "Home",
        [
            _el(
                "android.widget.TextView",
                "de.example:id/welcome",
                "Welcome to the app",
                bounds=(40, 400, 1040, 480),
                parent=1,
            )
        ],
    )
    queue = _ap_screen(
        "Queue",
        [
            _el(
                "android.widget.TextView",
                "de.example:id/info_bar",
                "0 episodes • 0 minutes left",
                bounds=(40, 200, 1040, 260),
                parent=1,
            ),
            _el(
                "android.widget.TextView",
                "de.example:id/navigation_bar_item_content_container_title",
                "Up next",
                bounds=(40, 300, 1040, 360),
                parent=1,
            ),
        ],
    )
    inbox = _ap_screen(
        "Inbox",
        [
            _el(
                "android.widget.TextView",
                "de.example:id/empty",
                "No new episodes",
                bounds=(40, 400, 1040, 480),
                parent=1,
            )
        ],
    )
    return [home, queue, inbox], [(0, 6, 1), (1, 9, 2)]


def test_layout_every_screen_has_and_tab_labels_are_no_locators():
    screens, taps = _antennapod()
    _, _, fm = _built(screens, taps)
    for page in fm.pages:
        keys = [e.key for e in page.elements]
        assert "drawer_layout" not in keys and "main_content_view" not in keys, (page.name, keys)
        assert not any(k.startswith("navigation_bar_item_icon_view") for k in keys), (page.name, keys)
        # The label inside each tab is not a second element beside the tab.
        assert not any(
            e.selector.value.endswith("small_label_view") or 'small_label_view"' in e.selector.value
            for e in page.elements
        ), (page.name, keys)


def test_names_are_cut_between_words_and_never_from_a_count():
    assert _element_key(_el("android.widget.TextView", "x:id/navigation_bar_item_content_container")) == (
        "navigation_bar_item_content"
    )
    assert _element_key(_el("Cell", "Today 14 unread", "", "Today 14 unread", True, platform="ios"), "ios") == "today"
    assert _element_key(_el("android.widget.TextView", "x:id/info_bar", "0 episodes • 0 minutes left")) == "info_bar"
    assert _looks_like_data("0 episodes • 0 minutes left")


# --- Wonderous: no heading, no id — a page is not named after a button --------------------------


def test_a_screen_without_a_heading_is_not_named_after_a_way_off_it():
    menu = [
        _el("android.widget.FrameLayout", "android:id/content", bounds=(0, 0, 1080, 2154)),
        _el("android.widget.Button", "", "", "back", True, (44, 88, 176, 220)),
        _el("android.widget.Button", "", "", "简体中文", True, (791, 84, 1036, 224)),
    ]
    home = [
        _el("android.widget.FrameLayout", "android:id/content", bounds=(0, 0, 1080, 2154)),
        _el("android.widget.Button", "", "", "Open main menu", True, (44, 88, 176, 220)),
    ]
    _, _, fm = _built([home, menu], taps=[(0, 1, 1)])
    names = {p.name for p in fm.pages}
    # Nothing on either names it — the menu is named by what opened it ("Open main menu"), never
    # the screen holding that way off it (WND-5).
    assert names == {"Screen1", "MainMenu"}, names
    assert all(e.key != "generated" for p in fm.pages for e in p.elements)


def test_a_carousels_value_names_no_screen_and_is_no_check():
    # WND-5/WND-6: a Flutter carousel — its pager (a SeekBar) labelled by the wonder shown, a
    # button and a position quoting it. Swiped once, all three read otherwise.
    home = [
        _el("android.widget.FrameLayout", "android:id/content", bounds=(0, 0, 1080, 2154)),
        _el("android.widget.Button", "", "", "Open main menu", True, (44, 88, 176, 220)),
        _el("android.widget.SeekBar", "", "", "the\nGreat Wall", True, (73, 1533, 1007, 1736)),
        _el("android.view.View", "", "", "wonder 1 of 8.", False, (0, 1802, 1080, 1885)),
        _el("android.widget.Button", "", "", "Explore details about The Great Wall.", True, (471, 1868, 609, 2088)),
    ]
    _, _, fm = _built([home])
    assert fm.pages[0].name == "Screen1"
    labelled = {e.label: e for e in fm.pages[0].elements}
    for label in ("the\nGreat Wall", "wonder 1 of 8.", "Explore details about The Great Wall."):
        assert not labelled[label].assertable, label  # still tappable, never a check
    checks = {c.element for sc in fm.scenarios for c in sc.calls if c.op == "has"}
    assert not checks & {e.key for e in labelled.values() if not e.assertable}


def test_a_compose_screen_without_ids_is_named_by_its_first_control_and_one_page():
    # F6: Compose with no testTags — a control-only login, its "Show password" toggle flipping the
    # screen in place both ways.
    def login(shown):
        return [
            _el("android.view.View", bounds=(0, 0, 1080, 2000)),
            _el("android.widget.EditText", "", "Email", "", True, (40, 400, 1040, 520), 0),
            _el("android.widget.EditText", "", "secret" if shown else "••••••", "", True, (40, 560, 900, 680), 0),
            _el(
                "android.view.View",
                "",
                "",
                "Hide password" if shown else "Show password",
                True,
                (920, 580, 1040, 660),
                0,
            ),
            _el("android.widget.Button", "", "Sign in", "", True, (40, 760, 1040, 880), 0),
        ]

    hidden, shown = login(False), login(True)
    result = CrawlResult()
    result.screens["s0"] = CrawlScreen("s0", hidden)
    result.screens["s1"] = CrawlScreen("s1", shown)
    result.transitions += [Transition("s0", hidden[3], "s1"), Transition("s1", shown[3], "s0")]
    fm = build_framework_model(result, build_test_model(result, _APP), _APP)
    assert [(p.name, p.title) for p in fm.pages] == [("Email", "Email")]
    assert not any(re.search(r"screen_[0-9a-f]{2,}|screen_s\d", sc.name) for sc in fm.scenarios), [
        sc.name for sc in fm.scenarios
    ]


def test_a_locator_that_finds_nothing_in_its_own_source_is_no_page_locator():
    # F9: an accessibility id with a trailing space ("Smart Feeds Expanded ") is located without it.
    feeds = [
        _el("NavigationBar", "Feeds", bounds=(0, 60, 402, 110), platform="ios"),
        _el("StaticText", "Feeds", "Feeds", "Feeds", bounds=(16, 70, 200, 100), parent=0, platform="ios"),
        _el("Other", "Smart Feeds Expanded ", "", "Smart Feeds Expanded ", bounds=(16, 187, 386, 224), platform="ios"),
    ]
    result, _, fm = _built([feeds], platform="ios")
    owned = _owned(result.screens["s0"], _APP)
    for e in fm.pages[0].elements:
        hits = resolve(e.selector, [*owned, *owned.hidden], "ios")
        assert hits is None or len(hits) == 1, (e.key, e.selector.value)


# --- the locator matcher the proofs rest on --------------------------------------------------------


def test_locator_check_evaluates_prefixes_scopes_and_nesting():
    rows = _android_home()
    hits = resolve(
        _xpath('//*[starts-with(@resource-id, "home.activity.") and @class="android.view.View"]'), rows, "android"
    )
    assert [e.resource_id for e in hits] == ["home.activity.t01", "home.activity.t02", "home.activity.t03"]
    topics = _nia_interests()
    titles = resolve(_xpath('//*[@resource-id="interests:topics"]//android.widget.TextView'), topics, "android")
    assert [e.text for e in titles] == ["Headlines", "UI", "Compose"]
    home = _ap_screen("Home", [])
    title = resolve(_xpath('//*[@resource-id="de.example:id/main_content_view"]//*[@text="Home"]'), home, "android")
    assert len(title) == 2  # the heading and the tab's label: both inside the content view
    tab = resolve(_xpath('//*[@resource-id="de.example:id/nav_home"]//*[@text="Home"]'), home, "android")
    assert [e.resource_id for e in tab] == ["de.example:id/navigation_bar_item_small_label_view"]


def _xpath(value):
    from framework.codegen.ir import Selector

    return Selector(SelectorStrategy.XPATH, value)
