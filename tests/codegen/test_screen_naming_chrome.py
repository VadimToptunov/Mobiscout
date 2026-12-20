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
from framework.crawler.to_codegen import _chrome, _looks_like_data, _screen_title, build_test_model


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


# --- Regressions vs master the chrome heuristic must not cause (review of #648) ---------------


def _edit(rid, bounds):
    return _el(rid=rid, clk=True, bounds=bounds, cls="android.widget.EditText")


def _case_names(result):
    return [c.name for c in build_test_model(result, "com.x").cases]


def test_state_variants_of_one_screen_do_not_make_its_title_chrome():
    # A login form before and after a failed submit is one screen recorded twice: its heading
    # is on 2 of 3 screens only because of that, not because every screen shares it.
    def login(extra=()):
        return [
            _el("Sign in", bounds=(0, 100, 1080, 200)),
            _edit("com.x:id/username", (0, 400, 1080, 500)),
            _edit("com.x:id/password", (0, 600, 1080, 700)),
            _tap("com.x:id/login", "Log in", (0, 900, 1080, 1000)),
        ] + list(extra)

    plain, failed = login(), login([_el("Wrong password", rid="com.x:id/error", bounds=(0, 750, 1080, 800))])
    home = [_el("Dashboard", bounds=(0, 100, 1080, 200)), _tap("com.x:id/logout", "Log out")]
    result = _result(
        ("login", plain),
        ("login_err", failed),
        ("home", home),
        taps=[("login", plain[3], "home"), ("login", plain[3], "login_err")],
    )
    assert _page_names(result) == ["SignIn", "SignIn2", "Dashboard"]
    names = _case_names(result)
    assert "rejects_invalid_input_on_sign_in" in names, names
    assert not any("wrong_password" in n or "username" in n for n in names), names


def test_a_toolbar_title_outside_the_screen_root_still_names_it():
    # Single-activity app: the activity Toolbar holds each destination's title, outside the
    # fragment root (``orders_screen``), whose rows carry a "Pending" status.
    def screen(title, root, rows):
        els = [
            _el(title, rid="com.x:id/toolbar_title", bounds=(0, 60, 1080, 160)),
            _el(rid=f"com.x:id/{root}", cls="android.widget.FrameLayout", bounds=(0, 200, 1080, 2200)),
        ]
        for i, row in enumerate(rows):
            els.append(_tap("com.x:id/row", row, bounds=(0, 300 + i * 120, 1080, 400 + i * 120)))
            els.append(_el("Pending", rid="com.x:id/status", bounds=(800, 300 + i * 120, 1080, 400 + i * 120)))
        return els

    result = _result(
        ("o", screen("Order history", "orders_screen", ["Coffee beans", "Tea set"])),
        ("p", screen("Payment methods", "payments_screen", ["Visa", "Mastercard"])),
    )
    assert _page_names(result) == ["OrderHistory", "PaymentMethods"]


def test_a_control_whose_id_ends_like_a_root_is_not_the_screen_root():
    android = [
        _el("Orders", bounds=(0, 100, 1080, 200)),
        _el("Order A", rid="com.x:id/row", bounds=(0, 300, 1080, 400)),
        _tap("com.x:id/btn_next_page", "Next", (0, 1800, 1080, 1900)),
    ]
    assert _screen_title(android) == "Orders"
    ios = [
        _el("Payment sent", cls="XCUIElementTypeStaticText", bounds=(0, 100, 390, 150)),
        _el(
            rid="goToHomeScreen", desc="Back to home", clk=True, cls="XCUIElementTypeButton", bounds=(20, 700, 370, 750)
        ),
    ]
    assert _screen_title(ios) == "Payment sent"


def test_a_full_screen_clickable_does_not_make_headings_controls():
    # Compose ``Modifier.clickable { clearFocus() }`` on the body: every heading lies inside a
    # clickable, yet "Home" the heading is still not the "Home" tab every screen shows.
    tabs = [
        _tap(f"com.x:id/tab_{n.lower()}", n, bounds=(i * 360, 2200, i * 360 + 360, 2300))
        for i, n in enumerate(["Home", "Cards", "Profile"])
    ]

    def screen(name, body):
        return [
            _el(cls="android.view.View", clk=True, bounds=(0, 0, 1080, 2150)),
            _el(name, bounds=(0, 100, 1080, 200)),
            _tap(f"com.x:id/{body}", body.replace("_", " ").capitalize(), bounds=(0, 500, 1080, 600)),
        ] + tabs

    result = _result(
        ("h", screen("Home", "send_money")),
        ("c", screen("Cards", "freeze_card")),
        ("p", screen("Profile", "edit_details")),
        taps=[("h", tabs[1], "c"), ("h", tabs[2], "p")],
    )
    assert _page_names(result) == ["Home", "Cards", "Profile"]
    names = _case_names(result)  # test names come from the same title as the page classes
    assert {"tapping_cards_opens_cards", "tapping_profile_opens_profile"} <= set(names), names


