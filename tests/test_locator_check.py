"""Static siblings that share one resource-id (keypad keys, a segmented control) must each
get a locator that resolves to exactly that element — a bare shared id taps the FIRST
match, so `tap_e_5` tapped "1". Plus the pure locator self-check that proves it against the
recorded screen state (framework/crawler/locator_check.py)."""

from itertools import combinations

import pytest

from framework.codegen.ir import Selector, SelectorStrategy
from framework.crawler.app_crawler import CrawlElement, CrawlResult, CrawlScreen
from framework.crawler.locator_check import ambiguous_locators, resolve, resolves_to
from framework.crawler.page_kit import build_framework_kit
from framework.crawler.to_codegen import _ASSERTABLE_SCORE, build_test_model, selector_for

_KEYS = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "0"]


def _android(text="", rid="", desc="", cls="android.widget.Button", x=0, clk=True):
    return CrawlElement(
        resource_id=(f"com.x:id/{rid}" if rid else ""),
        text=text,
        content_desc=desc,
        class_name=cls,
        clickable=clk,
        bounds=(x, 0, x + 50, 50),
        package="com.x",
    )


def _ios(label="", ident="", value="", cls="Button", x=0, clk=True):
    return CrawlElement(
        resource_id=ident, text=value, content_desc=label, class_name=cls, clickable=clk, bounds=(x, 0, x + 50, 50)
    )


def _keypad(platform):
    title = (
        _ios("Enter passcode", cls="StaticText", clk=False)
        if platform == "ios"
        else _android("Enter passcode", cls="android.widget.TextView", clk=False)
    )
    keys = [
        _ios(k, ident="key", x=50 * i) if platform == "ios" else _android(k, rid="key", x=50 * i)
        for i, k in enumerate(_KEYS)
    ]
    return [title, *keys]


def _segmented(platform):
    if platform == "ios":
        return [_ios(c, ident="segment", x=60 * i) for i, c in enumerate(("EUR", "USD", "GBP"))]
    return [_android(c, rid="segment", x=60 * i) for i, c in enumerate(("EUR", "USD", "GBP"))]


def _result(elements, platform):
    return CrawlResult(screens={"s": CrawlScreen("s", elements, platform=platform)})


@pytest.mark.parametrize("platform", ["android", "ios"])
@pytest.mark.parametrize("fixture", [_keypad, _segmented])
def test_shared_id_siblings_get_pairwise_distinct_exact_locators(fixture, platform):
    elements = fixture(platform)
    siblings = [e for e in elements if e.resource_id]
    sels = [selector_for(e, elements, platform) for e in siblings]
    primaries = [(s.strategy, s.value) for s in sels]
    for a, b in combinations(primaries, 2):
        assert a != b, f"two siblings share a primary locator: {a}"
    for element, sel in zip(siblings, sels):
        # Every tier, the self-healing fallbacks too, lands on this element and no other.
        for tier in [sel, *sel.fallbacks]:
            assert resolves_to(tier, element, elements, platform), f"{tier} does not resolve to {element.label!r}"
    assert ambiguous_locators(_result(elements, platform), "" if platform == "ios" else "com.x") == []


def test_android_segment_is_located_by_its_label_first_then_id_and_label():
    elements = _segmented("android")
    sel = selector_for(elements[1], elements, "android")  # the "USD" segment
    assert (sel.strategy, sel.value) == (SelectorStrategy.TEXT, "USD")
    assert [(f.strategy, f.value) for f in sel.fallbacks] == [
        (SelectorStrategy.XPATH, '//*[@resource-id="com.x:id/segment" and @text="USD"]')
    ]


def test_ios_segment_is_located_by_its_label_first_then_name_and_label():
    elements = _segmented("ios")
    sel = selector_for(elements[1], elements, "ios")
    assert (sel.strategy, sel.value) == (SelectorStrategy.XPATH, '//*[@label="USD" or @name="USD"]')
    assert [(f.strategy, f.value) for f in sel.fallbacks] == [
        (SelectorStrategy.XPATH, '//*[@name="segment" and @label="USD"]')
    ]


def test_id_and_label_is_primary_when_the_label_alone_is_not_unique():
    # The display above the keypad already reads "5": the label tier would tap it.
    elements = [_android("5", rid="display", cls="android.widget.TextView", clk=False), *_keypad("android")[1:]]
    sel = selector_for(elements[5], elements, "android")
    assert (sel.strategy, sel.value) == (SelectorStrategy.XPATH, '//*[@resource-id="com.x:id/key" and @text="5"]')
    assert sel.fallbacks == []
    assert resolves_to(sel, elements[5], elements, "android")


def test_data_rows_sharing_an_id_keep_todays_locator():
    # A shared id over data text (amounts) is a list, not static siblings: pinning a row
    # to its amount would tie the test to this run's data. Collections handle these.
    rows = [_android("+€69.52", rid="txn_amount"), _android("-€12.00", rid="txn_amount", x=60)]
    sel = selector_for(rows[0], rows, "android")
    assert (sel.strategy, sel.value) == (SelectorStrategy.ID, "com.x:id/txn_amount")


def test_a_unique_id_is_unchanged_when_the_element_is_a_copy_of_its_sibling():
    # Transitions carry their own copy of the tapped element; it is not a second sharer.
    elements = [_android("Sign in", rid="signin"), _android("Help", rid="help", x=60)]
    sel = selector_for(_android("Sign in", rid="signin"), elements, "android")
    assert (sel.strategy, sel.value) == (SelectorStrategy.ID, "com.x:id/signin")


