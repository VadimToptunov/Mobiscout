"""Crawl states grouped into logical screens (``screen_union.analyze``).

A fingerprint ignores text and changes with a screen's ids, so one screen a user sees is often
several fingerprints: Transactions full, empty and searched; a sign-in form before and after a
failed submit. These tests pin each grouping rule with one case that joins and one that must not,
replay two real ChaosBank crawls (Android and iOS), and check the partition does not depend on the
order the crawl met screens in.
"""

import copy
import json
import random
from pathlib import Path

import pytest

from framework.crawler.models import CrawlElement, CrawlResult, CrawlScreen, ExtraState, Finding, Transition
from framework.crawler.screen_union import _data_value, _links, _normalize, _state, analyze

PKG = "com.x"
FIXTURES = Path(__file__).parent / "fixtures" / "screen_union"
FULL = (0, 0, 1080, 2220)


@pytest.fixture(autouse=True)
def _heuristic_only(monkeypatch):
    monkeypatch.setenv("MOBISCOUT_ML_AUTOTRAIN", "0")
    monkeypatch.setenv("MOBISCOUT_ML_MODEL", "/nonexistent.pkl")


def _el(text="", rid="", clk=False, bounds=(0, 200, 1080, 300), cls="android.widget.TextView", desc=""):
    return CrawlElement(
        resource_id=rid, text=text, content_desc=desc, class_name=cls, clickable=clk, bounds=bounds, package=PKG
    )


def _btn(rid, text="", bounds=(0, 1000, 1080, 1100)):
    return _el(text=text, rid=rid, clk=True, bounds=bounds, cls="android.widget.Button")


def _field(rid="", text="", bounds=(0, 600, 1080, 700)):
    return _el(text=text, rid=rid, clk=True, bounds=bounds, cls="android.widget.EditText")


def _root(rid, bounds=FULL):
    return _el(rid=rid, bounds=bounds, cls="android.widget.FrameLayout")


def _result(*screens, edges=(), back=(), findings=()):
    """``screens``: (fp, elements) or (fp, elements, CrawlScreen kwargs); ``edges``: (src, element,
    dst) or (src, element, dst, kind)."""
    result = CrawlResult()
    for fp, elements, *kwargs in screens:
        result.screens[fp] = CrawlScreen(fp, elements, **(kwargs[0] if kwargs else {}))
    for src, element, dst, *kind in edges:
        result.transitions.append(Transition(src, element, dst, *kind))
    result.back_returns.extend(back)
    result.findings.extend(findings)
    return result


def _partition(analysis):
    return {frozenset(g.members) for g in analysis.groups}


def _together(analysis, a, b):
    return analysis.group_of[a] == analysis.group_of[b]


def _load(name):
    """A real crawl, trimmed to what grouping reads (tests/fixtures/screen_union)."""
    data = json.loads((FIXTURES / f"chaosbank_{name}.json").read_text())
    result = CrawlResult()
    for screen in data["screens"]:
        elements = [
            CrawlElement(rid, text, desc, cls, bool(clk), tuple(b), package=data["app_package"], scrollable=bool(sc))
            for cls, rid, text, desc, clk, sc, b in screen["elements"]
        ]
        fp = screen["fingerprint"]
        result.screens[fp] = CrawlScreen(fp, elements, platform=screen["platform"], toolkit=screen["toolkit"])
    fps = list(result.screens)
    for src, index, dst, kind in data["transitions"]:
        result.transitions.append(Transition(fps[src], result.screens[fps[src]].elements[index], fps[dst], kind))
    return result, data["app_package"]


def _numbered(result, analysis):
    """The groups as 1-based crawl positions, the way the kit's inventory numbers screens."""
    fps = list(result.screens)
    return [[fps.index(fp) + 1 for fp in g.members] for g in analysis.groups]


# --- signals -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "€17,379.28",
        "+€69.52 · +0.40% today",
        "$189.39",
        "1 EUR = 1.0800 USD",
        "4.5",
        "12%",
        "19:40",
        "8 Jul",
        "16 transactions",
    ],
)
def test_values_are_data(text):
    assert _data_value(text)


@pytest.mark.parametrize(
    "text", ["5", "3", "€", "🔔", "⌫", "EUR Main", "Step 1 of 3", "Web3", "3 Ways to Pay", "Home", ""]
)
def test_digits_symbols_and_names_are_not_data(text):
    # A keypad key, a quick-action icon or a bare badge count names a control, not a value.
    assert not _data_value(text)


@pytest.mark.parametrize(
    "rid,normalized",
    [
        ("transactions.row.t01", "transactions.row.*"),
        ("notifications.row.n1", "notifications.row.*"),
        ("com.x:id/btn1", "com.x:id/btn1"),  # the stem would be the package alone
        ("com.x:id/42", "com.x:id/42"),
        ("feed.item.deadbeef01", "feed.item.*"),
        ("order/123e4567-e89b-12d3-a456-426614174000", "order/*"),
        ("home.account.EUR", "home.account.EUR"),  # a semantic suffix is a name
        ("wizard.step1", "wizard.step1"),  # four letters before the digit: a name
        ("t01", "t01"),  # no stem to keep
    ],
)
def test_opaque_instance_suffixes_normalize_to_their_stem(rid, normalized):
    assert _normalize(rid) == normalized


def test_an_ios_name_equal_to_its_label_is_not_an_id():
    # WDA falls back to the label for an element with no accessibility identifier, so such a
    # "name" is text: it gives the screen no shape and links nothing.
    def ios(label, y):
        return CrawlElement(label, "", label, "Button", True, (0, y, 400, y + 40))

    first = [ios("Pay", 100), ios("Cancel", 200)]
    second = first + [ios("Card declined", 300)]
    result = _result(
        ("a", first, {"platform": "ios"}),
        ("b", second, {"platform": "ios"}),
        edges=[("a", first[0], "b")],
    )
    assert _state(result.screens["b"], "", frozenset()).shape == frozenset()
    assert len(analyze(result, "").groups) == 2


# --- M1: one anchor ------------------------------------------------------------------------------


def _transactions(rows, typed=""):
    elements = [
        _root("transactions.root"),
        _el("Transactions", bounds=(0, 150, 1080, 250)),
        _field("transactions.searchField", typed, (0, 300, 1080, 400)),
        _el("4 transactions", rid="transactions.count", bounds=(0, 450, 1080, 500)),
    ]
    for i, row in enumerate(rows):
        top = 600 + i * 150
        elements.append(_btn(f"transactions.row.{row}", bounds=(0, top, 1080, top + 140)))
    return elements


def test_one_root_groups_a_list_full_empty_and_searched():
    full, empty, searched = _transactions(["t01", "t02", "t03"]), _transactions([]), _transactions(["t02", "t09"], "to")
    result = _result(("full", full), ("empty", empty), ("searched", searched), edges=[("full", full[2], "searched")])
    analysis = analyze(result, PKG)
    assert _partition(analysis) == {frozenset({"full", "empty", "searched"})}
    assert analysis.groups[0].anchor == "transactions.root"
    assert any("M1 same root transactions.root" in line for line in analysis.report)