def test_chrome_inside_every_full_window_root_is_still_chrome():
    def screen(root, heading, btn):
        return [
            _el(rid=root, cls="android.view.View", bounds=(0, 0, 1080, 2400)),
            _el("Home", bounds=(55, 121, 561, 219)),
            _el(heading, bounds=(0, 300, 1080, 400)),
            _tap(btn, btn.split(".")[-1], bounds=(0, 1000, 1080, 1100)),
        ]

    result = _result(
        ("a", screen("home.root", "Total balance", "home.seeAll")),
        ("b", screen("notifications.root", "Notifications", "n.markRead")),
        ("c", screen("transactions.root", "Transactions", "t.filter")),
        ("d", screen("cards.root", "Cards", "c.freeze")),
    )
    assert _page_names(result) == ["TotalBalance", "Notifications", "Transactions", "Cards"]


def test_keypad_digits_sharing_one_id_keep_their_digit_keys():
    keys = [_tap("com.x:id/key", d, bounds=(i * 100, 1500, i * 100 + 90, 1600)) for i, d in enumerate("1234567890")]
    result = _result(("pad", [_el("Enter passcode", bounds=(0, 100, 1080, 200))] + keys))
    page = build_framework_model(result, build_test_model(result, "com.x"), "com.x").pages[0]
    assert [e.key for e in page.elements if e.role == "tap"] == [f"e_{d}" for d in "1234567890"]


def test_wizard_step_titles_name_their_screens():
    def step(n):
        return [
            _el(f"Step {n} of 3", bounds=(0, 100, 1080, 200)),
            _edit(f"com.x:id/field{n}", (0, 400, 1080, 500)),
            _tap("com.x:id/cont", "Continue", (0, 900, 1080, 1000)),
        ]

    assert _page_names(_result(("a", step(1)), ("b", step(2)))) == ["Step1Of3", "Step2Of3"]


def test_a_load_more_button_or_list_row_root_does_not_scope_the_title():
    heading = _el("Transactions", rid="com.x:id/toolbar_title", bounds=(0, 100, 1080, 200))
    row = _el("Coffee shop", rid="com.x:id/merchant", bounds=(0, 300, 1080, 400))
    more = _tap("com.x:id/next_page", "Load more", bounds=(0, 1800, 1080, 1900))
    assert _screen_title([heading, row, more]) == "Transactions"
    listing = [heading]
    for i, name in enumerate(["Coffee shop", "Bookstore", "Grocer"]):
        y = 300 + i * 100
        listing.append(
            _el(rid="com.x:id/item_root", clk=True, bounds=(0, y, 1080, y + 100), cls="android.widget.LinearLayout")
        )
        listing.append(_el(name, rid="com.x:id/merchant", bounds=(10, y + 10, 1000, y + 90)))
    assert _screen_title(listing) == "Transactions"


def test_a_tab_bar_root_after_the_screen_root_does_not_name_the_screen():
    def tab_bar():
        bar = [_el(rid="tabBar.root", bounds=(0, 2000, 1080, 2200), cls="android.view.ViewGroup")]
        for i, n in enumerate(["Home", "Cards", "Profile"]):
            bar.append(_tap(f"tab.{n.lower()}", "", (i * 360, 2000, i * 360 + 360, 2200)))
            bar.append(_el(n, bounds=(i * 360 + 10, 2100, i * 360 + 350, 2190)))
        return bar

    def screen(root, heading, rid, label):
        return [
            _el(rid=root, bounds=(0, 0, 1080, 2000), cls="android.view.ViewGroup"),
            _el(heading, bounds=(0, 100, 1080, 200)),
            _tap(rid, label, (0, 500, 1080, 600)),
        ] + tab_bar()

    home = screen("home.root", "Total balance", "home.send", "Send money")
    cards = screen("cards.root", "My cards", "cards.add", "Add card")
    assert _page_names(_result(("home", home), ("cards", cards), taps=[("home", home[5], "cards")])) == [
        "TotalBalance",
        "MyCards",
    ]


def test_the_screen_overlays_sit_on_keeps_its_name():
    # A dialog and a bottom sheet keep Settings in the tree: Settings' own heading is on 3 of 3
    # screens, yet it is the Settings screen's name, not chrome.
    def settings():
        return [
            _el("Settings", rid="com.x:id/title", bounds=(0, 100, 1080, 200)),
            _tap("com.x:id/language", "Language", (0, 300, 1080, 400)),
            _tap("com.x:id/delete_account", "Delete account", (0, 500, 1080, 600)),
        ]

    main = settings()
    dialog = settings() + [
        _el("Delete account?", rid="android:id/alertTitle", bounds=(100, 800, 980, 900)),
        _tap("android:id/button1", "Delete", (600, 1000, 980, 1100)),
    ]
    sheet = settings() + [
        _el("Choose language", rid="com.x:id/sheet_title", bounds=(0, 1200, 1080, 1300)),
        _tap("com.x:id/lang_en", "English", (0, 1400, 1080, 1500)),
    ]
    result = _result(
        ("settings", main),
        ("dialog", dialog),
        ("sheet", sheet),
        taps=[("settings", main[2], "dialog"), ("settings", main[1], "sheet")],
    )
    assert _page_names(result)[0] == "Settings"
    assert "settings_screen_shows_expected_controls" in _case_names(result)


