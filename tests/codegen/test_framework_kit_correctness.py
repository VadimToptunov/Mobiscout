"""Correctness gates for the Page-Object / BDD framework kits (every framework target).

Each test pins one defect class the framework model or a renderer used to have: a method
a scenario calls but no page defines, a "stays on this screen" check that the next screen
satisfies, synthetic crawl edges wired as navigation, a crawl defect enshrined as an
ordinary test, colliding page/element names, and app text breaking a comment."""

import ast
import re

import pytest

from framework.codegen.framework_model import build_framework_model
from framework.crawler.app_crawler import CrawlElement, CrawlResult, CrawlScreen
from framework.crawler.page_kit import _TARGET_FRAMEWORKS, FRAMEWORK_ONLY_TARGETS
from framework.crawler.to_codegen import build_test_model

RENDERERS = {**_TARGET_FRAMEWORKS, **FRAMEWORK_ONLY_TARGETS}
TV, ET, BT = "android.widget.TextView", "android.widget.EditText", "android.widget.Button"


@pytest.fixture(autouse=True)
def _heuristic_only(monkeypatch):
    monkeypatch.setenv("MOBISCOUT_ML_AUTOTRAIN", "0")
    monkeypatch.setenv("MOBISCOUT_ML_MODEL", "/nonexistent.pkl")


def _el(cls, text="", rid="", desc="", clk=True, y=0):
    return CrawlElement(
        resource_id=f"com.x:id/{rid}" if rid else "",
        text=text,
        content_desc=desc,
        class_name=cls,
        clickable=clk,
        bounds=(0, y, 300, y + 60),
        package="com.x",
    )


def _fm(res: CrawlResult):
    model = build_test_model(res, app_package="com.x", app_activity=".Main")
    return build_framework_model(res, model, "com.x")


# --- a tapped input field -----------------------------------------------------------


def _search_opens_screen() -> CrawlResult:
    """A search field whose TAP opens the search screen (no typing involved)."""
    search_bar = _el(ET, rid="search_bar", desc="Search products", y=100)
    home = CrawlScreen("home", [_el(TV, "Shop", clk=False), search_bar, _el(BT, "Cart", rid="cart", y=200)])
    search = CrawlScreen("search", [_el(TV, "Recent searches", clk=False), _el(BT, "Clear history", rid="clear")])
    res = CrawlResult(screens={"home": home, "search": search})
    res.transitions = [("home", search_bar, "search")]
    return res


_TAP_DEFINITION = {
    "python_pytest": r"def tap_search_products\(self\)",
    "java_testng": r"public \w+ tapSearchProducts\(\) \{",
    "kotlin_appium": r"fun tapSearchProducts\(\)",
    "js_webdriverio": r"async tapSearchProducts\(\) \{",
    "csharp_nunit": r"public \w+ TapSearchProducts\(\)",
}


@pytest.mark.parametrize("target", sorted(_TAP_DEFINITION))
def test_a_tapped_input_gets_a_tap_method(target):
    fm = _fm(_search_opens_screen())
    assert any(c.op == "tap" and c.element == "search_products" for sc in fm.scenarios for c in sc.calls)
    source = "\n".join(RENDERERS[target](fm).values())
    assert re.search(_TAP_DEFINITION[target], source), f"{target}: tap on the search field is called, never defined"
    # The field is still typeable — the tap is added, not swapped for the enter.
    assert re.search(r"enter_search_products|enterSearchProducts|EnterSearchProducts", source)


# --- "the form did not advance" -------------------------------------------------------


def _shared_toolbar_id() -> CrawlResult:
    """Each wizard step titles itself in a toolbar whose resource-id every step reuses."""
    signup = CrawlScreen(
        "signup",
        [
            _el(TV, "Create account", rid="toolbar_title", clk=False),
            _el(ET, rid="email", desc="Email", y=100),
            _el(BT, "Continue", rid="next", y=200),
        ],
    )
    welcome = CrawlScreen(
        "welcome", [_el(TV, "Welcome aboard", rid="toolbar_title", clk=False), _el(BT, "Get started", rid="start")]
    )
    res = CrawlResult(screens={"signup": signup, "welcome": welcome})
    res.transitions = [("signup", _el(BT, "Continue", rid="next", y=200), "welcome")]
    return res


def _shared_input_id() -> CrawlResult:
    """The next step reuses the input's resource-id (and the Continue button outright)."""
    s1 = CrawlScreen("s1", [_el(ET, rid="input", desc="Email", y=100), _el(BT, "Continue", rid="next", y=200)])
    s2 = CrawlScreen(
        "s2",
        [_el(TV, "Verify", clk=False), _el(ET, rid="input", desc="Code", y=100), _el(BT, "Continue", rid="next")],
    )
    res = CrawlResult(screens={"s1": s1, "s2": s2})
    res.transitions = [("s1", _el(BT, "Continue", rid="next", y=200), "s2")]
    return res