def _wizard_step(*fields, progress=None):
    inputs = [_field(f"signup.{name}", bounds=(0, 400 + i * 120, 1080, 500 + i * 120)) for i, name in enumerate(fields)]
    extra = [_el(progress, rid="signup.progress", bounds=(0, 300, 1080, 350))] if progress else []
    return [
        _root("signup.root"),
        _el("Create account", bounds=(0, 150, 1080, 250)),
        *extra,
        *inputs,
        _btn("signup.next", "Next", (0, 1800, 1080, 1900)),
        _btn("signup.back", "Back", (0, 1950, 1080, 2050)),
    ]


@pytest.mark.parametrize(
    "fields",
    [
        [("name", "email", "phone"), ("password", "confirm", "terms")],
        # Two fields a step: Next and Back alone are a third of the ids, which the jaccard guard
        # lets through; the swapped fields still tell the steps apart.
        [("name", "email"), ("password", "confirm")],
    ],
)
def test_wizard_steps_sharing_a_root_and_heading_stay_apart(fields):
    one, two = _wizard_step(*fields[0]), _wizard_step(*fields[1])
    analysis = analyze(_result(("one", one), ("two", two), edges=[("one", one[-2], "two")]), PKG)
    assert len(analysis.groups) == 2
    assert not any(line.startswith("joined") for line in analysis.report)


def test_wizard_steps_sharing_a_progress_indicator_stay_apart():
    home = [_el("Welcome"), _btn("home.signup", "Sign up")]
    steps = [
        _wizard_step(*names, progress=f"Step {n} of 3")
        for n, names in enumerate(
            [("name", "email", "phone"), ("password", "confirm", "terms"), ("street", "city", "zip")], 1
        )
    ]
    result = _result(
        ("home", home),
        ("one", steps[0]),
        ("two", steps[1]),
        ("three", steps[2]),
        edges=[("home", home[1], "one"), ("one", steps[0][-2], "two"), ("two", steps[1][-2], "three")],
    )
    analysis = analyze(result, PKG)
    assert [g.members for g in analysis.groups] == [["home"], ["one"], ["two"], ["three"]]


def test_wizard_steps_of_choices_sharing_a_root_and_heading_stay_apart():
    # No text field on any step, so their fields match (none); Continue, Skip and the progress
    # line reach the jaccard guard. The swapped choices still tell the steps apart.
    def radio(name, y):
        return _el(name.title(), rid=f"onboarding.{name}", clk=True, bounds=(0, y, 1080, y + 100), cls="RadioButton")

    def step(n, *choices):
        return [
            _root("onboarding.root"),
            _el("Personalize your account", bounds=(0, 150, 1080, 250)),
            _el(f"Step {n} of 3", rid="onboarding.progress", bounds=(0, 280, 1080, 330)),
            *[radio(name, 400 + i * 120) for i, name in enumerate(choices)],
            _btn("onboarding.next", "Continue", (0, 1800, 1080, 1900)),
            _btn("onboarding.skip", "Skip", (0, 1950, 1080, 2050)),
        ]

    welcome = [_root("welcome.root"), _el("Welcome"), _btn("welcome.start", "Get started")]
    steps = [
        step(1, "employed", "student", "retired"),
        step(2, "save", "invest", "budget"),
        step(3, "weekly", "monthly", "never"),
    ]
    result = _result(
        ("welcome", welcome),
        ("one", steps[0]),
        ("two", steps[1]),
        ("three", steps[2]),
        edges=[("welcome", welcome[2], "one"), ("one", steps[0][-2], "two"), ("two", steps[1][-2], "three")],
        back=[("two", "one"), ("three", "two")],
    )
    analysis = analyze(result, PKG)
    assert [g.members for g in analysis.groups] == [["welcome"], ["one"], ["two"], ["three"]]
    assert not any(line.startswith("joined") for line in analysis.report)


def test_wizard_steps_of_choice_cards_sharing_a_root_and_heading_stay_apart():
    # The choices are plain clickable views, not radios: no step has a field, and Continue, Skip
    # and the progress line put the jaccard at 0.33. Each step offers choices the others lack.
    def card(name, y):
        return _el(
            name.title(), rid=f"onboarding.option.{name}", clk=True, bounds=(0, y, 1080, y + 180), cls="ViewGroup"
        )

    def step(n, *choices):
        return [
            _root("onboarding.root"),
            _el("Personalize your account", bounds=(0, 100, 1080, 200)),
            _el(f"Step {n} of 3", rid="onboarding.progress", bounds=(0, 220, 1080, 280)),
            *[card(name, 400 + i * 200) for i, name in enumerate(choices)],
            _btn("onboarding.next", "Continue", (0, 1800, 1080, 1900)),
            _btn("onboarding.skip", "Skip", (0, 1950, 1080, 2050)),
        ]

    welcome = [_root("welcome.root"), _el("Welcome"), _btn("welcome.start", "Get started")]
    one, two, three = step(1, "employed", "student", "retired"), step(2, "save", "invest"), step(3, "weekly", "never")
    result = _result(
        ("welcome", welcome),
        ("one", one),
        ("two", two),
        ("three", three),
        edges=[("welcome", welcome[2], "one"), ("one", one[-2], "two"), ("two", two[-2], "three")],
        back=[("two", "one"), ("three", "two")],
    )
    analysis = analyze(result, PKG)
    assert [g.members for g in analysis.groups] == [["welcome"], ["one"], ["two"], ["three"]]
    assert not any(line.startswith("joined") for line in analysis.report)


def test_detail_screens_with_one_layout_but_different_titles_stay_apart():
    def detail(title):
        return [
            _root("detail.root"),
            _el(title, bounds=(0, 150, 1080, 250)),
            _btn("detail.share", "Share"),
            _btn("detail.close", "Close", (0, 1200, 1080, 1300)),
        ]

    about, terms = detail("About"), detail("Terms")
    settings = [
        _el("Settings"),
        _btn("settings.about", "About app"),
        _btn("settings.terms", "Legal", (0, 1200, 1080, 1300)),
    ]
    result = _result(
        ("settings", settings),
        ("about", about),
        ("terms", terms),
        edges=[("settings", settings[1], "about"), ("settings", settings[2], "terms")],
        back=[("about", "settings"), ("terms", "settings")],
    )
    analysis = analyze(result, PKG)
    assert len(analysis.groups) == 3
    assert any("different titles (About / Terms)" in line for line in analysis.report)


