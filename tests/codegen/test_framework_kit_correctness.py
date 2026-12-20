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
    # Left out loudly, never silently: each one is reported as skipped, with the reason.
    assert [sc.name for sc in fm.skipped if "error screen of a recorded defect" in (sc.skip or "")]


def _error_on_an_ordinary_page() -> CrawlResult:
    """Cards links to Home (the entry page) and to Accounts, which Home's tap also enters. A
    defect tap that met "Something went wrong" in one of those pages' labels has the page's own
    fingerprint (fingerprints ignore text when a resource-id is present)."""
    from framework.crawler.models import Transition

    to_acc, to_cards = _el(BT, "Accounts", rid="to_acc", y=100), _el(BT, "Cards", rid="to_cards", y=200)
    see_acc, go_home = _el(BT, "See accounts", rid="see_acc", y=100), _el(BT, "Back home", rid="go_home", y=200)
    home = CrawlScreen("home", [_el(TV, "Home", rid="title", clk=False), to_acc, to_cards])
    accounts = CrawlScreen(
        "accounts",
        [_el(TV, "Accounts", rid="title", clk=False), _el(TV, "$1,234.00", rid="balance", clk=False, y=50)],
    )
    cards = CrawlScreen("cards", [_el(TV, "Cards", rid="title", clk=False), see_acc, go_home])
    res = CrawlResult(screens={"home": home, "accounts": accounts, "cards": cards})
    res.transitions = [
        Transition("home", to_acc, "accounts"),
        Transition("home", to_cards, "cards"),
        Transition("cards", see_acc, "accounts"),
        Transition("cards", go_home, "home"),
    ]
    return res


@pytest.mark.parametrize("dst", ["home", "accounts"])
def test_a_page_that_once_showed_an_error_keeps_its_tests(dst):
    from framework.crawler.models import Finding

    baseline = _fm(_error_on_an_ordinary_page())
    res = _error_on_an_ordinary_page()
    edge = next(t for t in res.transitions if t.src == "cards" and t.dst == dst)
    res.findings = [Finding("error_screen", "cards", edge.element, dst, "Something went wrong")]
    fm = _fm(res)
    assert [sc.name for sc in fm.scenarios if not sc.defect] == [sc.name for sc in baseline.scenarios]
    assert len(fm.skipped) == len(baseline.skipped), [sc.skip for sc in fm.skipped]
    # Only the tap that hit the error is not navigation; another tap into the same page is.
    home, cards = fm.pages[0], fm.pages[2]
    assert home.element("accounts").navigates_to == "Accounts"
    assert cards.element("see_accounts" if dst == "accounts" else "back_home").navigates_to is None


# --- a BDD step's value ---------------------------------------------------------------

# Values that used to be rewritten (quotes, backslashes, table/outline syntax, line breaks,
# runs of spaces) or could not be captured at all (empty), next to ordinary ones.
_STEP_VALUES = [
    'say "hi"',
    "C:\\",
    "x\\'y",
    "it's",
    "line 1\nline 2",
    "a|b",
    "",
    "<script>alert(1)</script>",
    "a\\nb",
    'Fees:  "Standard"  <5 EUR>',
    '\\"',
    "' OR '1'='1",
    "éèê€£¥™😀🔥",
    # Every other line boundary Python's str.splitlines (behave's parser) breaks a line at.
    "a\u2028b\u2029c\x85d\x0be\x0cf\x1cg\x1dh\x1ei",
]
_CUCUMBER_STRING = re.compile(r'"([^"\\]*(?:\\.[^"\\]*)*)"')


def _step_texts(values):
    """Every value as a plain step and as an Outline row, compiled to the step texts a runner
    matches (the Gherkin parser substitutes the un-escaped cell into the step)."""
    from gherkin.parser import Parser
    from gherkin.pickles.compiler import Compiler
    from gherkin.token_scanner import TokenScanner

    from framework.codegen.bdd_model import step_value, table_cell

    plain = "".join(
        f'  Scenario: s{i}\n    When I enter "{step_value(v)}" into Email\n\n' for i, v in enumerate(values)
    )
    rows = "".join(f"      | {table_cell(step_value(v))} |\n" for v in values)
    feature = (
        f'Feature: f\n\n{plain}  Scenario Outline: o\n    When I enter "<v>" into Email\n\n'
        f"    Examples:\n      | v |\n{rows}"
    )
    doc = Parser().parse(TokenScanner(feature))
    doc["uri"] = "f.feature"
    return [step["text"] for pickle in Compiler().compile(doc) for step in pickle["steps"]]