def test_a_keypad_key_is_keyed_by_its_digit_not_its_position():
    keys = [_tap("com.x:id/keypad_key", d, (0, 1000 + i * 10, 100, 1010 + i * 10)) for i, d in enumerate("1234567890")]
    assert [_element_key(k) for k in keys] == [f"e_{d}" for d in "1234567890"]


@pytest.mark.parametrize("title", ["Step 1 of 3", "Level 2 verification", "Tier 1 account", "Section 5"])
def test_a_title_with_a_number_in_it_is_still_a_name(title):
    owned = [_el(title, bounds=(0, 100, 1080, 200)), _tap("com.x:id/continue_btn", "Continue", (0, 900, 1080, 1000))]
    assert _screen_title(owned) == title
    assert not _looks_like_data(title)


@pytest.mark.parametrize(
    "text, data",
    [
        ("iPhone 15", False),
        ("Level 2", False),
        ("2FA", False),
        ("Web3", False),
        ("€4.80", True),
        ("4 transactions", True),
        ("Today 19:40", True),
        ("Tuesday 8 Jul", True),
        ("May 2024", True),
        ("12", True),
    ],
)
def test_names_with_numbers_are_names_and_values_are_data(text, data):
    assert _looks_like_data(text) is data


# --- Re-verification of #648: more ways the chrome heuristic must not do worse than master ----


def _field(rid, text, bounds):
    return _el(text=text, rid=rid, clk=True, bounds=bounds, cls="android.widget.EditText")


def test_a_screen_recorded_in_states_neither_of_which_contains_the_other_keeps_its_title():
    # After a failed submit the inputs show the typed values instead of their hints: the two
    # states share their ids, not their texts — still one screen, its heading not chrome.
    login = [
        _el("Sign in", bounds=(0, 100, 1080, 200)),
        _field("com.x:id/username", "Email", (0, 400, 1080, 500)),
        _field("com.x:id/password", "Password", (0, 600, 1080, 700)),
        _tap("com.x:id/login", "Log in", (0, 900, 1080, 1000)),
    ]
    failed = [
        _el("Sign in", bounds=(0, 100, 1080, 200)),
        _field("com.x:id/username", "user@example.com", (0, 400, 1080, 500)),
        _field("com.x:id/password", "••••••••", (0, 600, 1080, 700)),
        _el("Wrong password", rid="com.x:id/error", bounds=(0, 750, 1080, 800)),
        _tap("com.x:id/login", "Log in", (0, 900, 1080, 1000)),
    ]
    home = [_el("Dashboard", bounds=(0, 100, 1080, 200)), _tap("com.x:id/logout", "Log out")]
    result = _result(
        ("login", login),
        ("login_err", failed),
        ("home", home),
        taps=[("login", login[3], "home"), ("login", login[3], "login_err")],
    )
    assert _chrome(result, "com.x") & {("text", "Sign in"), ("control", "Log in")} == frozenset()
    assert _page_names(result) == ["SignIn", "SignIn2", "Dashboard"]
    names = _case_names(result)
    assert "rejects_invalid_input_on_sign_in" in names, names
    assert not any("wrong_password" in n or n.startswith("email") for n in names), names


def test_a_list_recorded_at_two_scroll_positions_keeps_its_title():
    def listing(rows):
        els = [_el("Transactions", bounds=(0, 100, 1080, 200))]
        for i, (merchant, amount) in enumerate(rows):
            y = 300 + i * 150
            els.append(_tap("com.x:id/row", merchant, bounds=(0, y, 1080, y + 140)))
            els.append(_el(amount, rid="com.x:id/amount", bounds=(800, y, 1080, y + 140)))
        return els

    top = listing([("Coffee shop", "€4.80"), ("Bookstore", "€12.00")])
    scrolled = listing([("Grocer", "€30.10"), ("Cinema", "€9.00")])
    detail = [_el("Payment details", bounds=(0, 100, 1080, 200)), _tap("com.x:id/dispute", "Dispute")]
    result = _result(("top", top), ("scrolled", scrolled), ("detail", detail), taps=[("top", top[1], "detail")])
    assert _page_names(result) == ["Transactions", "Transactions2", "PaymentDetails"]


def _view_binding_root():
    return _el(rid="com.x:id/root", cls="android.widget.FrameLayout", bounds=(0, 0, 1080, 2300))


@pytest.mark.parametrize("rid", ["com.x:id/root", "com.x:id/main_root", "com.x:id/content_root", "contentScreen"])
def test_a_generic_root_id_names_no_screen(rid):
    owned = [
        _el(rid=rid, cls="android.widget.FrameLayout", bounds=(0, 0, 1080, 2300)),
        _field("com.x:id/email", "Email", (0, 400, 1080, 500)),
        _tap("com.x:id/login", "Log in", (0, 900, 1080, 1000)),
    ]
    assert _screen_title(owned) == "Email"