@pytest.mark.parametrize("balances", [False, True])
def test_flow_steps_under_one_root_whose_controls_are_rows_or_keys_stay_apart(balances):
    # Step 1 picks an account (rows account.a0-a2), step 2 types an amount on a keypad of its own
    # (keys key.k0-k9, no text field). Rows and keys normalize to one id each, so both steps
    # offer Continue and their own instances: the steps offer different choices. Rows that show
    # balances are no choices, so step 1 offers only Continue, which step 2 offers too; the two
    # steps still list different rows, with or without the tap between them.
    def step(n, *body):
        return [
            _root("transfer.root"),
            _el("Send money", bounds=(40, 60, 600, 140)),
            _el(f"Step {n} of 3", rid="transfer.progress", bounds=(40, 160, 600, 200)),
            *body,
            _btn("transfer.continue", "Continue", (0, 2000, 1080, 2100)),
        ]

    def label(i):
        return f"EUR Main {i} · €1,234.5{i}" if balances else f"EUR Main {i}"

    accounts = step(
        1, *[_btn(f"transfer.account.a{i}", label(i), (0, 300 + i * 160, 1080, 440 + i * 160)) for i in range(3)]
    )
    keys = [_btn(f"transfer.key.k{d}", str(d), (0, 500 + d * 100, 1080, 590 + d * 100)) for d in range(10)]
    amount = step(2, _el("0.00", rid="transfer.amount", bounds=(0, 300, 1080, 450)), *keys)
    home = [
        _root("home.root"),
        _el("Home", bounds=(40, 60, 600, 140)),
        _btn("home.send", "Send money", (0, 400, 1080, 500)),
    ]
    for edges in ([("home", home[2], "accounts"), ("accounts", accounts[3], "amount")], []):
        result = _result(
            ("home", home), ("accounts", accounts), ("amount", amount), edges=edges, back=[("amount", "accounts")]
        )
        analysis = analyze(result, PKG)
        assert [g.members for g in analysis.groups] == [["home"], ["accounts"], ["amount"]]
        assert not any(line.startswith("joined") for line in analysis.report)


@pytest.mark.parametrize("shared", ["close", "progress"])
def test_a_pick_step_and_the_review_it_leads_to_under_one_root_stay_apart(shared):
    # Step 1 picks a biller from rows, step 2 reviews the bill. Both offer only what the flow
    # shares (Close or a progress line, one CTA id relabelled "Pay now"), so the review's choices
    # are a subset of the pick's and the jaccard passes. Tapping a row led to a state that lists
    # none of those rows: picking a row went somewhere.
    top = (
        _el(rid="paybill.close", desc="Close", clk=True, bounds=(0, 60, 120, 140), cls="android.widget.ImageButton")
        if shared == "close"
        else _el("Step 1", rid="paybill.progress", bounds=(0, 60, 120, 140))
    )

    def step(n, *body):
        return [
            _root("paybill.root"),
            top,
            _el("Pay a bill", bounds=(140, 60, 600, 140)),
            *body,
            _btn("paybill.continue", "Continue" if n == 1 else "Pay now", (0, 2000, 1080, 2100)),
        ]

    names = ["Electricity Co", "Water Ltd", "Telecom"]
    billers = step(
        1,
        *[_btn(f"paybill.biller.b{i}", name, (0, 300 + i * 160, 1080, 440 + i * 160)) for i, name in enumerate(names)],
    )
    review = step(
        2,
        _el("Electricity Co", rid="paybill.summary.biller", bounds=(500, 300, 1040, 360)),
        _el("€42.10", rid="paybill.summary.amount", bounds=(500, 380, 1040, 440)),
    )
    home = [
        _root("home.root"),
        _el("Home", bounds=(40, 60, 600, 140)),
        _btn("home.pay", "Pay bills", (0, 400, 1080, 500)),
    ]
    result = _result(
        ("home", home),
        ("billers", billers),
        ("review", review),
        edges=[("home", home[2], "billers"), ("billers", billers[3], "review")],
        back=[("review", "billers")],
    )
    analysis = analyze(result, PKG)
    assert [g.members for g in analysis.groups] == [["home"], ["billers"], ["review"]]
    assert any("a tap on a row of one went to the other" in line for line in analysis.report)


def test_tabs_under_one_host_root_stay_apart():
    # A host tagged tabs.root holds every tab, and the app bar reads "MyBank" on each: one anchor,
    # one title. Activity's rows show amounts, so it offers only the tab bar, a subset of every
    # other tab's choices. Each tab swaps the content and its own actions: different screens.
    def tabs(*body):
        return [
            _root("tabs.root"),
            _el("MyBank", bounds=(40, 60, 600, 140)),
            *body,
            _btn("tabs.home", "Home", (0, 2050, 360, 2220)),
            _btn("tabs.activity", "Activity", (360, 2050, 720, 2220)),
            _btn("tabs.profile", "Profile", (720, 2050, 1080, 2220)),
        ]

    home = tabs(
        _el("Total balance", bounds=(40, 200, 600, 260)),
        _el("€1,234.56", rid="home.balance", bounds=(40, 270, 600, 360)),
        _btn("home.send", "Send", (40, 400, 520, 500)),
        _btn("home.card", "My card", (560, 400, 1040, 500)),
    )
    activity = tabs(
        _el("Recent activity", rid="activity.header", bounds=(40, 200, 600, 260)),
        _el("-€532.10", rid="activity.total", bounds=(40, 270, 600, 330)),
        _el(rid="activity.chart", bounds=(40, 340, 1040, 600), cls="android.widget.ImageView"),
        *[_btn(f"activity.row.t{i:02d}", f"Coffee €3.{i}0", (0, 620 + i * 150, 1080, 760 + i * 150)) for i in range(8)],
    )
    profile = tabs(
        _el("Jane Doe", rid="profile.name", bounds=(40, 200, 600, 260)),
        _btn("profile.settings", "Settings", (40, 300, 1040, 400)),
        _btn("profile.logout", "Log out", (40, 420, 1040, 520)),
    )
    pushed = {
        name: [
            _el(name.title(), bounds=(40, 60, 600, 140)),
            _btn(f"{name}.a", "A", (0, 400, 1080, 500)),
            _btn(f"{name}.b", "B", (0, 600, 1080, 700)),
        ]
        for name in ("send", "card", "settings", "tx")
    }
    result = _result(
        ("home", home),
        ("activity", activity),
        ("profile", profile),
        *pushed.items(),
        edges=[
            ("home", home[-2], "activity"),
            ("activity", activity[-1], "profile"),
            ("home", home[4], "send"),
            ("home", home[5], "card"),
            ("profile", profile[3], "settings"),
            ("activity", activity[6], "tx"),
        ],
        back=[("send", "home"), ("card", "home"), ("settings", "profile"), ("tx", "activity")],
    )
    analysis = analyze(result, PKG)
    assert [g.members for g in analysis.groups] == [[fp] for fp in result.screens]
    assert not any(line.startswith("joined") for line in analysis.report)


