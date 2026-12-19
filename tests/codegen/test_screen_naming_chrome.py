"""Screens are named after what they are, not after the app chrome every screen shares.

A live Compose crawl of a banking app named EVERY screen "Home" (``home2_page.py``,
``test_home_notifications_bell_opens_home2``, "The journey from Home through Home to Home"):
the app-bar title "Home" — and, under a pushed screen, the Home screen still in the tree —
was the first title-like text on all of them. These tests pin the fix: text shared by most
screens is chrome, a screen's own root container (``notifications.root``) scopes its title,
and a value (amount, count, date, emoji) never names a screen or a locator.
"""

import pytest

from framework.codegen.framework_model import _element_key, build_framework_model
from framework.crawler.app_crawler import CrawlElement, CrawlResult, CrawlScreen
from framework.crawler.models import Transition
from framework.crawler.to_codegen import _chrome, _screen_title, build_test_model


@pytest.fixture(autouse=True)
def _heuristic_only(monkeypatch):
    monkeypatch.setenv("MOBISCOUT_ML_AUTOTRAIN", "0")
    monkeypatch.setenv("MOBISCOUT_ML_MODEL", "/nonexistent.pkl")


def _el(text="", rid="", clk=False, bounds=(0, 200, 1080, 300), cls="android.widget.TextView", desc=""):
    return CrawlElement(
        resource_id=rid,
        text=text,
        content_desc=desc,
        class_name=cls,
        clickable=clk,
        bounds=bounds,
        package="com.x",
    )


def _tap(rid, text="", bounds=(0, 1000, 1080, 1100)):
    return _el(text=text, rid=rid, clk=True, bounds=bounds, cls="android.widget.Button")


def _result(*screens, taps=()):
    result = CrawlResult()
    for fp, elements in screens:
        result.screens[fp] = CrawlScreen(fp, elements)
    for src, element, dst in taps:
        result.transitions.append(Transition(src, element, dst))
    return result


def _page_names(result):
    model = build_test_model(result, "com.x")
    return [p.name for p in build_framework_model(result, model, "com.x").pages]


# A static app bar — the same title and build badge on every screen but the passcode gate.
def _app_bar():
    return [
        _el("Home", bounds=(55, 121, 561, 219)),
        _tap("build.badge", "sandbox · 1.0 · clean", (561, 104, 1025, 236)),
    ]


def _flat_crawl():
    """No root container ids: only cross-screen frequency can tell the app bar is chrome."""
    bell, see_all, markets = _tap("home.notificationsBell"), _tap("home.seeAll", "See all"), _tap("tab.markets")
    entry = _app_bar() + [_el("Total balance"), _el("€17,379.28", rid="home.totalBalance"), bell, see_all, markets]
    notifications = _app_bar() + [_el("Notifications"), _el("Transfer received"), _tap("notifications.row.n1")]
    transactions = _app_bar() + [_el("Transactions"), _el("4 transactions"), _tap("transactions.searchField")]
    passcode = [_el("Enter passcode"), _tap("auth.passcodeSubmit", "Unlock")]
    return _result(
        ("entry", entry),
        ("notifications", notifications),
        ("transactions", transactions),
        ("passcode", passcode),
        taps=[("entry", bell, "notifications"), ("entry", see_all, "transactions"), ("entry", markets, "passcode")],
    )


def _rooted_crawl():
    """ChaosBank's shape: each screen has its own ``*.root``/``*.gate`` container, and a screen
    pushed over Home keeps Home's root and header in the tree (clipped to a strip on top)."""
    home_root = _el(rid="home.root", bounds=(0, 66, 1080, 1934), cls="android.widget.ScrollView")
    strip = _el(rid="home.root", bounds=(0, 66, 1080, 132), cls="android.widget.ScrollView")
    under = [strip, _el("Home", bounds=(143, 121, 561, 132))]
    bell, see_all, markets = _tap("home.notificationsBell"), _tap("home.seeAll", "See all"), _tap("tab.markets")
    entry = [home_root, _el("Home", bounds=(55, 121, 561, 219)), _el("€17,379.28", rid="home.totalBalance")]
    entry += [bell, see_all, markets]
    notifications = under + [
        _el(rid="notifications.root", bounds=(0, 132, 1080, 2220), cls="android.widget.ScrollView"),
        _el("Notifications", bounds=(55, 160, 600, 240)),
        _tap("notifications.row.n1", bounds=(0, 300, 1080, 400)),
    ]
    transactions = under + [
        _el(rid="transactions.root", bounds=(0, 132, 1080, 2220), cls="android.widget.ScrollView"),
        _el("Transactions", bounds=(55, 160, 600, 240)),
        _tap("transactions.searchField", bounds=(0, 300, 1080, 400)),
    ]
    passcode = [
        _el(rid="auth.gate", bounds=(0, 0, 1080, 2220), cls="android.view.View"),
        _el("Enter passcode", bounds=(100, 500, 900, 600)),
        _tap("auth.passcodeSubmit", "Unlock", bounds=(100, 900, 900, 1000)),
    ]
    return _result(
        ("entry", entry),
        ("notifications", notifications),
        ("transactions", transactions),
        ("passcode", passcode),
        taps=[("entry", bell, "notifications"), ("entry", see_all, "transactions"), ("entry", markets, "passcode")],
    )


def test_an_app_bar_title_most_screens_share_names_none_of_them():
    names = _page_names(_flat_crawl())
    assert {"Notifications", "Transactions", "EnterPasscode"} <= set(names), names
    assert not any(n.startswith("Home") for n in names), names