def test_view_binding_root_ids_do_not_name_control_only_screens_root():
    login = [
        _view_binding_root(),
        _field("com.x:id/email", "Email", (0, 400, 1080, 500)),
        _field("com.x:id/pwd", "Password", (0, 600, 1080, 700)),
        _tap("com.x:id/login", "Log in", (0, 900, 1080, 1000)),
    ]
    otp = [
        _view_binding_root(),
        _field("com.x:id/code", "Code", (0, 400, 1080, 500)),
        _tap("com.x:id/verify", "Verify", (0, 900, 1080, 1000)),
    ]
    home = [_el("Dashboard", bounds=(0, 100, 1080, 200)), _tap("com.x:id/logout", "Log out")]
    settings = [_el("Settings", bounds=(0, 100, 1080, 200)), _tap("com.x:id/lang", "Language")]
    profile = [_el("Profile", bounds=(0, 100, 1080, 200)), _tap("com.x:id/edit", "Edit")]
    assert _page_names(_result(("login", login), ("home", home), taps=[("login", login[3], "home")])) == [
        "Email",
        "Dashboard",
    ]
    five = _result(
        ("login", login),
        ("otp", otp),
        ("home", home),
        ("settings", settings),
        ("profile", profile),
        taps=[("login", login[3], "otp"), ("otp", otp[2], "home"), ("home", home[1], "settings")],
    )
    assert _page_names(five) == ["Email", "Code", "Dashboard", "Settings", "Profile"]
    assert not any("root" in n for n in _case_names(five))


def test_a_heading_every_wizard_step_shares_still_beats_a_raw_input_id():
    # The KYC steps share "Verify your identity" (chrome by count), and have nothing else to be
    # named by but unhinted inputs: the heading they show names them, not "com.x:id/first_name".
    def step(fields, btn="Continue"):
        els = [_el("Verify your identity", bounds=(0, 100, 1080, 200))]
        for i, f in enumerate(fields):
            els.append(_edit(f"com.x:id/{f}", (0, 400 + i * 200, 1080, 500 + i * 200)))
        els.append(_tap("com.x:id/continue_btn", btn, (0, 1800, 1080, 1900)))
        return els

    s1, s2, s3 = step(["first_name", "last_name"]), step(["street", "city"]), step(["passport_no"], "Submit")
    welcome = [_el("Welcome", bounds=(0, 100, 1080, 200)), _tap("com.x:id/start", "Get started")]
    result = _result(
        ("w", welcome),
        ("s1", s1),
        ("s2", s2),
        ("s3", s3),
        taps=[("w", welcome[1], "s1"), ("s1", s1[-1], "s2"), ("s2", s2[-1], "s3")],
    )
    pages = _page_names(result)
    assert pages[0] == "Welcome" and all(p.startswith("VerifyYourIdentity") for p in pages[1:]), pages
    names = _case_names(result)
    assert "tapping_get_started_opens_verify_your_identity" in names, names
    assert not any("com_x" in n or "first_name" in n for n in names), names


def test_a_small_header_container_with_a_root_id_is_not_the_screen_beneath():
    # The toolbar title sits in ``header_root`` above the fragment root: a header, not the
    # remnant of a screen this one was pushed over (that is some screen's own root).
    def screen(title, root, rows):
        els = [
            _el(rid="com.x:id/header_root", cls="android.widget.LinearLayout", bounds=(0, 0, 1080, 200)),
            _el(title, rid="com.x:id/toolbar_title", bounds=(40, 60, 1000, 160)),
            _el(rid=f"com.x:id/{root}", cls="android.widget.FrameLayout", bounds=(0, 200, 1080, 2200)),
        ]
        for i, row in enumerate(rows):
            els.append(_tap("com.x:id/row", row, bounds=(0, 300 + i * 120, 1080, 400 + i * 120)))
            els.append(_el("Pending", rid="com.x:id/status", bounds=(800, 300 + i * 120, 1080, 400 + i * 120)))
        return els

    result = _result(
        ("o", screen("Order history", "orders_screen", ["Coffee beans", "Tea set"])),
        ("p", screen("Payment methods", "payments_screen", ["Visa", "Mastercard"])),
    )
    assert _page_names(result) == ["OrderHistory", "PaymentMethods"]


def test_a_pushed_screen_still_ignores_the_screen_beneath_in_a_two_screen_crawl():
    # Too few screens for chrome: only "home.root is Home's own root" tells its clipped
    # remnant under Notifications apart from a header.
    crawl = _rooted_crawl()
    two = _result(
        ("entry", crawl.screens["entry"].elements), ("notifications", crawl.screens["notifications"].elements)
    )
    assert _page_names(two) == ["Home", "Notifications"]


def test_defects_json_names_the_screen_as_its_test_does():
    from framework.crawler.graph import defect_reports
    from framework.crawler.models import Finding

    result = _flat_crawl()
    row = result.screens["notifications"].elements[-1]
    result.findings.append(Finding("crash", "notifications", row, evidence="app died"))
    (report,) = defect_reports(result, "com.x")
    assert report["screen"] == "Notifications", report
    assert "on Notifications" in (report["case"] or ""), report


# --- Round 2: with no ids to tell one screen from another state of it, fall back to master ---