def test_a_page_with_no_root_of_its_own_pushed_over_a_rooted_list_is_not_a_state_of_the_list():
    # A JS-stack navigator keeps the list mounted beneath the detail, and only the list carries a
    # root tag, so the detail takes orders.root as its root and "Orders" as its title. Its own
    # container spans the screen, and its heading sits over the list's.
    listing = [
        _root("orders.root"),
        _el("Orders", bounds=(40, 60, 600, 140)),
        _btn("orders.filter", "Filter", (0, 200, 540, 300)),
        _btn("orders.sort", "Sort", (540, 200, 1080, 300)),
        *[
            _btn(f"orders.row.o{n}", f"Order #{n}", (0, 320 + i * 160, 1080, 460 + i * 160))
            for i, n in enumerate((1042, 1043, 1044))
        ],
        _btn("orders.new", "New order", (800, 2050, 1080, 2200)),
    ]
    detail = listing + [
        _el(bounds=FULL, cls="android.view.ViewGroup"),
        _el("Order #1042", bounds=(40, 60, 600, 140)),
        _el("Shipped", rid="order.status", bounds=(40, 200, 1040, 260)),
        _btn("order.track", "Track parcel", (40, 1800, 1040, 1900)),
        _btn("order.cancel", "Cancel order", (40, 1950, 1040, 2050)),
    ]
    home = [
        _root("home.root"),
        _el("Home", bounds=(40, 60, 600, 140)),
        _btn("home.orders", "My orders", (0, 400, 1080, 500)),
    ]
    result = _result(
        ("home", home),
        ("list", listing),
        ("detail", detail),
        edges=[("home", home[2], "list"), ("list", listing[4], "detail")],
        back=[("detail", "list")],
    )
    assert [g.members for g in analyze(result, PKG).groups] == [["home"], ["list"], ["detail"]]
    # Under one root the rows a list shows are its state, even when they fill the screen.
    full, empty = _transactions([f"t{i:02d}" for i in range(12)]), _transactions([])
    assert _partition(analyze(_result(("full", full), ("empty", empty)), PKG)) == {frozenset({"full", "empty"})}


# --- M2: an edge between variants ----------------------------------------------------------------


def _sign_in(error=False, typed=""):
    elements = [
        _el("Sign in", bounds=(0, 150, 1080, 250)),
        _field("auth.email", typed, (0, 400, 1080, 500)),
        _field("auth.password", "••••" if typed else "", (0, 550, 1080, 650)),
        _btn("auth.submit", "Sign in", (0, 800, 1080, 900)),
    ]
    if error:
        elements.insert(3, _el("Wrong password", rid="auth.error", bounds=(0, 700, 1080, 750)))
    return elements


def test_a_login_before_and_after_a_failed_submit_is_one_screen():
    before, after = _sign_in(), _sign_in(error=True, typed="user@example.com")
    result = _result(("login", before), ("login_error", after), edges=[("login", before[-1], "login_error", "probe")])
    analysis = analyze(result, PKG)
    assert _partition(analysis) == {frozenset({"login", "login_error"})}
    assert analysis.groups[0].base == "login"
    assert analysis.groups[0].anchor is None


def test_screens_with_numbered_android_ids_do_not_share_a_shape():
    # et1/btn1 name a view, not an instance: read as instances, every screen of the app is
    # {com.x:id/*} and any tap reads as a state change.
    def form(*fields, button):
        inputs = [_field(f"com.x:id/et{i}", hint, (0, 400 + i * 150, 1080, 500 + i * 150)) for i, hint in fields]
        return [_el("MyBank", bounds=(0, 60, 1080, 160)), *inputs, *button]

    login = form((1, "Email"), (2, "Password"), button=[_btn("com.x:id/btn1", "Log in"), _btn("com.x:id/btn2", "Join")])
    register = form((1, "Email"), (2, "Password"), (3, "Confirm password"), button=[_btn("com.x:id/btn1", "Sign up")])
    result = _result(
        ("login", login), ("register", register), edges=[("login", login[-1], "register")], back=[("register", "login")]
    )
    assert _state(result.screens["login"], PKG, frozenset()).shape == {
        f"com.x:id/{n}" for n in ("et1", "et2", "btn1", "btn2")
    }
    assert len(analyze(result, PKG).groups) == 2


def test_a_lazily_loaded_control_joins_through_a_tap():
    plain = [_el("Profile"), _btn("profile.edit", "Edit"), _btn("profile.more", "More", (0, 1200, 1080, 1300))]
    expanded = plain + [_btn("profile.delete", "Delete account", (0, 1400, 1080, 1500))]
    analysis = analyze(_result(("plain", plain), ("expanded", expanded), edges=[("plain", plain[2], "expanded")]), PKG)
    assert len(analysis.groups) == 1


@pytest.mark.parametrize("variant", ["password-login", "app-bar-title", "email-first-login"])
def test_a_sign_in_and_its_forgot_password_page_reusing_its_ids_stay_apart(variant):
    # Both layouts reuse com.x:id/email and com.x:id/submit, so Forgot's ids are a subset of the
    # sign-in's, and what the sign-in adds (a field, a link) covers little. Neither has a heading
    # of its own: both titles read "Email", or with an app bar the app's name. The sign-in asks
    # for a field Forgot does not; an email-first sign-in asks for the same one, but Forgot
    # explains itself in a sentence the sign-in lacks.
    top = (
        [_el("MyBank", bounds=(40, 90, 600, 170))]
        if variant == "app-bar-title"
        else [_el(rid="com.x:id/logo", desc="MyBank logo", bounds=(340, 100, 740, 300), cls="android.widget.ImageView")]
    )
    email = _field("com.x:id/email", "Email", (40, 400, 1040, 500))
    password = [] if variant == "email-first-login" else [_field("com.x:id/password", "Password", (40, 550, 1040, 650))]
    login = [
        *top,
        email,
        *password,
        _btn("com.x:id/submit", "Log in", (40, 800, 1040, 900)),
        _btn("com.x:id/forgot", "Forgot password?", (600, 660, 1040, 720)),
    ]
    forgot = [
        *top,
        _el("Enter the email you signed up with and we will send you a reset link.", bounds=(40, 320, 1040, 390)),
        email,
        _btn("com.x:id/submit", "Send reset link", (40, 800, 1040, 900)),
    ]
    help_ = [_el("Help centre", bounds=(40, 60, 600, 140)), _btn("com.x:id/call", "Call us", (40, 400, 1040, 500))]
    result = _result(
        ("login", login),
        ("forgot", forgot),
        ("help", help_),
        edges=[("login", login[-1], "forgot")],
        back=[("forgot", "login")],
    )
    analysis = analyze(result, PKG)
    assert [g.members for g in analysis.groups] == [["login"], ["forgot"], ["help"]]
    assert not any(line.startswith("joined") for line in analysis.report)


def test_a_tap_to_a_screen_titled_like_the_control_is_navigation_not_a_state_change():
    # Home shows no heading: one Cards lacks would keep them apart by itself (M2 needs one state
    # to be the other plus a few ids), and this pins what the tap alone says.
    home = [
        _btn("tab.home", "Home", (0, 2000, 540, 2220)),
        _btn("tab.cards", "Cards", (540, 2000, 1080, 2220)),
    ]
    cards = [_el("Cards"), *home, _btn("cards.add", "Add card")]
    result = _result(("home", home), ("cards", cards), edges=[("home", home[1], "cards")])
    states = {fp: _state(screen, PKG, frozenset()) for fp, screen in result.screens.items()}
    assert _links(result, states, frozenset()) == []
    # The same edge through a control that is app chrome (the crawl's tab bar) is navigation too.
    renamed = _btn("tab.cards", "Wallet", (540, 2000, 1080, 2220))
    result.transitions[0] = Transition("home", renamed, "cards")
    assert [link[0] for link in _links(result, states, frozenset())] == ["M2"]
    assert _links(result, states, frozenset({("control", "Wallet")})) == []