def test_a_screen_root_container_scopes_its_title_so_home_stays_home():
    assert _page_names(_rooted_crawl()) == ["Home", "Notifications", "Transactions", "EnterPasscode"]


@pytest.mark.parametrize("crawl", [_flat_crawl, _rooted_crawl])
def test_test_names_and_journeys_name_the_screen_reached(crawl):
    cases = build_test_model(crawl(), "com.x").cases
    names = {c.name for c in cases}
    assert "notifications_screen_shows_expected_controls" in names, sorted(names)
    assert "transactions_screen_shows_expected_controls" in names, sorted(names)
    tapping = {c.name for c in cases if c.name.startswith("tapping_")}
    assert any(n.endswith("_opens_notifications") for n in tapping), sorted(tapping)
    assert any(n.endswith("_opens_transactions") for n in tapping), sorted(tapping)
    stories = [c.description for c in cases]
    assert not any("opens the home screen" in s for s in stories), stories


def test_a_root_container_id_names_a_screen_with_no_heading():
    owned = [
        _el(rid="settings.root", bounds=(0, 0, 1080, 2220), cls="android.view.View"),
        _el("€4.80", bounds=(0, 200, 500, 300)),
        _tap("settings.save", "Save", bounds=(0, 900, 500, 1000)),
    ]
    assert _screen_title(owned) == "Settings"


def test_amounts_counts_dates_and_emoji_never_title_a_screen():
    values = ["€17,379.28", "3", "🔔", "4 transactions", "8 Jul · 19:40", "+€69.52 · +0.40% today", "Tuesday 8 Jul"]
    owned = [_el(v, bounds=(0, 100 * i, 1080, 100 * i + 80)) for i, v in enumerate(values)]
    owned.append(_el("Review order", rid="flow.review", clk=True, cls="android.widget.Button"))
    assert _screen_title(owned) == "Review order"
    result = _result(("a", owned), ("b", [_el("Profile"), _tap("profile.edit", "Edit")]))
    assert _page_names(result) == ["ReviewOrder", "Profile"]


def test_chrome_needs_most_of_at_least_three_screens():
    two = _result(("a", [_el("Account"), _tap("a.x", "X")]), ("b", [_el("Account"), _tap("b.y", "Y")]))
    assert _chrome(two, "com.x") == frozenset()  # two screens sharing a title is not chrome
    chrome = _chrome(_flat_crawl(), "com.x")
    assert {("text", "Home"), ("control", "sandbox · 1.0 · clean")} <= chrome
    assert not {v for _, v in chrome} & {"Notifications", "Transactions", "Enter passcode"}


def test_a_tab_on_every_screen_does_not_unname_the_screen_it_opens():
    # The tab bar ("Home", "Markets", "Portfolio") is chrome; each screen's heading of the
    # same name is not — it is a heading on one screen, not a control on all of them.
    def screen(title):
        tabs = [_tap(f"tab.{t.lower()}", t, bounds=(i * 360, 2100, i * 360 + 360, 2200)) for i, t in enumerate(_TABS)]
        return [_el(title, bounds=(55, 121, 561, 219)), _el(f"{title} overview", bounds=(55, 300, 900, 380))] + tabs

    result = _result(*((t.lower(), screen(t)) for t in _TABS))
    assert _page_names(result) == ["Home", "Markets", "Portfolio"]


_TABS = ["Home", "Markets", "Portfolio"]


def test_a_button_named_like_the_screen_it_opens_does_not_unname_it():
    # Home has buttons "Accounts" / "Cards" to the screens titled so: two screens of three
    # show each word, but as a control on one and a heading on the other — not chrome.
    home = [_el("Home"), _tap("to_acc", "Accounts"), _tap("to_cards", "Cards")]
    accounts = [_el("Accounts"), _el("$1,234.00", rid="balance")]
    cards = [_el("Cards"), _tap("see_acc", "See accounts"), _tap("go_home", "Back home")]
    result = _result(("home", home), ("accounts", accounts), ("cards", cards))
    assert _page_names(result) == ["Home", "Accounts", "Cards"]


@pytest.mark.parametrize(
    "text, rid, key",
    [
        ("€17,379.28", "home.totalBalance", "home_total_balance"),
        ("+€69.52 · +0.40% today", "home.todayChange", "home_today_change"),
        ("3", "home.notificationsBadge", "home_notifications_badge"),
        ("🔔", "home.bellIcon", "home_bell_icon"),
        ("€17,379.28", "", "e_17_379_28"),  # no id to fall back on: unchanged
        ("OK", "dialog.confirm", "ok"),  # a real label keeps naming its locator
    ],
)
def test_a_value_locator_is_keyed_by_its_id(text, rid, key):
    assert _element_key(_el(text, rid=rid)) == key


@pytest.mark.parametrize("crawl", [_flat_crawl, _rooted_crawl])
def test_the_renamed_pom_kit_runs_green(crawl, tmp_path):
    from tests.codegen.test_kit_execution import _emit_pom_kit, _fake_app, _run_pytest

    result = crawl()
    kit = _emit_pom_kit(result, tmp_path)
    assert (kit / "pages" / "notifications_page.py").is_file(), sorted(p.name for p in (kit / "pages").iterdir())
    proc = _run_pytest(kit, _fake_app(result, "com.x"))
    assert proc.returncode == 0, f"renamed POM kit failed against a healthy app:\n{proc.stdout}\n{proc.stderr}"