@pytest.mark.parametrize("message", ["Wrong password", "Invalid email or password", "Password is required"])
@pytest.mark.parametrize("probe", [False, True])
def test_a_screen_without_ids_recorded_in_two_states_keeps_its_title(message, probe):
    # Compose without testTags / Flutter: the typed values replace the hints, so only the texts
    # differ — nothing tells the error state from another screen, and "Sign in" is not chrome.
    def login(email, password, extra=()):
        return [
            _el("Sign in", bounds=(40, 200, 1040, 300)),
            _el(email, clk=True, bounds=(40, 600, 1040, 700), cls="android.widget.EditText"),
            _el(password, clk=True, bounds=(40, 750, 1040, 850), cls="android.widget.EditText"),
            _el("Log in", clk=True, bounds=(40, 1000, 1040, 1100), cls="android.widget.Button"),
            *extra,
        ]

    form = login("Email", "Password")
    failed = login("alice@example.com", "••••••", [_el(message, bounds=(40, 880, 1040, 960))])
    home = [_el("Dashboard"), _el("Log out", clk=True, bounds=(40, 900, 1040, 1000), cls="android.widget.Button")]
    taps = [("login", form[3], "home")] + ([("login", form[3], "login_err")] if probe else [])
    result = _result(("login", form), ("login_err", failed), ("home", home), taps=taps)
    assert _page_names(result) == ["SignIn", "SignIn2", "Dashboard"]
    names = _case_names(result)
    assert not any(message.lower().replace(" ", "_") in n for n in names), names


def test_a_list_without_ids_recorded_at_two_scroll_positions_keeps_its_title():
    def row(text, y):
        return [
            _el(clk=True, bounds=(0, y, 1080, y + 140), cls="android.view.ViewGroup"),
            _el(text, bounds=(40, y + 20, 900, y + 120)),
        ]

    def up():
        return _el(clk=True, bounds=(0, 80, 140, 180), cls="android.widget.ImageButton", desc="Navigate up")

    home = [
        _el("Home", bounds=(40, 80, 800, 180)),
        _el(clk=True, bounds=(900, 80, 1040, 180), cls="android.widget.ImageButton", desc="Settings"),
    ]
    top = [up(), _el("Settings", bounds=(160, 80, 1040, 180)), _el("Dark mode", bounds=(40, 300, 800, 400))]
    top += [_el(clk=True, bounds=(850, 300, 1040, 400), cls="android.widget.Switch"), *row("Account", 450)]
    top += row("Privacy", 600)
    scrolled = [up(), _el("Settings", bounds=(160, 80, 1040, 180)), *row("Help", 450), *row("About", 600)]
    scrolled.append(_el("Sign out", clk=True, bounds=(40, 1800, 1040, 1900), cls="android.widget.Button"))
    result = _result(("home", home), ("top", top), ("scrolled", scrolled), taps=[("home", home[1], "top")])
    assert _page_names(result) == ["Home", "Settings", "Settings3"]
    names = _case_names(result)
    assert "tapping_settings_opens_settings" in names, names
    assert "settings_screen_shows_expected_controls" in names, names


_LAYOUT_ROOTS = [
    "layout_root",
    "coordinator_root",
    "scroll_root",
    "parent_root",
    "view_root",
    "swipe_root",
    "motion_root",
    "nav_host_page",
    "base_page",
    "fullScreen",
    "splashScreen",
]


@pytest.mark.parametrize("rid", _LAYOUT_ROOTS)
def test_a_layout_container_id_does_not_name_a_control_only_screen(rid):
    # Only a screen-namespaced tag (``notifications.root``) names a screen; an Android layout
    # container id (``@+id/layout_root``) names the layout, so the screen keeps master's name.
    def root():
        return _el(rid=f"com.x:id/{rid}", bounds=(0, 0, 1080, 2220), cls="android.widget.LinearLayout")

    login = [root(), _field("com.x:id/email", "Email", (40, 600, 1040, 700)), _tap("com.x:id/signin", "Sign in")]
    otp = [root(), _field("com.x:id/code", "Code", (40, 600, 1040, 700)), _tap("com.x:id/verify", "Verify")]
    two = _result(("login", login), ("otp", otp), taps=[("login", login[2], "otp")])
    assert _page_names(two) == ["Email", "Code"]
    assert "tapping_sign_in_opens_code" in _case_names(two)
    home = [_el("Dashboard"), _tap("com.x:id/logout", "Log out")]
    accounts = [_el("Accounts"), _tap("com.x:id/open", "Open")]
    four = _result(
        ("login", login),
        ("otp", otp),
        ("home", home),
        ("accounts", accounts),
        taps=[("login", login[2], "otp"), ("otp", otp[2], "home"), ("home", home[1], "accounts")],
    )
    assert _page_names(four) == ["Email", "Code", "Dashboard", "Accounts"]


# --- Round 3: states that swap an id, iOS label-names, digit-led titles ----------------------