def test_a_detail_page_pushed_over_a_list_it_keeps_in_its_tree_is_not_a_state_of_the_list():
    # No root tags, so nothing marks the list beneath the detail: the detail reads as the list
    # plus a few ids, and its first heading is still the list's. Its own ids cover the whole
    # screen, though, where an error, a dialog or a sheet covers part of it.
    listing = [
        _el("Orders", rid="com.x:id/toolbar_title", bounds=(0, 50, 1080, 150)),
        _btn("com.x:id/filter", "Filter", (0, 200, 540, 300)),
        _btn("com.x:id/sort", "Sort", (540, 200, 1080, 300)),
        _el(rid="com.x:id/recycler", bounds=(0, 300, 1080, 2000), cls="androidx.recyclerview.widget.RecyclerView"),
        _btn("com.x:id/order_row", "Order #1042", (0, 300, 1080, 450)),
        _btn("com.x:id/new_order", "New order", (800, 2050, 1080, 2200)),
    ]
    detail = listing + [
        _el("Order details", rid="com.x:id/detail_title", bounds=(0, 50, 1080, 150)),
        _btn("com.x:id/cancel_order", "Cancel order", (0, 1800, 1080, 1900)),
        _btn("com.x:id/track", "Track", (0, 1950, 1080, 2050)),
    ]
    result = _result(
        ("list", listing), ("detail", detail), edges=[("list", listing[4], "detail")], back=[("detail", "list")]
    )
    assert len(analyze(result, PKG).groups) == 2
    # A short detail page covers little of the screen, but its heading sits over the list's.
    short = listing + [
        _el("Order details", rid="com.x:id/detail_title", bounds=(0, 50, 1080, 150)),
        _el("Shipped", rid="com.x:id/status", bounds=(0, 200, 1080, 300)),
        _btn("com.x:id/track", "Track", (0, 350, 1080, 450)),
    ]
    result = _result(
        ("list", listing), ("detail", short), edges=[("list", listing[4], "detail")], back=[("detail", "list")]
    )
    assert len(analyze(result, PKG).groups) == 2
    # The same list with a dialog over its middle is one screen in two states.
    dialog = listing + [
        _el("Delete order?", rid="com.x:id/dialog_title", bounds=(100, 800, 980, 900)),
        _btn("com.x:id/dialog_ok", "Delete", (100, 1100, 980, 1200)),
    ]
    result = _result(("list", listing), ("dialog", dialog), edges=[("list", listing[4], "dialog")])
    assert len(analyze(result, PKG).groups) == 1


@pytest.mark.parametrize("own_heading", [False, True])
def test_a_short_detail_page_that_leaves_the_toolbar_title_is_not_a_state_of_the_list(own_heading):
    # The detail's few ids sit together near the top, and the toolbar still reads "Orders" (no id
    # on it, none on the detail's heading). Either the detail's id-less container spans the
    # screen, or its id-less heading sits over the list's title.
    listing = [
        _el("Orders", bounds=(40, 60, 600, 140)),
        _el(rid="orders.list", bounds=(0, 160, 1080, 2000), cls="androidx.recyclerview.widget.RecyclerView"),
        *[
            _btn(f"orders.row.o{n}", f"Order {n}", (0, 160 + i * 200, 1080, 350 + i * 200))
            for i, n in enumerate((1234, 1235, 1236))
        ],
        _btn("orders.add", "New order", (800, 1900, 1040, 2000)),
    ]
    page = [_el("Order 1234", bounds=(40, 60, 600, 140))] if own_heading else [_root("")]
    detail = listing + [
        *page,
        _el("Delivered", bounds=(40, 200, 1040, 260)),
        _el("€24.00", rid="order_detail.amount", bounds=(40, 300, 600, 360)),
        _btn("order_detail.track", "Track", (40, 400, 600, 460)),
    ]
    home = [
        _root("home.root"),
        _el("Home", bounds=(40, 60, 600, 140)),
        _btn("home.orders", "Orders", (0, 400, 1080, 500)),
    ]
    result = _result(
        ("home", home),
        ("list", listing),
        ("detail", detail),
        edges=[("home", home[2], "list"), ("list", listing[2], "detail")],
        back=[("detail", "list")],
    )
    assert [g.members for g in analyze(result, PKG).groups] == [["home"], ["list"], ["detail"]]


def _ios(cls, name="", label="", value="", bounds=(0, 0, 390, 44)):
    clickable = cls in ("Button", "TextField", "SecureTextField")
    return CrawlElement(name, value, label, cls, clickable, bounds)


def _nav_bar(title):
    # WDA reports the navigation bar's name as its title, with no label: it reads as an id.
    return [_ios("NavigationBar", title, "", "", (0, 47, 390, 91)), _ios("StaticText", title, title, title)]


def _ios_text(text, top):
    return _ios("StaticText", text, text, text, (16, top, 374, top + 30))


def _ios_control(cls, label, top):
    return _ios(cls, label, label, "", (16, top, 374, top + 50))


def _ios_sign_in():
    sign_in = _nav_bar("Sign in") + [
        _ios_control("TextField", "Email", 140),
        _ios_control("SecureTextField", "Password", 210),
        _ios_control("Button", "Forgot password?", 280),
        _ios_control("Button", "Continue", 680),
    ]
    code = _nav_bar("Sign in") + [
        _ios_text("Enter the 6-digit code we sent you", 140),
        *[_ios("TextField", "", "Digit", "", (16 + i * 60, 220, 66 + i * 60, 280)) for i in range(6)],
        _ios_control("Button", "Resend code", 600),
        _ios_control("Button", "Verify", 680),
    ]
    welcome = [_ios_text("Welcome", 200), _ios_control("Button", "Sign in", 600)]
    screens = [("welcome", welcome), ("sign_in", sign_in), ("code", code)]
    return screens, [("welcome", welcome[1], "sign_in"), ("sign_in", sign_in[-1], "code")], [("code", "sign_in")]


def _ios_send_money():
    amount = _nav_bar("Send money") + [
        _ios_text("Amount", 120),
        _ios_control("TextField", "Amount", 160),
        _ios_control("TextField", "Recipient", 270),
        _ios_control("Button", "Continue", 680),
    ]
    review = _nav_bar("Send money") + [
        _ios_text("Review", 120),
        _ios_text("To Alice Smith", 170),
        _ios_text("€50.00", 210),
        _ios_control("Button", "Edit", 600),
        _ios_control("Button", "Confirm and send", 680),
    ]
    done = _nav_bar("Send money") + [_ios_text("Money sent", 320), _ios_control("Button", "Done", 680)]
    payments = _nav_bar("Payments") + [_ios_control("Button", "Send money", 120)]
    screens = [("payments", payments), ("amount", amount), ("review", review), ("done", done)]
    edges = [("payments", payments[2], "amount"), ("amount", amount[-1], "review"), ("review", review[-1], "done")]
    return screens, edges, [("amount", "payments"), ("review", "amount")]