def _cucumber_string(text):
    """What Cucumber's {string} hands a step definition: the quoted text, with \\" and \\'
    (only those) un-escaped — cucumber-expressions' own transformer."""
    raw = _CUCUMBER_STRING.search(text).group(1)
    return raw.replace('\\"', '"').replace("\\'", "'")


def test_python_bdd_steps_capture_the_exact_value():
    import parse

    from framework.codegen.framework_bdd_python import _TEXT_TYPE

    namespace = {"re": re}
    exec(_TEXT_TYPE, namespace)  # noqa: S102 - the generated helper, run as the kit runs it
    pattern = parse.compile('I enter "{value:Text}" into Email', extra_types={"Text": namespace["text"]})
    texts = _step_texts(_STEP_VALUES)
    assert len(texts) == 2 * len(_STEP_VALUES)
    for text, value in zip(texts, _STEP_VALUES * 2):
        match = pattern.parse(text)
        assert match is not None, f"no definition captures {text!r}"
        assert match["value"] == value


def test_behave_parses_every_step_value_back_exactly():
    import parse
    from behave.parser import parse_feature

    from framework.codegen.bdd_model import step_value
    from framework.codegen.framework_bdd_python import _TEXT_TYPE

    namespace = {"re": re}
    exec(_TEXT_TYPE, namespace)  # noqa: S102 - the generated helper, run as the kit runs it
    pattern = parse.compile('I enter "{value:Text}" into Email', extra_types={"Text": namespace["text"]})
    feature = "Feature: f\n\n" + "".join(
        f'  Scenario: s{i}\n    When I enter "{step_value(v)}" into Email\n\n' for i, v in enumerate(_STEP_VALUES)
    )
    steps = [sc.steps for sc in parse_feature(feature).scenarios]
    assert [len(s) for s in steps] == [1] * len(_STEP_VALUES), "a value broke its step across lines"
    assert [pattern.parse(s[0].name)["value"] for s in steps] == _STEP_VALUES


def test_js_cucumber_steps_receive_the_exact_value(tmp_path):
    import json
    import shutil
    import subprocess

    from framework.codegen.framework_bdd_js import _JS_TEXT

    if not shutil.which("node"):
        pytest.skip("needs node")
    given = [_cucumber_string(t) for t in _step_texts(_STEP_VALUES)]
    script = tmp_path / "unescape.mjs"
    script.write_text(_JS_TEXT + f"\nconsole.log(JSON.stringify({json.dumps(given)}.map(text)));\n", encoding="utf-8")
    out = subprocess.run(["node", str(script)], capture_output=True, text=True, encoding="utf-8", check=True).stdout
    assert json.loads(out) == _STEP_VALUES * 2


def _utf16_units(text):
    """The UTF-16 code units of ``text`` — what Java's ``charAt`` and ``\\u`` escapes see."""
    raw = text.encode("utf-16-le")
    return [int.from_bytes(raw[i : i + 2], "little") for i in range(0, len(raw), 2)]


def test_java_cucumber_steps_receive_the_exact_value(tmp_path):
    import json
    import shutil
    import subprocess

    from framework.codegen.emitters._java_common import java_str
    from framework.codegen.framework_bdd_jvm import _JAVA_TEXT

    if not shutil.which("java"):
        pytest.skip("needs a JDK")
    given = [_cucumber_string(t) for t in _step_texts(_STEP_VALUES)]
    source = (
        "public class Unescape {\n"
        + _JAVA_TEXT
        # Print every char as its code point: a JDK whose stdout ignores the UTF-8 flag (the
        # Windows runner's) would turn U+2028 into "?" and fail the check, not the unescaping.
        + "    static String cps(String s) {\n"
        + "        StringBuilder b = new StringBuilder();\n"
        + "        for (int i = 0; i < s.length(); i++) b.append((int) s.charAt(i)).append(' ');\n"
        + "        return b.toString().trim();\n"
        + "    }\n"
        + "    public static void main(String[] args) {\n"
        + "".join(f"        System.out.println(cps(text({java_str(v)})));\n" for v in given)
        + "    }\n}\n"
    )
    # The single-file launcher reads the source in the platform charset (cp1252 on Windows), so
    # write it as ASCII: every non-ASCII char as a \\uXXXX escape, which javac decodes first.
    ascii_source = "".join(c if ord(c) < 128 else "".join(f"\\u{u:04x}" for u in _utf16_units(c)) for c in source)
    (tmp_path / "Unescape.java").write_text(ascii_source, encoding="ascii")
    run = subprocess.run(
        ["java", str(tmp_path / "Unescape.java")],
        capture_output=True,
        text=True,
        encoding="ascii",
        check=True,
    )
    printed = run.stdout.splitlines()

    def cps(value):  # UTF-16 code units, as Java's charAt sees them
        return " ".join(str(u) for u in _utf16_units(value))

    assert printed == [cps(v) for v in _STEP_VALUES * 2], json.dumps(given)