def test_a_material_error_swapping_the_helper_text_keeps_the_login_title():
    # TextInputLayout replaces its helper text view with an error view after a failed submit:
    # neither state's ids contain the other's, so they count apart — yet a heading on two
    # screens is a coincidence (or two states of one), never chrome.
    def login(helper):
        return [
            _el("Sign in", rid="com.x:id/title", bounds=(40, 150, 1040, 250)),
            _field("com.x:id/email", "Email", (40, 400, 1040, 500)),
            helper,
            _field("com.x:id/password", "Password", (40, 620, 1040, 720)),
            _tap("com.x:id/login", "Log in", (40, 1800, 1040, 1900)),
        ]

    material = "com.google.android.material:id/"
    form = login(_el("We never share your email", rid=material + "textinput_helper_text", bounds=(40, 510, 1040, 560)))
    form.append(_tap("com.x:id/forgot", "Forgot password?", (40, 1600, 1040, 1700)))
    failed = login(_el("Enter a valid email", rid=material + "textinput_error", bounds=(40, 510, 1040, 560)))
    forgot = [
        _el("Reset password", rid="com.x:id/title2", bounds=(40, 150, 1040, 250)),
        _field("com.x:id/reset_email", "Email", (40, 400, 1040, 500)),
        _tap("com.x:id/send", "Send link", (40, 1800, 1040, 1900)),
    ]
    result = _result(
        ("login", form),
        ("login_err", failed),
        ("forgot", forgot),
        taps=[("login", form[4], "login_err"), ("login", form[5], "forgot")],
    )
    assert _page_names(result) == ["SignIn", "SignIn2", "ResetPassword"]
    names = _case_names(result)
    assert {"rejects_invalid_input_on_sign_in", "tapping_log_in_opens_sign_in"} <= set(names), names
    assert not any("never_share" in n or "valid_email" in n for n in names), names


def test_a_list_whose_rows_carry_ids_recorded_at_two_scroll_positions_keeps_its_title():
    # Compose testTags per row: the scrolled state shows other row ids, so the two states do
    # not nest; the section captions ("Account", "About") must not name the screen.
    def item(key, label, y):
        return _el(label, rid=f"settings.item.{key}", clk=True, bounds=(0, y, 1080, y + 100), cls="android.view.View")

    def settings(section, rows):
        els = [
            _el(rid="settings.root", bounds=(0, 66, 1080, 2220), cls="android.view.View"),
            _el("Settings", bounds=(40, 100, 1040, 200)),
            _el(section, bounds=(40, 250, 1040, 300)),
        ]
        return els + [item(k, label, 320 + 100 * i) for i, (k, label) in enumerate(rows)]

    gear = _el("Settings", rid="home.settings", clk=True, bounds=(900, 100, 1040, 200), cls="android.view.View")
    home = [_el(rid="home.root", bounds=(0, 66, 1080, 2220), cls="android.view.View"), _el("Home"), gear]
    top = settings("Account", [("profile", "Profile"), ("security", "Security")])
    bottom = settings("About", [("licenses", "Licenses"), ("version", "Version")])
    result = _result(("home", home), ("top", top), ("bot", bottom), taps=[("home", gear, "top")])
    assert _page_names(result) == ["Home", "Settings", "Settings3"]
    assert "tapping_settings_opens_settings" in _case_names(result)


def _ios_el(cls, label, bounds, clk=False, value=None):
    # XCUITest without accessibility identifiers: ``name`` falls back to the label, and the
    # parser stores it as the resource id.
    text = (label if cls == "StaticText" else "") if value is None else value
    return CrawlElement(
        resource_id=label,
        text=text,
        content_desc=label,
        class_name=f"XCUIElementType{cls}",
        clickable=clk,
        bounds=bounds,
        package="",
    )


def test_an_ios_crawl_without_identifiers_has_no_ids_to_tell_states_apart():
    # The label stands in for the missing identifier, so the ids are the visible texts: an
    # error replacing the subtitle changes the "shape". Labels are not ids — no ids, no chrome.
    def login(subtitle, email=""):
        return [
            _ios_el("StaticText", "Welcome back", (20, 100, 370, 140)),
            _ios_el("StaticText", subtitle, (20, 150, 370, 180)),
            _ios_el("TextField", "Email", (20, 200, 370, 240), True, email),
            _ios_el("SecureTextField", "Password", (20, 260, 370, 300), True),
            _ios_el("Button", "Sign In", (20, 400, 370, 450), True),
            _ios_el("Button", "Create account", (20, 500, 370, 550), True),
        ]

    form = login("Log in to continue")
    signup = [
        _ios_el("StaticText", "Create your account", (20, 100, 370, 140)),
        _ios_el("TextField", "Name", (20, 200, 370, 240), True),
        _ios_el("Button", "Continue", (20, 400, 370, 450), True),
    ]
    # Three login states plus sign-up: "Welcome back" is on 3 of 4 screens.
    screens = [
        ("login", form),
        ("login_err", login("Incorrect email or password", "a@b.co")),
        ("login_locked", login("Too many attempts, try later", "a@b.co")),
        ("signup", signup),
    ]
    result = CrawlResult()
    for fp, els in screens:
        result.screens[fp] = CrawlScreen(fp, els, platform="ios")
    result.transitions += [Transition("login", form[4], "login_err"), Transition("login", form[5], "signup")]
    assert _chrome(result, "") & {("text", "Welcome back")} == frozenset()
    model = build_test_model(result, "")
    pages = [p.name for p in build_framework_model(result, model, "").pages]
    assert pages == ["WelcomeBack", "WelcomeBack2", "WelcomeBack3", "CreateYourAccount"], pages
    names = {c.name for c in model.cases}
    assert "tapping_sign_in_opens_welcome_back" in names, sorted(names)
    assert not any("incorrect" in n or "log_in_to_continue" in n for n in names), sorted(names)