def _android_wizard(step_ids):
    # Only Next, Back and the progress line carry ids (React Native testIDs on the buttons alone);
    # the fields have none. ``step_ids`` adds a step container per step: signup.step.1, .2, .3.
    def step(n, *fields):
        container = [_el(rid=f"signup.step.{n}", bounds=(0, 350, 1080, 1700), cls="LinearLayout")] if step_ids else []
        inputs = [_field(text=hint, bounds=(0, 400 + i * 150, 1080, 520 + i * 150)) for i, hint in enumerate(fields)]
        return [
            *container,
            _el("Create account", bounds=(0, 100, 1080, 200)),
            _el(f"Step {n} of 3", rid="signup.progress", bounds=(0, 220, 1080, 280)),
            *inputs,
            _btn("signup.next", "Next", (0, 1800, 540, 1900)),
            _btn("signup.back", "Back", (540, 1800, 1080, 1900)),
        ]

    home = [_el("Welcome", bounds=(0, 100, 1080, 200)), _btn("home.signup", "Sign up", (0, 500, 1080, 600))]
    one, two, three = step(1, "Name", "Email"), step(2, "Password", "Confirm password"), step(3, "Phone")
    screens = [("home", home), ("one", one), ("two", two), ("three", three)]
    edges = [("home", home[1], "one"), ("one", one[-2], "two"), ("two", two[-2], "three")]
    return screens, edges, [("two", "one"), ("three", "two")]


@pytest.mark.parametrize(
    "flow,package",
    [
        (_ios_sign_in, ""),
        (_ios_send_money, ""),
        (lambda: _android_wizard(step_ids=False), PKG),
        (lambda: _android_wizard(step_ids=True), PKG),
    ],
    ids=["ios-sign-in-to-code", "ios-send-money", "android-wizard", "android-wizard-step-containers"],
)
def test_flow_steps_whose_only_ids_are_a_title_or_the_wizard_buttons_stay_apart(flow, package):
    # Each step shows the same few ids (a navigation-bar title; Next, Back and the progress line),
    # so one reads as the other plus nothing. Those ids name none of its fields: they do not say
    # what the screen is.
    screens, edges, back = flow()
    platform = {"platform": "ios"} if not package else {}
    result = _result(*((fp, elements, platform) for fp, elements in screens), edges=edges, back=back)
    analysis = analyze(result, package)
    assert [g.members for g in analysis.groups] == [[fp] for fp, _ in screens]
    assert not any(line.startswith("joined") for line in analysis.report)


def test_cards_and_home_with_a_banner_stay_apart():
    def tabs():
        return [
            _btn("tab.home", "Home", (0, 2000, 360, 2220)),
            _btn("tab.cards", "Cards", (360, 2000, 720, 2220)),
            _btn("tab.profile", "Profile", (720, 2000, 1080, 2220)),
        ]

    home = [
        _root("home.root"),
        _el("Home", bounds=(0, 150, 1080, 250)),
        _el("€1,204.55", rid="home.balance", bounds=(0, 300, 1080, 400)),
        _btn("home.send", "Send", (0, 500, 1080, 600)),
        *tabs(),
    ]
    banner = home[:4] + [
        _el("Get 5% cashback", rid="promo.banner", bounds=(0, 700, 1080, 800)),
        _btn("promo.close", "Close", (900, 700, 1080, 800)),
        *tabs(),
    ]
    cards = [_root("cards.root"), _el("Cards", bounds=(0, 150, 1080, 250)), _btn("cards.add", "Add card"), *tabs()]
    profile = [
        _root("profile.root"),
        _el("Profile", bounds=(0, 150, 1080, 250)),
        _btn("profile.logout", "Log out"),
        *tabs(),
    ]
    result = _result(
        ("banner", banner),
        ("home", home),
        ("cards", cards),
        ("profile", profile),
        edges=[
            ("banner", banner[5], "home"),
            ("home", home[5], "cards"),
            ("cards", cards[-1], "profile"),
            ("profile", profile[3], "home"),
        ],
    )
    analysis = analyze(result, PKG)
    assert _partition(analysis) == {frozenset({"banner", "home"}), frozenset({"cards"}), frozenset({"profile"})}
    assert "banner" in analysis.groups[0].members


# --- M3: an id-less form -------------------------------------------------------------------------


def _idless_login(error=False, typed=""):
    elements = [
        _el("Sign in", bounds=(0, 150, 1080, 250)),
        _field(text=typed or "Email", bounds=(0, 400, 1080, 500)),
        _field(text="••••" if typed else "Password", bounds=(0, 550, 1080, 650)),
        _btn("", "Continue", (0, 800, 1080, 900)),
    ]
    if error:
        elements.insert(3, _el("Invalid credentials", bounds=(0, 700, 1080, 750)))
    return elements


def test_an_idless_login_before_and_after_a_failed_submit_is_one_screen():
    # The probe types form_values._invalid_value: "not-an-email" into Email, a masked "1" into Password.
    before, after = _idless_login(), _idless_login(error=True, typed="not-an-email")
    result = _result(("login", before), ("login_error", after), edges=[("login", before[-1], "login_error", "probe")])
    analysis = analyze(result, PKG)
    assert len(analysis.groups) == 1
    assert any("M3" in line for line in analysis.report)


def test_an_idless_probe_that_advances_to_the_next_step_does_not_join_it():
    # The invalid submit wrongly went on to step 2 (the validation bug the probe exists to find).
    # Step 2 keeps the heading and the button and adds a field: a failed submit shows an error,
    # never a new field.
    def field(hint, y):
        return _field(text=hint, bounds=(0, y, 1080, y + 100))

    step1 = [
        _el("Create account", bounds=(0, 150, 1080, 250)),
        field("Email", 400),
        field("Password", 550),
        _btn("", "Next", (0, 1800, 1080, 1900)),
    ]
    step2 = [
        _el("Create account", bounds=(0, 150, 1080, 250)),
        field("Full name", 400),
        field("Phone", 550),
        field("Date of birth", 700),
        _btn("", "Next", (0, 1800, 1080, 1900)),
    ]
    result = _result(("step1", step1), ("step2", step2), edges=[("step1", step1[-1], "step2", "probe")])
    assert len(analyze(result, PKG).groups) == 2


def test_an_idless_probe_that_advances_to_a_step_with_as_many_fields_does_not_join_it():
    # Step 2 shows as many fields as step 1 and adds a helper line, so the label shapes are
    # variants. Its fields show their own hints, which the probe never typed ("not-an-email"
    # into Email, "1" into Password).
    def field(hint, y):
        return _field(text=hint, bounds=(0, y, 1080, y + 100))

    step1 = [
        _el("Create account", bounds=(0, 150, 1080, 250)),
        field("Email", 400),
        field("Password", 550),
        _btn("", "Next", (0, 1800, 1080, 1900)),
    ]
    step2 = [
        _el("Create account", bounds=(0, 150, 1080, 250)),
        field("Full name", 400),
        field("Phone", 550),
        _el("We will text you a code", bounds=(0, 700, 1080, 760)),
        _btn("", "Next", (0, 1800, 1080, 1900)),
    ]
    result = _result(("step1", step1), ("step2", step2), edges=[("step1", step1[-1], "step2", "probe")])
    analysis = analyze(result, PKG)
    assert [g.members for g in analysis.groups] == [["step1"], ["step2"]]
    assert not any(line.startswith("joined") for line in analysis.report)


