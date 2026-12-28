"""A locator is unique only if it is unique among everything the driver searches — the
page source's hidden nodes too. Found on the live iOS gate (ChaosBank, 2026-12-20): the
Exchange sheet's identity ``//*[@name="Exchange" and @label="Exchange"]`` also matched
Home's "Exchange" quick action under the sheet (visible="false"); find_element returned
that hidden one first, so ``is_displayed()`` was False and every Exchange test failed.
The parser dropped hidden nodes, so the uniqueness self-check never saw the duplicate."""

from framework.codegen.ir import ActionType
from framework.crawler.locator_check import ambiguous_locators, resolve
from framework.crawler.models import CrawlResult, CrawlScreen, Transition
from framework.crawler.page_kit import build_framework_kit
from framework.crawler.parse import parse_screen
from framework.crawler.report import inventory_json
from framework.crawler.to_codegen import _owned, build_test_model, selector_for


def _ios(kind, name="", label="", value="", x=0, y=0, w=100, h=40, visible="true", children=""):
    t = f"XCUIElementType{kind}"
    return (
        f'<{t} type="{t}" name="{name}" label="{label}" value="{value}" enabled="true" visible="{visible}" '
        f'x="{x}" y="{y}" width="{w}" height="{h}">{children}</{t}>'
    )


def _home(visible):
    return _ios(
        "Other",
        "home.root",
        w=402,
        h=874,
        visible=visible,
        children=_ios("StaticText", "Home", "Home", "Home", 16, 119, visible=visible)
        + _ios("Button", "Exchange", "Exchange", "", 20, 300, 80, 60, visible=visible)
        + _ios("Button", "Send", "Send", "", 120, 300, 80, 60, visible=visible),
    )


# The Exchange sheet as XCUITest reports it: Home's tree first (covered, visible="false"),
# then the sheet — its nav bar and title both named "Exchange", and an execute button
# labelled "Exchange" with an id of its own.
_SHEET = _ios(
    "Other",
    y=60,
    w=402,
    h=814,
    children=_ios("NavigationBar", "Exchange", "", "", 0, 60, 402, 56)
    + _ios("StaticText", "Exchange", "Exchange", "Exchange", 160, 70, 80, 30)
    + _ios("Button", "Cancel", "Cancel", "", 16, 70, 60, 30)
    + _ios("TextField", "exchange.amountField", "", "0.00", 16, 200, 370, 40)
    + _ios("Button", "exchange.executeButton", "Exchange", "", 16, 700, 370, 50),
)


def _source(body):
    return f'<?xml version="1.0"?><AppiumAUT>{_ios("Application", "ChaosBank", "ChaosBank", w=402, h=874, children=body)}</AppiumAUT>'


def _sheet_over_home():
    home = parse_screen(_source(_home("true")))
    sheet = parse_screen(_source(_home("false") + _SHEET))
    quick_action = next(e for e in home.elements if e.resource_id == "Exchange")
    result = CrawlResult(
        screens={home.fingerprint: home, sheet.fingerprint: sheet},
        transitions=[Transition(home.fingerprint, quick_action, sheet.fingerprint)],
    )
    return result, sheet


def _identity_locators(kit, page_file):
    """The locator tiers of the IDENTITY element on one generated Python page."""
    page = kit[page_file]
    identity = page.split('IDENTITY = "')[1].split('"')[0]
    return page.split(f'"{identity}": [')[1].split("]\n")[0]


def test_ios_hidden_nodes_are_kept_apart_from_the_screen_elements():
    _, sheet = _sheet_over_home()
    assert [e.resource_id for e in sheet.hidden] == ["home.root", "Home", "Exchange", "Send"]
    assert "Send" not in {e.resource_id for e in sheet.elements}
    # Not part of the screen: the fingerprint is the sheet's alone.
    assert sheet.fingerprint == parse_screen(_source(_SHEET)).fingerprint


def test_android_zero_size_nodes_are_hidden_not_elements():
    screen = parse_screen(
        "<hierarchy>"
        '<node class="android.widget.Button" resource-id="com.x:id/pay" text="Pay" package="com.x" '
        'clickable="true" bounds="[0,100][200,150]"/>'
        '<node class="android.widget.Button" resource-id="com.x:id/pay" text="Pay later" package="com.x" '
        'clickable="true" bounds="[0,0][0,0]"/>'
        "</hierarchy>"
    )
    assert [e.text for e in screen.elements] == ["Pay"]
    assert [e.text for e in screen.hidden] == ["Pay later"]
    # The id alone also finds the zero-size node, so the label tier (unique) leads.
    owned = _owned(screen, "com.x")
    sel = selector_for(screen.elements[0], owned, "android")
    assert (sel.strategy.value, sel.value) == ("text", "Pay")
    for tier in [sel, *sel.fallbacks]:
        assert resolve(tier, [*owned, *owned.hidden], "android") == [screen.elements[0]]


def test_the_exchange_page_identity_is_unique_including_hidden_nodes():
    result, sheet = _sheet_over_home()
    owned = _owned(sheet, "")
    searched = [*owned, *owned.hidden]
    title = next(e for e in owned if e.class_name == "StaticText")
    # The title cannot be told apart from the covered quick action by name + label, so it is
    # never given that XPath as if it were exact — its type tells them apart.
    title_sel = selector_for(title, owned, "ios")
    assert title_sel.value != '//*[@name="Exchange" and @label="Exchange"]'
    assert title_sel.value == '//*[@name="Exchange" and @type="XCUIElementTypeStaticText"]'
    assert resolve(title_sel, searched, "ios") == [title]

    kit = build_framework_kit(result, build_test_model(result, ""), "")
    assert "exchange.executeButton" in _identity_locators(kit, "pages/exchange_page.py")
    execute = next(e for e in owned if e.resource_id == "exchange.executeButton")
    assert resolve(selector_for(execute, owned, "ios"), searched, "ios") == [execute]