@pytest.mark.parametrize("fixture", [_shared_toolbar_id, _shared_input_id])
def test_identity_never_resolves_on_another_screen(fixture):
    fm = _fm(fixture())
    for page in fm.pages:
        if page.identity is None:
            continue
        ident = page.element(page.identity).selector
        elsewhere = {
            s.value
            for other in fm.pages
            if other is not page
            for e in other.elements
            for s in [e.selector, *e.selector.fallbacks]
        }
        chain = [s.value for s in [ident, *ident.fallbacks]]
        assert not set(chain) & elsewhere, f"{page.name} identity {chain} also resolves on another screen"


@pytest.mark.parametrize("fixture", [_shared_toolbar_id, _shared_input_id])
def test_a_rejected_form_check_cannot_heal_onto_the_next_screen(fixture):
    fm = _fm(fixture())
    negatives = [sc for sc in fm.scenarios if sc.name.startswith("rejects_")]
    assert negatives, "fixture must yield negative form cases"
    for sc in negatives:
        last = sc.calls[-1]
        page = fm.page(last.page)
        key = page.identity if last.op == "is_displayed" else last.element
        sel = page.element(key).selector
        chain = {s.value for s in [sel, *sel.fallbacks]}
        others = {
            s.value for p in fm.pages if p is not page for e in p.elements for s in [e.selector, *e.selector.fallbacks]
        }
        assert not chain & others, f"{sc.name}: the 'still here' check also matches another screen: {chain & others}"


# --- synthetic crawl edges ------------------------------------------------------------


def test_a_gate_edge_is_not_wired_as_navigation():
    from framework.crawler.models import Transition

    email = _el(ET, rid="email", desc="Email", y=100)
    login = CrawlScreen(
        "login",
        [
            _el(TV, "Sign in to Acme", clk=False),
            email,
            _el(ET, rid="pwd", desc="Password"),
            _el(BT, "Log in", rid="go"),
        ],
    )
    home = CrawlScreen("home", [_el(TV, "Dashboard", clk=False), _el(BT, "Transfers", rid="tx", y=100)])
    res = CrawlResult(screens={"login": login, "home": home})
    # The crawler's synthetic auth crossing, labelled with the gate's first control.
    res.transitions = [Transition("login", email, "home", kind="gate")]
    res.gated = {"home"}
    fm = _fm(res)
    assert fm.pages[0].element("email").navigates_to is None
    assert not [sc.name for sc in fm.scenarios if "_opens_" in sc.name]


def test_a_probe_edge_is_not_wired_as_navigation():
    from framework.crawler.models import Transition

    submit = _el(BT, "Continue", rid="go", y=200)
    form = CrawlScreen("form", [_el(TV, "Your details", clk=False), _el(ET, rid="mail", desc="Email", y=100), submit])
    err = CrawlScreen("err", [_el(TV, "Check your email", clk=False), _el(BT, "Try again", rid="retry", y=100)])
    ok = CrawlScreen("ok", [_el(TV, "All set", clk=False), _el(BT, "Done", rid="done", y=100)])
    res = CrawlResult(screens={"form": form, "err": err, "ok": ok})
    # Recorded first: the form submitted with invalid data to reach its error state.
    res.transitions = [Transition("form", submit, "err", kind="probe"), Transition("form", submit, "ok", kind="tap")]
    fm = _fm(res)
    assert fm.pages[0].element("continue_").navigates_to == "AllSet"
    assert not [sc.name for sc in fm.scenarios if "check_your_email" in sc.name and "_opens_" in sc.name]


# --- a crawl defect -------------------------------------------------------------------


def test_a_defect_is_tested_as_a_defect_only():
    from framework.crawler.models import Finding, Transition

    load = _el(BT, "Load statements", rid="load", y=100)
    home = CrawlScreen("home", [_el(TV, "Accounts", clk=False), load, _el(BT, "Settings", rid="settings", y=200)])
    err = CrawlScreen("err", [_el(TV, "Something went wrong", clk=False), _el(BT, "Retry", rid="retry", y=100)])
    res = CrawlResult(screens={"home": home, "err": err})
    res.transitions = [Transition("home", load, "err")]
    res.findings = [Finding("error_screen", "home", load, "err", "Something went wrong")]
    fm = _fm(res)
    error_page = fm.pages[1].name
    defects = [sc for sc in fm.scenarios if sc.defect]
    assert defects, "the defect test stays"
    # No ordinary test asserts the bug: not "Load statements opens the error screen", not
    # "the error screen shows its controls" — both pass only while the bug is there.
    enshrined = [sc.name for sc in fm.scenarios if not sc.defect and any(c.page == error_page for c in sc.calls)]
    assert not enshrined, enshrined
    assert fm.pages[0].element("load_statements").navigates_to is None