@pytest.mark.parametrize("step", ["email-to-password", "phone-to-code"])
def test_an_idless_probe_that_advances_to_a_masked_or_empty_field_does_not_join_it(step):
    # The invalid submit wrongly went on: an email-first sign-in to its password step, or a phone
    # step to a code step whose field shows no placeholder. Each keeps the heading, the button and
    # one field, and adds a link. A masked field where an email was asked for is another field,
    # and so is an empty one where a hint was: a field cleared after a failed submit shows its
    # hint again.
    title = "Sign in" if step == "email-to-password" else "Verify your phone"
    hint, link = ("Email", "Forgot password?") if step == "email-to-password" else ("Phone number", "Resend code")
    second = _field(text="Password" if step == "email-to-password" else "", bounds=(0, 400, 1080, 500))
    second.password = step == "email-to-password"
    before = [
        _el(title, bounds=(0, 150, 1080, 250)),
        _field(text=hint, bounds=(0, 400, 1080, 500)),
        _btn("", "Continue", (0, 800, 1080, 900)),
    ]
    after = [
        _el(title, bounds=(0, 150, 1080, 250)),
        second,
        _btn("", link, (600, 520, 1080, 580)),
        _btn("", "Continue", (0, 800, 1080, 900)),
    ]
    result = _result(("before", before), ("after", after), edges=[("before", before[-1], "after", "probe")])
    analysis = analyze(result, PKG)
    assert [g.members for g in analysis.groups] == [["before"], ["after"]]
    assert not any(line.startswith("joined") for line in analysis.report)


def test_idless_screens_stay_singletons_as_today():
    # No ids and no probe: nothing proves two id-less screens are one, so each is its own page.
    before, after = _idless_login(), _idless_login(error=True)
    other = [_el("Help"), _btn("", "Contact us")]
    result = _result(
        ("login", before), ("login_error", after), ("help", other), edges=[("login", before[-1], "login_error")]
    )
    analysis = analyze(result, PKG)
    assert [g.members for g in analysis.groups] == [["login"], ["login_error"], ["help"]]
    assert analysis.report == []


# --- cannot-links --------------------------------------------------------------------------------


def test_a_defect_state_stays_a_singleton():
    home = [_el("Home"), _btn("home.pay", "Pay"), _btn("home.cards", "Cards", (0, 1200, 1080, 1300))]
    broken = home + [_el("Something went wrong", rid="home.error", bounds=(0, 1400, 1080, 1500))]
    result = _result(
        ("home", home),
        ("broken", broken),
        edges=[("home", home[1], "broken")],
        findings=[Finding("error_screen", "home", home[1], "broken")],
    )
    analysis = analyze(result, PKG)
    assert len(analysis.groups) == 2
    assert any("defect-only state" in line for line in analysis.report)


def test_a_webview_state_never_joins_a_native_one():
    native = [_el("Help"), _btn("help.search", "Search"), _btn("help.close", "Close", (0, 1200, 1080, 1300))]
    web = native + [_btn("help.article", "Article", (0, 1400, 1080, 1500))]
    result = _result(("native", native), ("web", web, {"toolkit": "hybrid"}), edges=[("native", native[1], "web")])
    analysis = analyze(result, PKG)
    assert len(analysis.groups) == 2
    assert any("webview and native" in line for line in analysis.report)


def test_different_roots_never_join_even_through_a_rootless_state():
    # Each rooted screen is a variant of the root-less one; the veto is between components, so
    # whichever joins first, the other is refused.
    def body(*extra):
        return [_el("Settings", bounds=(0, 150, 1080, 250)), _btn("s.x", "Wi-Fi"), *extra]

    middle = body()
    first = [_root("network.root"), *body()]
    second = [_root("privacy.root"), *body()]
    result = _result(
        ("middle", middle),
        ("first", first),
        ("second", second),
        edges=[("middle", middle[1], "first"), ("middle", middle[1], "second")],
    )
    analysis = analyze(result, PKG)
    assert not _together(analysis, "first", "second")
    assert any("different roots (network.root / privacy.root)" in line for line in analysis.report)


# --- post-checks ---------------------------------------------------------------------------------


def test_an_unanchored_chain_without_a_shared_core_dissolves():
    def ids(*names):
        return [_btn(f"p.{n}", n.upper(), (0, 300 + i * 120, 1080, 400 + i * 120)) for i, n in enumerate(names)]

    a = [_el("Profile", bounds=(0, 150, 1080, 250)), *ids("a", "b", "c", "d")]
    b = [_el("Profile", bounds=(0, 150, 1080, 250)), *ids("a", "b", "c", "d", "e", "f", "g", "h")]
    c = [_el("Profile", bounds=(0, 150, 1080, 250)), *ids("e", "f", "g", "h")]
    result = _result(("a", a), ("b", b), ("c", c), edges=[("a", a[1], "b"), ("b", b[6], "c")])
    analysis = analyze(result, PKG)
    assert len(analysis.groups) == 3
    assert any(line.startswith("dissolved") for line in analysis.report)


def test_a_group_with_no_common_identity_keeps_only_the_base_and_its_matches():
    # Feed shows a banner in one state and an empty note in the other; everything they share is
    # also in Detail's raw tree (Feed still under it, clipped), so it proves nothing.
    def feed(extra):
        return [
            _root("feed.root"),
            _el("Feed", bounds=(0, 150, 1080, 250)),
            _btn("feed.filter", "Filter", (0, 300, 540, 400)),
            _btn("feed.sort", "Sort", (540, 300, 1080, 400)),
            extra,
        ]

    with_banner = feed(_el("Welcome back", rid="feed.banner", bounds=(0, 500, 1080, 600)))
    empty = feed(_el("Nothing here", rid="feed.empty", bounds=(0, 500, 1080, 600)))
    detail = [
        _root("feed.root", (0, 0, 1080, 132)),
        _el("Feed", bounds=(0, 20, 300, 120)),
        _btn("feed.filter", "Filter", (300, 20, 600, 120)),
        _btn("feed.sort", "Sort", (600, 20, 900, 120)),
        _root("detail.root", (0, 132, 1080, 2220)),
        _el("Detail", bounds=(0, 200, 1080, 300)),
        _btn("detail.buy", "Buy"),
    ]
    result = _result(
        ("banner", with_banner),
        ("empty", empty),
        ("detail", detail),
        edges=[("banner", with_banner[4], "detail")],
    )
    analysis = analyze(result, PKG)
    assert len(analysis.groups) == 3
    assert any(line.startswith("dissolved Feed [banner]") and "proves the screen" in line for line in analysis.report)