@pytest.mark.parametrize(
    "title", ["2-Step Verification", "1-Click Checkout", "3 Ways to Pay", "7-Eleven", "5 Star Hotels"]
)
def test_a_title_led_by_a_number_is_still_a_name(title):
    assert not _looks_like_data(title)
    owned = [_el(title, bounds=(0, 100, 1080, 200)), _tap("com.x:id/go", "Turn on", (0, 900, 1080, 1000))]
    assert _screen_title(owned) == title


def test_digit_led_titles_name_their_tests_and_journey():
    def screen(title, rid, label):
        return [
            _el(rid="com.x:id/toolbar", bounds=(0, 66, 1080, 220), cls="android.view.ViewGroup"),
            _el(title, bounds=(160, 100, 900, 190)),
            _tap(rid, label, (40, 1800, 1040, 1900)),
        ]

    s0, s1 = screen("Security", "com.x:id/s0", "Set up"), screen("2-Step Verification", "com.x:id/s1", "Turn on")
    s2, s3 = screen("1-Click Checkout", "com.x:id/s2", "Enable"), screen("3 Ways to Pay", "com.x:id/s3", "Choose")
    result = _result(
        ("a", s0), ("b", s1), ("c", s2), ("d", s3), taps=[("a", s0[-1], "b"), ("b", s1[-1], "c"), ("c", s2[-1], "d")]
    )
    cases = build_test_model(result, "com.x").cases
    names = {c.name for c in cases}
    assert {"tapping_set_up_opens_step_verification", "ways_to_pay_screen_shows_expected_controls"} <= names, names
    stories = [c.description for c in cases]
    assert (
        "The journey from Security through 2-Step Verification, 1-Click Checkout to 3 Ways to Pay" in stories
    ), stories


# --- Round 4: a heading most screens share is chrome only on the entry screen, never on a form --


def _toolbar(title):
    return [
        _el(rid="com.x:id/toolbar", bounds=(0, 66, 1080, 220), cls="android.view.ViewGroup"),
        _tap("", "", (0, 80, 140, 210)),
        _el(title, bounds=(160, 100, 900, 190)),
    ]


def _with_up(title):
    els = _toolbar(title)
    els[1] = _el(desc="Navigate up", clk=True, bounds=(0, 80, 140, 210), cls="android.widget.ImageButton")
    return els


def test_detail_screens_of_one_kind_are_named_by_their_heading_not_their_data():
    # Three transaction details differing by one optional row do not nest, and make up most of
    # a small crawl: their shared "Transaction details" is still their name — not the merchant
    # or the person each shows, which would change run to run and leak into file names.
    def detail(name, amount, extra):
        return _with_up("Transaction details") + [
            _el(name, rid="com.x:id/counterparty", bounds=(40, 300, 1040, 380)),
            _el(amount, rid="com.x:id/amount", bounds=(40, 400, 1040, 480)),
            _el("8 Jul 2024", rid="com.x:id/date", bounds=(40, 500, 1040, 580)),
            extra,
            _tap("com.x:id/report", "Report a problem", (40, 1800, 1040, 1900)),
        ]

    names = ["Starbucks", "Jane Doe", "Netflix"]
    rows = [_tap("com.x:id/row", n, (0, 300 + 100 * i, 1080, 400 + 100 * i)) for i, n in enumerate(names)]
    result = _result(
        ("list", _toolbar("Activity") + rows),
        (
            "card",
            detail("Starbucks", "-€3.50", _el("Visa ••4242", rid="com.x:id/card_used", bounds=(40, 600, 1040, 680))),
        ),
        ("tr", detail("Jane Doe", "-€50.00", _el("DE89 3704 0044", rid="com.x:id/iban", bounds=(40, 600, 1040, 680)))),
        ("sub", detail("Netflix", "-€12.99", _el("Monthly", rid="com.x:id/recurrence", bounds=(40, 600, 1040, 680)))),
        ("home", _toolbar("Home") + [_el("Hi", rid="com.x:id/hi"), _tap("com.x:id/act", "Activity")]),
        taps=[("list", rows[0], "card"), ("list", rows[1], "tr"), ("list", rows[2], "sub")],
    )
    pages = _page_names(result)
    assert pages[1:4] == ["TransactionDetails", "TransactionDetails3", "TransactionDetails4"], pages
    cases = _case_names(result)
    assert "tapping_starbucks_opens_transaction_details" in cases, cases
    assert not any(n in c for c in cases for n in ("opens_starbucks", "jane_doe_screen", "netflix_screen")), cases