def test_locator_check_reports_a_locator_that_also_finds_a_hidden_node():
    # The covered Home shows an "Exchange" text too: neither label nor type tells the title apart.
    covered = _ios(
        "Other",
        "home.root",
        w=402,
        h=874,
        visible="false",
        children=_ios("StaticText", "Exchange", "Exchange", "Exchange", 16, 400, visible="false"),
    )
    sheet = parse_screen(_source(covered + _SHEET))
    result = CrawlResult(screens={sheet.fingerprint: sheet})
    findings = [f for f in ambiguous_locators(result, "") if f.startswith(sheet.fingerprint)]
    assert any("'Exchange'" in f and "(1 not on screen)" in f for f in findings), findings


def test_a_page_identity_never_rests_on_a_locator_that_also_finds_a_hidden_node():
    # The page is titled by its unlabelled-id "Settings" button, which would be its identity;
    # but the same button sits hidden under it (a covered screen never crawled as a page, so
    # nothing "elsewhere" rules it out) — only the hidden node does.
    visible = parse_screen(_source(_ios("Button", "", "Settings", "", 16, 119))).elements[1]
    covered = parse_screen(_source(_ios("Button", "", "Settings", "", 16, 119, visible="false"))).hidden
    save = parse_screen(_source(_ios("Button", "settings.save", "Save", "", 16, 700))).elements[1]
    start = parse_screen(_source(_ios("Button", "open", "Open", "", 16, 300)))
    for hidden, expected in (([], "Settings"), (covered, "settings.save")):
        page = CrawlScreen("settings", [visible, save], platform="ios", hidden=hidden)
        result = CrawlResult(
            screens={"start": start, "settings": page},
            transitions=[Transition("start", start.elements[1], "settings")],
        )
        kit = build_framework_kit(result, build_test_model(result, ""), "")
        assert expected in _identity_locators(kit, "pages/settings_page.py")


def _accounts(visible):
    return _ios(
        "Other",
        "accounts.root",
        w=402,
        h=874,
        visible=visible,
        children=_ios("StaticText", "My Accounts", "My Accounts", "My Accounts", 16, 119, visible=visible)
        + _ios("Button", "accounts.convert", "Convert", "", 16, 400, 200, 50, visible=visible),
    )


def _sheet_two_hops_deep():
    """Home -> My Accounts (pushed over Home) -> the Exchange sheet (over both)."""
    home = parse_screen(_source(_home("true")))
    accounts = parse_screen(_source(_home("false") + _accounts("true")))
    sheet = parse_screen(_source(_home("false") + _accounts("false") + _SHEET))
    send = next(e for e in home.elements if e.resource_id == "Send")
    convert = next(e for e in accounts.elements if e.resource_id == "accounts.convert")
    result = CrawlResult(
        screens={home.fingerprint: home, accounts.fingerprint: accounts, sheet.fingerprint: sheet},
        transitions=[
            Transition(home.fingerprint, send, accounts.fingerprint),
            Transition(accounts.fingerprint, convert, sheet.fingerprint),
        ],
    )
    return result, sheet


def _asserts(case):
    return [s.selector for s in case.steps if s.action is ActionType.ASSERT]


def test_no_assertion_on_the_sheet_rests_on_a_locator_that_also_finds_a_hidden_node():
    # The sheet's title has no exact locator: its bare id "Exchange" also finds the covered
    # quick action, which the driver returns first — never displayed, so asserting it fails
    # on a sheet that is showing. Neither the controls case nor the arrival check may use it.
    result, sheet = _sheet_over_home()
    model = build_test_model(result, "")
    on_sheet = [c for c in model.cases if c.name != "home_screen_shows_expected_controls"]
    assert any(c.name == "exchange_screen_shows_expected_controls" for c in on_sheet)
    for case in on_sheet:
        assert _asserts(case), case.name
        for sel in _asserts(case):
            assert not resolve(sel, sheet.hidden, "ios"), (case.name, sel.value)
    kit = build_framework_kit(result, model, "")
    assert "has_exchange()" not in kit["tests/test_exchange.py"]


def test_a_journey_never_proves_arrival_by_a_locator_that_also_finds_a_hidden_node():
    result, sheet = _sheet_two_hops_deep()
    journey = next(c for c in build_test_model(result, "").cases if c.name.startswith("journey_"))
    arrival = _asserts(journey)[-1]
    assert not resolve(arrival, sheet.hidden, "ios"), arrival.value


def test_the_inventory_recommends_the_locator_the_kit_uses():
    # inventory.json/.md is where the kit README sends a user for locators: it must judge
    # uniqueness against the hidden nodes too, or it recommends the gate's failing XPath.
    result, sheet = _sheet_over_home()
    row = next(s for s in inventory_json(result, "")["screens"] if s["fingerprint"] == sheet.fingerprint)
    owned = _owned(sheet, "")
    for element, inventory in zip(owned, row["elements"]):
        sel = selector_for(element, owned, "ios")
        assert (inventory["locator"]["strategy"], inventory["locator"]["value"]) == (
            (sel.strategy.value, sel.value) if sel else ("", "")
        )
    values = [e["locator"]["value"] for e in row["elements"]]
    assert '//*[@name="Exchange" and @label="Exchange"]' not in values