def test_a_group_with_no_common_identity_splits_the_same_whatever_the_crawl_order():
    # x and y share alpha and beta, y and z share gamma and delta, nothing is common to all three
    # and the root and title are in Hub's tree too. Which of x and z went with y used to follow
    # whichever the crawl entered first; now no member is kept with another on a guess.
    def feed(*names):
        ids = [_btn(f"feed.{n}", n.capitalize(), (0, 300 + i * 150, 1080, 400 + i * 150)) for i, n in enumerate(names)]
        return [_root("feed.root"), _el("Feed", bounds=(0, 150, 1080, 250)), *ids]

    hub = [
        _root("feed.root", (0, 0, 1080, 132)),
        _el("Feed", bounds=(0, 20, 300, 120)),
        _root("hub.root", (0, 132, 1080, 2220)),
        _el("Hub", bounds=(0, 200, 1080, 300)),
        _btn("hub.x", "Open x", (0, 400, 1080, 500)),
        _btn("hub.z", "Open z", (0, 600, 1080, 700)),
    ]
    screens = {
        "hub": hub,
        "x": feed("alpha", "beta"),
        "y": feed("alpha", "beta", "gamma", "delta"),
        "z": feed("gamma", "delta"),
    }
    edges = [("hub", hub[4], "x"), ("hub", hub[5], "z")]
    partitions = set()
    for order in (["hub", "x", "y", "z"], ["hub", "z", "y", "x"]):
        for taps in (edges, edges[::-1]):
            analysis = analyze(_result(*((fp, screens[fp]) for fp in order), edges=taps), PKG)
            partitions.add(frozenset(_partition(analysis)))
    assert partitions == {frozenset({frozenset({"hub"}), frozenset({"x"}), frozenset({"y"}), frozenset({"z"})})}


# --- group shape ---------------------------------------------------------------------------------


def test_group_states_list_the_base_then_other_members_then_extra_states():
    full, empty = _transactions(["t01", "t02"]), _transactions([])
    home = [_el("Home"), _btn("home.all", "See all")]
    result = _result(("home", home), ("empty", empty), ("full", full), edges=[("home", home[1], "full")])
    result.screens["full"].extra_states.append(ExtraState("scroll", _transactions(["t03", "t04"])))
    group = analyze(result, PKG).groups[1]
    assert group.members == ["empty", "full"]
    assert group.base == "full"  # entered by a tap from Home
    assert group.states == [("full", 0), ("empty", 0), ("full", 1)]


def test_analysis_leaves_the_crawl_untouched():
    result, package = _load("android")
    before = copy.deepcopy(result)
    analyze(result, package)
    assert result == before


# --- real crawls ---------------------------------------------------------------------------------


def test_chaosbank_android_crawl_groups_into_four_screens():
    # Home, Notifications, Transactions (full 3, empty 4, searched 6) and the passcode gate.
    result, package = _load("android")
    analysis = analyze(result, package)
    assert _numbered(result, analysis) == [[1], [2], [3, 4, 6], [5]]
    assert [g.anchor for g in analysis.groups] == ["home.root", "notifications.root", "transactions.root", "auth.gate"]
    assert analysis.groups[2].base == list(result.screens)[2]


def test_chaosbank_ios_crawl_groups_the_markets_tabs_but_not_the_asset_details():
    # Markets is one screen in four states (watchlist, stocks twice, crypto). The AAPL, NVDA and
    # BTC details share a root and a layout but each is titled by its own asset, and a different
    # title vetoes a merge: one page per asset, as today.
    result, package = _load("ios")
    analysis = analyze(result, package)
    assert _numbered(result, analysis) == [[1], [2, 3, 4, 5], [6], [7], [8], [9], [10]]
    assert analysis.groups[1].anchor == "markets.root"
    assert any("different titles (AAPL / NVDA)" in line for line in analysis.report)


def _shuffled(result, rng):
    """The same crawl met in another order: the entry stays first (it is the launch screen)."""
    entry, *rest = list(result.screens.items())
    rng.shuffle(rest)
    shuffled = CrawlResult()
    shuffled.screens = dict([entry, *rest])
    shuffled.transitions = rng.sample(result.transitions, len(result.transitions))
    shuffled.back_returns = rng.sample(result.back_returns, len(result.back_returns))
    shuffled.findings = list(result.findings)
    return shuffled


def test_app_chrome_and_so_the_partition_do_not_depend_on_crawl_order():
    # Statements a < b < c, where a and c are no variants: the app's chrome counts the run of
    # variant states it meets first as one screen, so a, b, c in crawl order count as two screens
    # and b, a, c as one. That flips whether the app bar's "MyBank" is chrome, so whether Cards
    # and its details are titled apart, so whether the tap between them joins them.
    def bar():
        return [_el("MyBank", bounds=(0, 0, 1080, 150))]

    def statements(n):
        rows = [_el(f"Item {i}", rid=f"st.f{i}x", bounds=(0, 300 + i * 100, 1080, 390 + i * 100)) for i in range(n)]
        return bar() + [_el("Statements", bounds=(0, 200, 1080, 280))] + rows

    def cards(title, *extra):
        return bar() + [
            _el(title, bounds=(0, 200, 1080, 280)),
            _el(rid="cards.list", bounds=(0, 300, 1080, 1500), cls="androidx.recyclerview.widget.RecyclerView"),
            _btn("cards.row", "Visa 1234", (0, 300, 1080, 450)),
            _btn("cards.add", "Add card", (0, 1600, 1080, 1700)),
            *extra,
        ]

    screens = {
        "e": bar() + [_el("Home", bounds=(0, 200, 1080, 280)), _btn("home.cards", "Cards")],
        "a": statements(2),
        "b": statements(4),
        "c": statements(8),
        "r": cards("Cards"),
        "s": cards("Card details", _btn("cards.freeze", "Freeze", (0, 290, 1080, 380))),
        "p": [_el("Sign in", bounds=(0, 200, 1080, 280)), _btn("auth.go", "Go")],
        "q": [_el("Help", bounds=(0, 200, 1080, 280)), _btn("help.chat", "Chat")],
        "t": [_el("Offers", bounds=(0, 200, 1080, 280)), _btn("offers.claim", "Claim")],
    }
    partitions = set()
    for order in ("eabcrspqt", "ebacrspqt"):
        result = _result(*((fp, screens[fp]) for fp in order), edges=[("r", screens["r"][3], "s")])
        partitions.add(frozenset(_partition(analyze(result, PKG))))
    assert partitions == {frozenset(frozenset({fp}) for fp in "eabcrspqt")}


@pytest.mark.parametrize("name", ["android", "ios"])
def test_the_partition_does_not_depend_on_crawl_order(name):
    result, package = _load(name)
    original = analyze(result, package)
    expected = _partition(original)
    decisions = [line for line in original.report if line.startswith(("joined", "kept apart"))]
    rng = random.Random(1234)
    for _ in range(8):
        shuffled = _shuffled(result, rng)
        analysis = analyze(shuffled, package)
        assert _partition(analysis) == expected
        assert [line for line in analysis.report if line.startswith(("joined", "kept apart"))] == decisions
        order = list(shuffled.screens)
        assert order[0] in analysis.groups[0].members
        assert [order.index(g.members[0]) for g in analysis.groups] == sorted(
            order.index(g.members[0]) for g in analysis.groups
        )
        assert all(analysis.group_of[fp] == i for i, g in enumerate(analysis.groups) for fp in g.members)
        assert sorted(analysis.group_of) == sorted(order)