def test_a_screen_in_three_swapped_states_keeps_its_heading():
    # A Material login recorded three ways — helper text, the error replacing it, a progress
    # bar replacing the button — none nesting another: "Sign in" on 3 of 5 shapes is a form's
    # heading, not chrome; and a settings list scrolled to three positions is still Settings.
    def login(*middle):
        return [
            _el("Sign in", rid="com.x:id/title", bounds=(40, 150, 1040, 250)),
            _field("com.x:id/email", "Email", (40, 400, 1040, 500)),
            *middle,
            _field("com.x:id/password", "Password", (40, 620, 1040, 720)),
        ]

    login_btn = _tap("com.x:id/login", "Log in", (40, 1800, 1040, 1900))
    helper = _el("We never share your email", rid="com.x:id/textinput_helper_text", bounds=(40, 510, 1040, 560))
    error = _el("Enter a valid email", rid="com.x:id/textinput_error", bounds=(40, 510, 1040, 560))
    progress = _el(rid="com.x:id/progress", bounds=(500, 1800, 580, 1880), cls="android.widget.ProgressBar")
    accounts_btn = _tap("com.x:id/accounts", "Accounts")
    result = _result(
        ("login", login(helper) + [login_btn]),
        ("login_err", login(error) + [_tap("com.x:id/login", "Log in", (40, 1800, 1040, 1900))]),
        ("login_busy", login() + [progress]),
        ("home", _toolbar("Home") + [_el("Welcome", rid="com.x:id/welcome"), accounts_btn]),
        ("acc", _with_up("Accounts") + [_el("Checking", rid="com.x:id/acc_name"), _tap("com.x:id/det", "Details")]),
        taps=[("login", login_btn, "home"), ("home", accounts_btn, "acc")],
    )
    assert _page_names(result)[:3] == ["SignIn", "SignIn2", "SignIn3"]
    cases = build_test_model(result, "com.x").cases
    assert "rejects_empty_input_on_sign_in" in {c.name for c in cases}
    assert "The journey from Sign in through Home to Accounts" in [c.description for c in cases]

    def settings(caption, prefs):
        els = _with_up("Settings") + [_el(caption, rid=f"com.x:id/cat_{caption.lower()}", bounds=(40, 250, 1040, 300))]
        return els + [
            _tap(f"com.x:id/pref_{p.lower()}", p, (0, 320 + 100 * i, 1080, 420 + 100 * i)) for i, p in enumerate(prefs)
        ]

    gear = _tap("com.x:id/open_settings", "Settings")
    scrolled = _result(
        ("home", _toolbar("Home") + [_el("Hello", rid="com.x:id/hello"), gear]),
        ("top", settings("General", ["Wi-Fi", "Bluetooth", "Display"])),
        ("bottom", settings("Support", ["Battery", "Storage", "About"])),
        ("mid", settings("Privacy", ["Location", "Camera"])),
        ("profile", _with_up("Profile") + [_el("Alex", rid="com.x:id/name"), _tap("com.x:id/edit", "Edit")]),
        taps=[("home", gear, "top")],
    )
    assert _page_names(scrolled)[1:4] == ["Settings", "Settings3", "Settings4"]
    assert "tapping_settings_opens_settings" in _case_names(scrolled)


@pytest.mark.parametrize("title", ["3 ways to pay", "5 star hotels", "10 best deals", "2 step verification"])
def test_a_sentence_case_title_led_by_a_number_is_still_a_name(title):
    assert not _looks_like_data(title)


def test_sentence_case_digit_led_titles_name_their_tests_and_journey():
    def screen(fp, title, label):
        return fp, (_toolbar(title) if fp == "sec" else _with_up(title)) + [_tap(f"com.x:id/{fp}_btn", label)]

    screens = [
        screen("sec", "Security", "Set up"),
        screen("ways", "3 ways to pay", "Choose"),
        screen("deals", "10 best deals", "Shop"),
        screen("hotels", "5 star hotels", "Book"),
    ]
    btn = {fp: els[-1] for fp, els in screens}
    result = _result(
        *screens, taps=[("sec", btn["sec"], "ways"), ("ways", btn["ways"], "deals"), ("deals", btn["deals"], "hotels")]
    )
    cases = build_test_model(result, "com.x").cases
    names = {c.name for c in cases}
    want = {"ways_to_pay_screen_shows_expected_controls", "star_hotels_screen_shows_expected_controls"}
    assert want | {"tapping_set_up_opens_ways_to_pay"} <= names, sorted(names)
    assert not names & {"choose_screen_shows_expected_controls", "book_screen_shows_expected_controls"}, sorted(names)
    stories = [c.description for c in cases]
    assert any(s.startswith("The journey from Security through 3 ways to pay") for s in stories), stories


def test_wizard_steps_with_field_labels_are_named_by_their_shared_heading():
    # Each step of a sign-up wizard has its field's label: "Create account" on 3 of 4 screens is
    # the form's heading, and the form tests read as form tests, not as "rejects_empty_input_on_email".
    def step(label, rid, hint, btn="Next"):
        return [
            _el("Create account", rid="com.x:id/title", bounds=(40, 150, 1040, 250)),
            _el(label, rid=f"com.x:id/lbl_{rid}", bounds=(40, 300, 400, 350)),
            _field(f"com.x:id/{rid}", hint, (40, 600, 1040, 700)),
            _tap(f"com.x:id/{btn.lower()}", btn),
        ]

    result = _result(
        ("s1", step("Email", "email", "you@example.com")),
        ("s2", step("Full name", "name", "Jane Doe")),
        ("s3", step("Phone", "phone", "+1 555", "Finish")),
        ("done", [_el("Welcome aboard", rid="com.x:id/done_title"), _tap("com.x:id/start", "Start")]),
    )
    assert _page_names(result) == ["CreateAccount", "CreateAccount2", "CreateAccount3", "WelcomeAboard"]
    names = _case_names(result)
    assert {"create_account_screen_shows_expected_controls", "rejects_empty_input_on_create_account"} <= set(names)
    assert not any(n.startswith("email") or n.endswith("_on_email") for n in names), names