# --- the matcher itself ---------------------------------------------------------------


def test_resolve_android_strategies():
    els = _keypad("android")
    assert resolve(Selector(SelectorStrategy.ID, "com.x:id/key"), els, "android") == els[1:]
    assert resolve(Selector(SelectorStrategy.TEXT, "5"), els, "android") == [els[5]]
    assert resolve(Selector(SelectorStrategy.CLASS_NAME, "android.widget.TextView"), els, "android") == [els[0]]
    desc = [_android(desc="Delete", rid="key_delete")]
    assert resolve(Selector(SelectorStrategy.ACCESSIBILITY_ID, "Delete"), desc, "android") == desc


def test_resolve_ios_strategies():
    els = _keypad("ios")
    assert resolve(Selector(SelectorStrategy.ACCESSIBILITY_ID, "key"), els, "ios") == els[1:]
    assert resolve(Selector(SelectorStrategy.TEXT, "5"), els, "ios") == [els[5]]  # @label or @name
    assert resolve(Selector(SelectorStrategy.CLASS_NAME, "XCUIElementTypeStaticText"), els, "ios") == [els[0]]


def test_resolve_xpath_and_or_and_concat_literals():
    els = [_android('it\'s "5"', rid="key"), _android("6", rid="key", x=60)]
    both = 'concat("it\'s ", \'"\', "5", \'"\')'
    assert resolve(Selector(SelectorStrategy.XPATH, f"//*[@text={both}]"), els, "android") == [els[0]]
    either = "//*[@text='6' or @resource-id='com.x:id/none']"
    assert resolve(Selector(SelectorStrategy.XPATH, either), els, "android") == [els[1]]


@pytest.mark.parametrize(
    "selector",
    [
        Selector(SelectorStrategy.XPATH, "(//android.widget.Button)[1]"),  # positional
        Selector(SelectorStrategy.XPATH, "//*[contains(@text,'5')]"),  # a function
        Selector(SelectorStrategy.XPATH, "//*[@text='5' and @class='a' or @package='b']"),  # mixed connectives
        Selector(SelectorStrategy.XPATH, "//*[@label='5']"),  # an iOS attribute on Android
        Selector(SelectorStrategy.FLUTTER_KEY, "key"),
    ],
)
def test_unrecognised_forms_are_unchecked_not_guessed(selector):
    assert resolve(selector, _keypad("android"), "android") is None
    assert resolves_to(selector, _keypad("android")[1], _keypad("android"), "android") is None


def test_ambiguous_locators_reports_a_shared_bare_id():
    # Two siblings sharing an id with no label to tell them apart: today's ID locator
    # is the best there is, and the self-check names it.
    elements = [_android(rid="row"), _android(rid="row", x=60)]
    findings = ambiguous_locators(_result(elements, "android"), "com.x")
    assert findings and "com.x:id/row" in findings[0] and "matches 2 elements" in findings[0]


# --- a keypad-only screen keeps its assertions -----------------------------------------


def _passcode_crawl(platform):
    """start -[Unlock]-> a keypad screen with nothing but the shared-id keys (Android), or
    the keys plus a StaticText title (iOS)."""
    if platform == "ios":
        unlock = _ios("Unlock", ident="unlock")
        pad = _keypad("ios")
    else:
        unlock = _android("Unlock", rid="unlock")
        pad = _keypad("android")[1:]  # keys only: no title to fall back on
    return CrawlResult(
        screens={
            "start": CrawlScreen("start", [unlock], platform=platform),
            "pad": CrawlScreen("pad", pad, platform=platform),
        },
        transitions=[("start", unlock, "pad")],
    )


@pytest.mark.parametrize("platform", ["android", "ios"])
def test_a_one_character_key_is_located_by_id_and_label_first(platform):
    # A one-character label scores below the assert bar (short text reads as dynamic); the
    # exact id + label tier scores as the id does, so it leads and keeps the key assertable.
    elements = _keypad(platform)
    sel = selector_for(elements[5], elements, platform)
    id_attr = "name" if platform == "ios" else "resource-id"
    rid = "key" if platform == "ios" else "com.x:id/key"
    attr = "label" if platform == "ios" else "text"
    assert (sel.strategy, sel.value) == (SelectorStrategy.XPATH, f'//*[@{id_attr}="{rid}" and @{attr}="5"]')
    assert sel.score >= _ASSERTABLE_SCORE
    assert all(resolves_to(t, elements[5], elements, platform) for t in [sel, *sel.fallbacks])


@pytest.mark.parametrize("platform", ["android", "ios"])
def test_a_keypad_screen_keeps_its_state_case(platform):
    model = build_test_model(_passcode_crawl(platform), "" if platform == "ios" else "com.x")
    pad_cases = [c for c in model.cases if "pad" in c.name and "shows_expected_controls" in c.name]
    assert pad_cases, [c.name for c in model.cases]


def test_a_keypad_screen_keeps_a_pom_test_that_proves_arrival():
    # The keys are the screen's only identity: dropping them skipped "Unlock opens" outright.
    result = _passcode_crawl("android")
    kit = build_framework_kit(result, build_test_model(result, "com.x"), "com.x")
    pad_tests = kit["tests/test_screen2.py"]
    assert "pytest.mark.skip" not in pad_tests
    assert "screen2_page = unlock_page.tap_unlock()\n    assert screen2_page.is_displayed()" in pad_tests