@pytest.mark.parametrize("target", ["python_pytest_bdd", "java_cucumber", "js_cucumber", "csharp_reqnroll"])
def test_bdd_feature_carries_the_pom_value_unaltered(target):
    # The same crawl, a text with quotes / angle brackets / a run of spaces: the POM kit
    # compares the exact text, so the BDD step must carry it (escaped, never rewritten).
    form = CrawlScreen(
        "form",
        [
            _el(TV, "Your details", clk=False),
            _el(TV, 'Fees:  "Standard"  <5 EUR>', rid="fees", clk=False, y=50),
            _el(ET, rid="mail", desc="Email", y=100),
            _el(BT, "Continue", rid="go", y=200),
        ],
    )
    done = CrawlScreen("done", [_el(TV, "All set", clk=False), _el(BT, "Done", rid="done", y=100)])
    res = CrawlResult(screens={"form": form, "done": done})
    res.transitions = [("form", _el(BT, "Continue", rid="go", y=200), "done")]
    model = build_test_model(res, app_package="com.x", app_activity=".Main", assert_values=True)
    fm = build_framework_model(res, model, "com.x")
    feature = "\n".join(c for p, c in RENDERERS[target](fm).items() if p.endswith(".feature"))
    assert 'shows "Fees:  \\"Standard\\"  <5 EUR>"' in feature, feature


# --- names --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "titles", [["Step 3", "Step", "Step"], ["Account", "Account", "Account 2"], ["Base", "Base Screen"]]
)
def test_page_names_stay_unique_and_every_target_renders(titles):
    screens = {
        f"s{i}": CrawlScreen(f"s{i}", [_el(TV, title, clk=False), _el(BT, f"Go {i}", rid=f"go{i}", y=100)])
        for i, title in enumerate(titles)
    }
    res = CrawlResult(screens=screens)
    res.transitions = [(f"s{i}", _el(BT, f"Go {i}", rid=f"go{i}", y=100), f"s{i + 1}") for i in range(len(titles) - 1)]
    fm = _fm(res)
    names = [p.name for p in fm.pages]
    assert len(names) == len(set(names)), names
    for target, render in RENDERERS.items():
        assert render(fm), target


def test_element_keys_stay_unique_in_every_naming_convention():
    from framework.codegen.emitters._naming import camel, pascal

    # Two "Tier" rows (the second deduplicated to tier_2) and a "Tier2" row: tier_2 and tier2
    # are distinct in snake_case but both tapTier2 / TapTier2 in Java, Kotlin, JS and C#.
    plans = CrawlScreen(
        "plans",
        [
            _el(TV, "Plans", clk=False),
            _el(BT, "Tier", y=100),
            _el(BT, "Tier", y=200),
            _el(BT, "Tier2", y=300),
        ],
    )
    other = CrawlScreen("other", [_el(TV, "Other", clk=False), _el(BT, "Back", rid="back", y=100)])
    fm = _fm(CrawlResult(screens={"plans": plans, "other": other}))
    for page in fm.pages:
        for convert in (pascal, camel):
            names = [convert(e.key) for e in page.elements]
            assert len(names) == len(set(names)), names
    source = "\n".join(RENDERERS["java_testng"](fm).values())
    defs = re.findall(r"public \w+ (tap\w+)\(\)", source)
    assert len(defs) == len(set(defs)), defs


def test_csharp_literal_escapes_the_line_breaks_csharp_has_and_java_lacks():
    from framework.codegen.framework_csharp import cs_str

    literal = cs_str("a\u0085b\u2028c\u2029d\ne")
    assert literal == '"a\\u0085b\\u2028c\\u2029d\\ne"'
    assert not any(ch in literal for ch in "\u0085\u2028\u2029\n\r")
