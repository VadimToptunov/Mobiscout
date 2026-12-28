"""Execute an emitted kit (flat python_pytest and the POM `--style pom` layout) against a
device-free fake Appium and assert it goes green — the product's core promise ("generated
tests pass") turned from a py_compile guess into an executed check.

The fake app (tests/support/kit_fake_conftest.py) is a screen state-machine built here from
the CrawlResult, independently of the emitter: locators come from `selector_for` + the
emitter's own `by_value` (so model and kit agree on wire strings), while *which screen an
element is on* and *where a tap goes* come from the crawl structure — so a codegen bug that
asserts an element the flow never reached fails for real. Every screen registers the WHOLE
ranked chain the kit emits, primary and fallbacks alike, so a self-healing fallback that
binds to the wrong element is visible here rather than only on a real device.

Negative controls prove the harness has teeth: deliberately broken apps (navigation removed,
validation missing) must turn the kit red.
"""

import itertools
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from framework.codegen import get_emitter
from framework.codegen.emitters._python_common import by_value
from framework.crawler.app_crawler import CrawlElement, CrawlResult, CrawlScreen
from framework.crawler.locator_check import resolve
from framework.crawler.page_kit import build_framework_kit
from framework.crawler.to_codegen import _owned, build_test_model, selector_for, waypoints_to_steps

_CONFTEST = Path(__file__).parent.parent / "support" / "kit_fake_conftest.py"


class _AB:
    """AppiumBy wire strings — matches the fake conftest, so evaluating a `by_value`
    tuple literal yields the exact (by, value) the kit resolves to at runtime."""

    ID = "id"
    ACCESSIBILITY_ID = "accessibility id"
    XPATH = "xpath"
    CLASS_NAME = "class name"
    NAME = "name"
    ANDROID_UIAUTOMATOR = "-android uiautomator"
    IOS_PREDICATE = "-ios predicate string"
    IOS_CLASS_CHAIN = "-ios class chain"


@pytest.fixture(autouse=True)
def _heuristic_only(monkeypatch):
    monkeypatch.setenv("MOBISCOUT_ML_AUTOTRAIN", "0")
    monkeypatch.setenv("MOBISCOUT_ML_MODEL", "/nonexistent.pkl")


def _el(cls, text="", rid="", desc="", clk=True):
    return CrawlElement(
        resource_id=(f"com.x:id/{rid}" if rid else ""),
        text=text,
        content_desc=desc,
        class_name=cls,
        clickable=clk,
        bounds=(0, 0, 300, 60),
        package="com.x",
    )


def _runtime_locator(sel, platform):
    """The exact (by, value) the kit will call find_element with — read off the emitter's
    own `by_value` rendering and interpreted the way Python will at kit runtime."""
    rendered = by_value(sel, platform)  # e.g. '(AppiumBy.ID, "com.x:id/email")'
    by, value = eval(rendered, {"AppiumBy": _AB})  # noqa: S307 - our own rendered literal
    return by, value


def _chain(sel, platform):
    """Every (by, value) the emitted kit will try for this selector — primary first, then
    the self-healing fallbacks. Registering only the primary (as this harness once did)
    left every fallback tier unreachable at kit runtime, so a fallback that resolves the
    WRONG element — the next screen's identically-labelled button — passed CI unseen."""
    return [_runtime_locator(s, platform) for s in [sel, *sel.fallbacks]]


def _page_object_tiers(result: CrawlResult, package: str) -> list:
    """Every locator tier the page objects use. Some are no ``selector_for`` of any element — a
    title scoped to its toolbar, an identity pinned to its id and its text, a list's collection —
    so a screen shows them only where the crawler's own matcher finds them on it, as a device does."""
    from framework.codegen.framework_model import build_framework_model

    fm = build_framework_model(result, build_test_model(result, package), package)
    return [t for p in fm.pages for e in p.elements for t in [e.selector, *e.selector.fallbacks]]


def _fake_app(result: CrawlResult, package: str) -> dict:
    fps = list(result.screens)
    idx = {fp: i for i, fp in enumerate(fps)}
    page_tiers = _page_object_tiers(result, package)
    screens = []
    for fp in fps:
        screen = result.screens[fp]
        owned = _owned(screen, package)
        locs = []
        for e in owned:
            sel = selector_for(e, owned, screen.platform)
            if sel is not None:
                locs.extend([list(loc) for loc in _chain(sel, screen.platform)])
        locs.extend(
            list(_runtime_locator(t, screen.platform))
            for t in page_tiers
            if resolve(t, [*owned, *screen.hidden], screen.platform)
        )
        screens.append(locs)
    transitions = []
    for from_fp, element, to_fp in result.transitions:
        if from_fp not in idx or to_fp not in idx:
            continue
        owned = _owned(result.screens[from_fp], package)
        platform = result.screens[from_fp].platform
        sel = selector_for(element, owned, platform)
        if sel is None:
            continue
        # However the kit located the control, tapping it does the same thing — but a
        # locator taps the FIRST element it matches (UiSelector text, XPath, a shared id),
        # so a tier that lands on a sibling first (a keypad's shared `key` id hits "1")
        # does not carry this element's transition. Unchecked forms keep it, as before.
        for tier in [sel, *sel.fallbacks]:
            hits = resolve(tier, owned, platform)
            if hits and hits[0] != element:
                continue
            by, value = _runtime_locator(tier, platform)
            transitions.append([idx[from_fp], by, value, idx[to_fp]])
        # A page object's own locator taps it too, when the first element it finds is this one.
        for tier in page_tiers:
            hits = resolve(tier, owned, platform)
            if hits and hits[0] is element:
                by, value = _runtime_locator(tier, platform)
                transitions.append([idx[from_fp], by, value, idx[to_fp]])
    return {"start": 0, "screens": screens, "transitions": transitions}


def _shop() -> CrawlResult:
    login = CrawlScreen(
        "login",
        [
            _el("android.widget.TextView", "Welcome back", clk=False),
            _el("android.widget.EditText", rid="email", desc="Email"),
            _el("android.widget.EditText", rid="password", desc="Password"),
            _el("android.widget.Button", "Sign in", rid="signin"),
        ],
        platform="android",
    )
    home = CrawlScreen(
        "home",
        [
            _el("android.widget.TextView", "Catalog", clk=False),
            _el("android.widget.EditText", rid="search", desc="Search"),
            _el("android.widget.Button", "Product", rid="prod"),
        ],
        platform="android",
    )
    res = CrawlResult(screens={"login": login, "home": home})
    res.transitions = [("login", _el("android.widget.Button", "Sign in", rid="signin"), "home")]
    return res


def _emit_kit(result: CrawlResult, tmp: Path, fuzz: bool = False, waypoints=None, launch_args=None) -> Path:
    model = build_test_model(
        result, app_package="com.x", app_activity=".Main", fuzz=fuzz, waypoints=waypoints, launch_args=launch_args
    )
    kit = tmp / "kit"
    kit.mkdir()
    for name, content in get_emitter("python_pytest").emit(model).items():
        (kit / name).write_text(content, encoding="utf-8")
    shutil.copy(_CONFTEST, kit / "conftest.py")
    return kit


def _run_pytest(kit: Path, model: dict, verbose: bool = False) -> subprocess.CompletedProcess:
    model_file = kit / "_fake_app.json"
    model_file.write_text(json.dumps(model), encoding="utf-8")
    # Run the emitted kit in a CLEAN pytest environment: don't inherit the outer run's
    # PYTEST_ADDOPTS or pytest-cov subprocess vars (COV_CORE_*/COVERAGE_*).
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("PYTEST_", "COV_")) and k not in ("COVERAGE_FILE", "COVERAGE_PROCESS_START")
    }
    env["MOBISCOUT_FAKE_APP"] = str(model_file)
    env["MOBISCOUT_APPIUM_SERVER"] = "http://fake"
    return subprocess.run(
        # --basetemp under the kit keeps the child's temp isolated from the parent's, so a
        # cleaned parent tmp can't be referenced during the child's collection.
        [
            sys.executable,
            "-m",
            "pytest",
            str(kit),
            # -v names the tests that PASSED, which is what a "green on a broken app"
            # check needs — -q only names failures.
            "-v" if verbose else "-q",
            "-p",
            "no:cacheprovider",
            "--basetemp",
            str(kit / ".pytest_tmp"),
            # Pin the child's rootdir (and cwd) to the kit. Otherwise, on Windows CI where the
            # repo (D:) and the temp dir (C:) are on different drives, pytest falls back to the
            # cwd (the repo) as rootdir, so collection walks down from C:\ and lstat()s every
            # sibling in %TEMP% — and crashes when another xdist worker deletes its mkdtemp()
            # dir mid-walk ("ERROR collecting test session ... FileNotFoundError ...\Temp\tmpXXXX").
            "--rootdir",
            str(kit),
        ],
        cwd=kit,
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )


def test_emitted_kit_runs_green_against_fake_app(tmp_path):
    result = _shop()
    kit = _emit_kit(result, tmp_path)
    proc = _run_pytest(kit, _fake_app(result, "com.x"))
    assert proc.returncode == 0, f"kit did not pass:\n{proc.stdout}\n{proc.stderr}"
    assert "passed" in proc.stdout


def test_child_pytest_is_rooted_at_the_kit(tmp_path):
    # A child rooted anywhere above the kit walks (and on Windows lstat()s) shared temp dirs
    # during collection, racing other workers' tempdir cleanup — see _run_pytest.
    result = _shop()
    kit = _emit_kit(result, tmp_path)
    proc = _run_pytest(kit, _fake_app(result, "com.x"), verbose=True)
    assert proc.returncode == 0, f"kit did not pass:\n{proc.stdout}\n{proc.stderr}"
    assert f"rootdir: {kit}" in proc.stdout, proc.stdout


def _element_chain(result: CrawlResult, fingerprint: str, index: int):
    """The full locator chain the kit emits for one element of one screen."""
    screen = result.screens[fingerprint]
    owned = _owned(screen, "com.x")
    return _chain(selector_for(owned[index], owned, screen.platform), screen.platform)


def test_find_scrolls_to_reach_a_below_fold_element(tmp_path):
    # Move a start-screen element below the fold: present only after a scroll. The kit
    # must still pass, which it can only do if the generated _find scrolls on miss.
    result = _shop()
    kit = _emit_kit(result, tmp_path)
    model = _fake_app(result, "com.x")
    # Hide EVERY tier of one element's chain. Hiding only the primary would let _find
    # self-heal to a fallback and return without ever scrolling.
    hidden = set(_element_chain(result, "login", -1))  # the Sign-in button
    model["screens"][0] = [loc for loc in model["screens"][0] if tuple(loc) not in hidden]
    model.setdefault("reveals", []).extend([[0, by, value] for by, value in hidden])
    proc = _run_pytest(kit, model)
    assert proc.returncode == 0, f"_find did not scroll to the below-fold element:\n{proc.stdout}\n{proc.stderr}"


def test_find_self_heals_to_a_fallback_locator(tmp_path):
    # Remove the PRIMARY tier of one element, keeping its fallback: the kit must still
    # pass, and can only do so by walking the whole chain. This is what makes the
    # fallback tiers — and a fallback matching the wrong element — visible to CI.
    result = _shop()
    kit = _emit_kit(result, tmp_path)
    model = _fake_app(result, "com.x")
    chain = _element_chain(result, "login", 1)  # the email field: accessibility-id, then resource-id
    assert len(chain) > 1, "fixture must have a fallback tier to exercise"
    model["screens"][0] = [loc for loc in model["screens"][0] if tuple(loc) != chain[0]]
    proc = _run_pytest(kit, model)
    assert proc.returncode == 0, f"kit did not self-heal to the fallback:\n{proc.stdout}\n{proc.stderr}"


def test_fuzz_kit_runs_green_against_fake_app(tmp_path):
    # Opt-in fuzz tests (adversarial inputs → assert the form doesn't advance) must be
    # valid, runnable code that passes against an app whose form validation rejects them.
    result = _shop()
    kit = _emit_kit(result, tmp_path, fuzz=True)
    assert any("fuzz_" in p.name or "fuzz_" in p.read_text() for p in kit.glob("*.py"))
    proc = _run_pytest(kit, _fake_app(result, "com.x"))
    assert proc.returncode == 0, f"fuzz kit did not pass:\n{proc.stdout}\n{proc.stderr}"


def test_harness_has_teeth_broken_navigation_fails(tmp_path):
    # Drop the login->home transition: the journey tests can no longer reach the home
    # screen, so the emitted kit must FAIL. Proves the green above isn't vacuous.
    result = _shop()
    kit = _emit_kit(result, tmp_path)
    broken = _fake_app(result, "com.x")
    broken["transitions"] = []
    proc = _run_pytest(kit, broken)
    assert proc.returncode != 0, f"broken navigation should fail the kit but passed:\n{proc.stdout}"


def _wizard() -> CrawlResult:
    """A two-step wizard whose steps carry the same "Continue" label — the shape that lets
    a self-healing fallback bind to the NEXT screen's button. The phone field is one the
    fake app does not validate, so this app ACCEPTS "abc" and advances: an app with broken
    validation, on which the negative case must go red."""
    step1 = CrawlScreen(
        "step1",
        [
            _el("android.widget.TextView", "Your phone", clk=False),
            _el("android.widget.EditText", rid="phone", desc="Phone number"),
            _el("android.widget.Button", "Continue", rid="cont_phone"),
        ],
        platform="android",
    )
    step2 = CrawlScreen(
        "step2",
        [
            _el("android.widget.TextView", "Your name", clk=False),
            _el("android.widget.EditText", rid="fullname", desc="Full name"),
            _el("android.widget.Button", "Continue", rid="cont_name"),
        ],
        platform="android",
    )
    res = CrawlResult(screens={"step1": step1, "step2": step2})
    res.transitions = [("step1", _el("android.widget.Button", "Continue", rid="cont_phone"), "step2")]
    return res


def test_negative_case_fails_when_the_app_accepts_invalid_input(tmp_path):
    # The flagship false-green: "invalid input is rejected" used to be asserted on the
    # submit control *with its fallback chain*, so the next wizard step's identical
    # "Continue" satisfied it and the kit went green while the app had accepted "abc"
    # and navigated away.
    result = _wizard()
    kit = _emit_kit(result, tmp_path)
    proc = _run_pytest(kit, _fake_app(result, "com.x"))
    assert proc.returncode != 0, f"an app that accepts invalid input must fail the negative case:\n{proc.stdout}"
    assert "rejects_invalid_input" in proc.stdout, f"a different test failed, not the negative one:\n{proc.stdout}"


def _unlabelled_destination() -> CrawlResult:
    """A destination with nothing to locate but its position — the case in which the
    landmark used to fall back to `(//android.view.View[...])[1]`, which matches the
    SOURCE screen just as well."""
    login = CrawlScreen(
        "login",
        [
            _el("android.view.View"),
            _el("android.widget.TextView", "Welcome back", clk=False),
            _el("android.widget.Button", "Sign in", rid="signin"),
        ],
        platform="android",
    )
    home = CrawlScreen("home", [_el("android.view.View"), _el("android.view.View")], platform="android")
    res = CrawlResult(screens={"login": login, "home": home})
    res.transitions = [("login", _el("android.widget.Button", "Sign in", rid="signin"), "home")]
    return res


def test_no_navigation_test_rests_on_a_positional_locator(tmp_path):
    result = _unlabelled_destination()
    kit = _emit_kit(result, tmp_path)
    source = "\n".join(p.read_text(encoding="utf-8") for p in kit.glob("test_*.py"))
    assert "(//android.view.View" not in source, f"a positional locator is asserted on:\n{source}"
    # Executed: with navigation completely broken, no navigation test may report PASSED.
    broken = _fake_app(result, "com.x")
    broken["transitions"] = []
    proc = _run_pytest(kit, broken, verbose=True)
    assert not re.search(
        r"tapping_sign_in\S*\s+PASSED", proc.stdout
    ), f"a navigation test passed while navigation was broken:\n{proc.stdout}"


# --- the POM kit (--style pom): pages/ + conftest + tests that drive the page objects ---


def _emit_pom_kit(result: CrawlResult, tmp: Path, launch_args=None) -> Path:
    """The framework-structured kit, run device-free. Its own conftest carries the driver
    fixture the POM tests need, so the fake app is PREPENDED to it rather than replacing
    it — the generated `webdriver.Remote(...)` then runs against the fake."""
    model = build_test_model(result, app_package="com.x", app_activity=".Main", launch_args=launch_args)
    kit = tmp / "pom"
    for name, content in build_framework_kit(result, model, "com.x").items():
        path = kit / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    conftest = kit / "conftest.py"
    conftest.write_text(
        _CONFTEST.read_text(encoding="utf-8") + "\n\n" + conftest.read_text(encoding="utf-8"), encoding="utf-8"
    )
    return kit


def _shared_label() -> CrawlResult:
    """A header and the button under it both read "Sign in" — the accessor-name collision
    that used to delete the button from the page object, taking every step that targets
    it with it."""
    login = CrawlScreen(
        "login",
        [
            _el("android.widget.TextView", "Sign in", clk=False),
            _el("android.widget.EditText", rid="email", desc="Email address"),
            _el("android.widget.Button", "Sign in", rid="signin"),
        ],
        platform="android",
    )
    catalog = CrawlScreen(
        "catalog",
        [
            _el("android.widget.TextView", "Catalog", clk=False),
            _el("android.widget.Button", "Product", rid="prod"),
        ],
        platform="android",
    )
    res = CrawlResult(screens={"login": login, "catalog": catalog})
    res.transitions = [("login", _el("android.widget.Button", "Sign in", rid="signin"), "catalog")]
    return res


def _same_title() -> CrawlResult:
    """Two screens titled the same — their page classes are de-duplicated (AccountPage /
    Account2Page) and the navigation test has to drive the second one."""
    s1 = CrawlScreen(
        "s1",
        [
            _el("android.widget.TextView", "Account", clk=False),
            _el("android.widget.Button", "Open", rid="open"),
        ],
        platform="android",
    )
    s2 = CrawlScreen(
        "s2",
        [
            _el("android.widget.TextView", "Account", clk=False),
            _el("android.widget.Button", "Deposit", rid="dep"),
        ],
        platform="android",
    )
    res = CrawlResult(screens={"s1": s1, "s2": s2})
    res.transitions = [("s1", _el("android.widget.Button", "Open", rid="open"), "s2")]
    return res


def _shared_chrome() -> CrawlResult:
    """Both screens open with the same logo — a landmark taken in dump order is already on
    screen before the tap, so the navigation test passes without navigating."""
    home = CrawlScreen(
        "home",
        [
            _el("android.widget.ImageView", desc="Logo", clk=False),
            _el("android.widget.TextView", "Home", clk=False),
            _el("android.widget.Button", "Sign in", rid="signin"),
        ],
        platform="android",
    )
    catalog = CrawlScreen(
        "catalog",
        [
            _el("android.widget.ImageView", desc="Logo", clk=False),
            _el("android.widget.TextView", "Catalog", clk=False),
            _el("android.widget.Button", "Product", rid="prod"),
        ],
        platform="android",
    )
    res = CrawlResult(screens={"home": home, "catalog": catalog})
    res.transitions = [("home", _el("android.widget.Button", "Sign in", rid="signin"), "catalog")]
    return res


def _ios_login_catalog() -> CrawlResult:
    """The shared-chrome shape on iOS: XCUITest element types, accessibility identifiers in
    resource_id, no Android package — the iOS POM kit must drive it just as well."""

    def ios(cls, text="", ident="", clk=True):
        # XCUITest shows the visible text as the accessibility label (content-desc).
        return CrawlElement(
            resource_id=ident, text=text, content_desc=text, class_name=cls, clickable=clk, bounds=(0, 0, 300, 60)
        )

    home = CrawlScreen(
        "home",
        [
            ios("Image", ident="logo", clk=False),
            ios("StaticText", "Home", clk=False),
            ios("Button", "Sign in", "signin"),
        ],
        platform="ios",
    )
    catalog = CrawlScreen(
        "catalog",
        [
            ios("Image", ident="logo", clk=False),
            ios("StaticText", "Catalog", clk=False),
            ios("Button", "Product", "prod"),
        ],
        platform="ios",
    )
    res = CrawlResult(screens={"home": home, "catalog": catalog})
    res.transitions = [("home", ios("Button", "Sign in", "signin"), "catalog")]
    return res


def test_ios_pom_kit_runs_green_and_fails_when_the_tap_navigates_nowhere(tmp_path):
    # The same teeth on iOS: XCUITestOptions fixture, accessibility-id / label locators.
    result = _ios_login_catalog()
    kit = _emit_pom_kit(result, tmp_path)
    assert "XCUITestOptions" in (kit / "conftest.py").read_text(encoding="utf-8")
    healthy = _run_pytest(kit, _fake_app(result, ""))
    assert healthy.returncode == 0, f"iOS POM kit failed against a healthy app:\n{healthy.stdout}\n{healthy.stderr}"
    broken = _fake_app(result, "")
    broken["transitions"] = []
    proc = _run_pytest(kit, broken)
    assert proc.returncode != 0, f"broken navigation should fail the iOS POM kit but passed:\n{proc.stdout}"


def test_pom_kit_runs_green_when_two_elements_share_a_label(tmp_path):
    # The dropped button used to take the login->catalog tap with it, so the POM tests
    # asserted the catalog screen without ever navigating there — red on a working app.
    result = _shared_label()
    kit = _emit_pom_kit(result, tmp_path)
    proc = _run_pytest(kit, _fake_app(result, "com.x"))
    assert proc.returncode == 0, f"POM kit failed against a healthy app:\n{proc.stdout}\n{proc.stderr}"


def _pom_tests(kit: Path) -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in sorted((kit / "tests").glob("test_*.py")))


def test_pom_flow_tests_always_carry_an_assertion(tmp_path):
    # A case whose assertions were all dropped used to be emitted anyway: a test that
    # types a value, asserts nothing and passes unconditionally.
    result = _shared_label()
    kit = _emit_pom_kit(result, tmp_path)
    bodies = _pom_tests(kit).split("\ndef test_")[1:]
    assert bodies, "expected POM tests"
    for body in bodies:
        assert "assert " in body, f"POM test with no assertion:\ndef test_{body}"
        # ... and ends on one: an action after the last check is never verified.
        lines = itertools.takewhile(lambda line: not line or line[0].isspace(), body.splitlines()[1:])
        last = [line.strip() for line in lines if line.strip()][-1]
        assert last.startswith("assert "), f"POM test ends on an action:\ndef test_{body}"


def test_pom_navigation_drives_the_deduplicated_page_class(tmp_path):
    # Two screens titled "Account" -> AccountPage + Account2Page. Re-deriving the class
    # name from the title sent the test to AccountPage, which has no deposit() at all.
    result = _same_title()
    kit = _emit_pom_kit(result, tmp_path)
    page = (kit / "pages" / "account_page.py").read_text(encoding="utf-8")
    assert "return Account2Page(self.driver)" in page, f"the tap never returns the second page class:\n{page}"
    assert "account2_page.is_displayed()" in _pom_tests(kit), _pom_tests(kit)
    proc = _run_pytest(kit, _fake_app(result, "com.x"))
    assert proc.returncode == 0, f"POM kit failed against a healthy app:\n{proc.stdout}\n{proc.stderr}"


def test_pom_navigation_fails_when_the_tap_navigates_nowhere(tmp_path):
    # The landmark must be distinctive to the destination. With the logo (shared chrome)
    # as landmark, this kit passed with the transition removed entirely.
    result = _shared_chrome()
    kit = _emit_pom_kit(result, tmp_path)
    healthy = _run_pytest(kit, _fake_app(result, "com.x"))
    assert healthy.returncode == 0, f"POM kit failed against a healthy app:\n{healthy.stdout}\n{healthy.stderr}"
    broken = _fake_app(result, "com.x")
    broken["transitions"] = []
    proc = _run_pytest(kit, broken)
    assert proc.returncode != 0, f"broken navigation should fail the POM kit but passed:\n{proc.stdout}"
    # The failure is the destination screen's test proving arrival by its identity.
    assert "test_catalog.py" in proc.stdout and "catalog_page.is_displayed()" in proc.stdout, proc.stdout


def _wizard_shared_toolbar() -> CrawlResult:
    """The wizard again, but each step titles itself in a toolbar whose resource-id every
    step reuses — a title unique by LABEL that is located by an id the next step has too."""
    res = _wizard()
    for fp, title in (("step1", "Your phone"), ("step2", "Your name")):
        res.screens[fp].elements[0] = _el("android.widget.TextView", title, rid="toolbar_title", clk=False)
    return res


def test_pom_negative_case_fails_when_the_next_screen_shares_the_title_id(tmp_path):
    # The POM "still on the form" check proved the page by its identity — the unique
    # title, located by the shared toolbar id — so the next step satisfied it and the kit
    # went green on an app that accepted "abc" and moved on.
    result = _wizard_shared_toolbar()
    kit = _emit_pom_kit(result, tmp_path)
    proc = _run_pytest(kit, _fake_app(result, "com.x"), verbose=True)
    assert re.search(
        r"rejects_invalid_input\S*\s+FAILED", proc.stdout
    ), f"an app that accepts invalid input must fail the POM negative case:\n{proc.stdout}"


def _keypad() -> CrawlResult:
    """A passcode keypad whose keys all share one resource-id; only "5" unlocks. A tap by
    the bare shared id lands on the first key ("1") and goes nowhere."""
    keys = [_el("android.widget.Button", k, rid="key") for k in "1234567890"]
    for i, key in enumerate(keys):
        key.bounds = (i * 50, 100, i * 50 + 50, 150)
    passcode = CrawlScreen(
        "passcode", [_el("android.widget.TextView", "Enter passcode", clk=False), *keys], platform="android"
    )
    home = CrawlScreen(
        "home",
        [_el("android.widget.TextView", "Welcome", clk=False), _el("android.widget.Button", "Logout", rid="logout")],
        platform="android",
    )
    res = CrawlResult(screens={"passcode": passcode, "home": home})
    res.transitions = [("passcode", keys[4], "home")]
    return res


@pytest.mark.parametrize("style", ["flat", "pom"])
def test_kit_taps_the_right_key_of_a_shared_id_keypad(tmp_path, style):
    result = _keypad()
    kit = _emit_kit(result, tmp_path) if style == "flat" else _emit_pom_kit(result, tmp_path)
    proc = _run_pytest(kit, _fake_app(result, "com.x"), verbose=True)
    assert proc.returncode == 0, f"the kit did not tap key 5:\n{proc.stdout}\n{proc.stderr}"
    assert re.search(r"(welcome|home)\S*\s+PASSED", proc.stdout, re.I), proc.stdout


def test_pom_conftest_reads_the_appium_server_env_var():
    # Every other target honours MOBISCOUT_APPIUM_SERVER and the README written into the
    # same directory documents it; a hard-coded localhost cannot reach the remote hub or
    # cloud grid the crawl itself ran against.
    result = _shared_label()
    model = build_test_model(result, app_package="com.x", app_activity=".Main")
    conftest = build_framework_kit(result, model, "com.x")["conftest.py"]
    assert 'os.environ.get("MOBISCOUT_APPIUM_SERVER", "http://localhost:4723")' in conftest


# --- a non-pytest target: the same crawl must not pass in one target and fail in another ---


def _emit_bdd_kit(result: CrawlResult, tmp: Path, waypoints=None, launch_args=None) -> Path:
    """The python_pytest_bdd kit (feature file + step definitions). Its step module owns
    the driver fixture, so the fake app replaces the conftest outright."""
    model = build_test_model(
        result, app_package="com.x", app_activity=".Main", waypoints=waypoints, launch_args=launch_args
    )
    kit = tmp / "bdd"
    for name, content in get_emitter("python_pytest_bdd").emit(model).items():
        path = kit / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    shutil.copy(_CONFTEST, kit / "conftest.py")
    return kit


def test_bdd_kit_reaches_a_below_fold_element_like_the_pytest_kit(tmp_path):
    # One crawl, one app, two targets. The BDD find() used to give up where the
    # imperative one scrolled, so the same app was green as pytest and red as BDD.
    result = _shared_chrome()
    model = _fake_app(result, "com.x")
    hidden = set(_element_chain(result, "home", -1))  # the Sign-in button, below the fold
    model["screens"][0] = [loc for loc in model["screens"][0] if tuple(loc) not in hidden]
    model.setdefault("reveals", []).extend([[0, by, value] for by, value in hidden])

    flat = _run_pytest(_emit_kit(result, tmp_path), model)
    assert flat.returncode == 0, f"flat kit did not pass:\n{flat.stdout}\n{flat.stderr}"
    bdd = _run_pytest(_emit_bdd_kit(result, tmp_path), model)
    assert bdd.returncode == 0, f"BDD kit did not scroll to the below-fold element:\n{bdd.stdout}\n{bdd.stderr}"


# The sign-in the crawl passed. The kit's tests name the variables; the values go to its .env only.
_LOGIN = [{"action": "fill", "data": {"fields": {"user": "crawl-user", "password": "crawl-pass"}, "submit": "Sign in"}}]
_LOGIN_VARS = ["MOBISCOUT_LOGIN_USER", "MOBISCOUT_LOGIN_PASSWORD"]


# ...and an authenticator gate after it, passed with codes computed from this secret.
_OTP = {"action": "totp", "data": {"secret": "CRAWLSECRETCRAWL", "submit": "Verify"}}


def _gated_shop(waypoints=_LOGIN):
    """The shop with its home screen behind the sign-in, and a fake app whose sign-in form
    the generated auth steps can fill: their locators on the login screen, and its submit
    opening home (only when the password typed is plausible, see the fake's _valid_input).
    With a one-time-code gate in ``waypoints``, the submit opens a code screen first, whose
    own submit opens home (only on a 6-digit code)."""
    result = _shop()
    result.gated = {"home"}
    model = _fake_app(result, "com.x")
    otp = any(wp["action"] == "totp" for wp in waypoints)
    if otp:
        model["screens"].append([])  # the code screen, between the sign-in and home
    screen = 0
    for step in waypoints_to_steps(waypoints, "android"):
        loc = _runtime_locator(step.selector, "android")
        if step.env or screen:
            model["screens"][screen].append(list(loc))  # (the code screen's submit is its own)
        if not step.env:
            nxt = len(model["screens"]) - 1 if otp and screen == 0 else 1
            model["transitions"].append([screen, *loc, nxt])
            screen = nxt
    return result, model


def _write_env(root: Path, names, waypoints) -> Path:
    """The kit's .env as the pipeline writes it, at ``root`` — the kit root, one folder above
    the tests (as a target folder sits under it)."""
    from framework.crawler.credentials import kit_env

    env = root / ".env"
    env.write_text(kit_env(names, waypoints), encoding="utf-8", newline="\n")
    return env


@pytest.mark.parametrize("kind", ["pytest", "bdd"])
def test_a_gated_kit_signs_in_from_its_env_file_or_the_environment(tmp_path, monkeypatch, kind):
    if kind == "bdd":
        pytest.importorskip("pytest_bdd")
    result, model = _gated_shop()
    emit = _emit_bdd_kit if kind == "bdd" else _emit_kit
    kit = emit(result, tmp_path, waypoints=_LOGIN)
    source = "\n".join(p.read_text(encoding="utf-8") for p in kit.rglob("*") if p.suffix in (".py", ".feature"))
    assert "MOBISCOUT_LOGIN_PASSWORD" in source and "crawl-user" not in source and "crawl-pass" not in source
    env = _write_env(tmp_path, _LOGIN_VARS, _LOGIN)
    for name in _LOGIN_VARS:
        monkeypatch.delenv(name, raising=False)

    # Nothing set in the environment: the kit signs in with the crawl's values, from its .env.
    proc = _run_pytest(kit, model, verbose=True)
    assert proc.returncode == 0, f"the signed-in kit failed on a healthy app:\n{proc.stdout}\n{proc.stderr}"
    # The behind-the-sign-in test is the one that types the credentials.
    assert re.search(r"catalog_screen_shows_\S* PASSED", proc.stdout), proc.stdout

    # A variable set in the environment wins over .env: the fake rejects a too-short password.
    monkeypatch.setenv("MOBISCOUT_LOGIN_PASSWORD", "abc")
    assert _run_pytest(kit, model).returncode != 0

    # ...and the environment alone is enough.
    env.unlink()
    monkeypatch.setenv("MOBISCOUT_LOGIN_USER", "qa-user")
    monkeypatch.setenv("MOBISCOUT_LOGIN_PASSWORD", "long-enough")
    assert _run_pytest(kit, model).returncode == 0

    # In neither: the test that signs in fails and names the variable and .env — no silent pass.
    monkeypatch.delenv("MOBISCOUT_LOGIN_PASSWORD")
    proc = _run_pytest(kit, model)
    assert proc.returncode != 0
    assert "Set MOBISCOUT_LOGIN_PASSWORD in the kit's .env file or in the environment" in proc.stdout, proc.stdout


def test_a_kit_whose_user_and_password_are_the_same_signs_in_from_its_env_file(tmp_path, monkeypatch):
    # A test account like demo/demo: the .env holds both variables, not just the last one with
    # that value, so the kit still runs with nothing set in the environment.
    same = [
        {"action": "fill", "data": {"fields": {"user": "same-value", "password": "same-value"}, "submit": "Sign in"}}
    ]
    result, model = _gated_shop(same)
    kit = _emit_kit(result, tmp_path, waypoints=same)
    _write_env(tmp_path, _LOGIN_VARS, same)
    for name in _LOGIN_VARS:
        monkeypatch.delenv(name, raising=False)

    proc = _run_pytest(kit, model, verbose=True)
    assert proc.returncode == 0, f"the kit did not sign in from its .env:\n{proc.stdout}\n{proc.stderr}"
    assert re.search(r"catalog_screen_shows_\S* PASSED", proc.stdout), proc.stdout


@pytest.mark.parametrize("kind", ["pytest", "bdd"])
def test_a_kit_behind_a_one_time_code_computes_it_from_the_secret(tmp_path, monkeypatch, kind):
    # The crawl passed an authenticator gate: the kit names the secret's variable and computes
    # the current code from it when it runs — it does not stop at the code screen.
    if kind == "bdd":
        pytest.importorskip("pytest_bdd")
    waypoints = [*_LOGIN, _OTP]
    result, model = _gated_shop(waypoints)
    emit = _emit_bdd_kit if kind == "bdd" else _emit_kit
    kit = emit(result, tmp_path, waypoints=waypoints)
    source = "\n".join(p.read_text(encoding="utf-8") for p in kit.rglob("*") if p.suffix in (".py", ".feature"))
    assert "MOBISCOUT_OTP_SECRET" in source and "CRAWLSECRET" not in source
    env = _write_env(tmp_path, [*_LOGIN_VARS, "MOBISCOUT_OTP_SECRET"], waypoints)
    for name in [*_LOGIN_VARS, "MOBISCOUT_OTP_SECRET"]:
        monkeypatch.delenv(name, raising=False)

    proc = _run_pytest(kit, model, verbose=True)
    assert proc.returncode == 0, f"the kit did not pass the code screen:\n{proc.stdout}\n{proc.stderr}"
    assert re.search(r"catalog_screen_shows_\S* PASSED", proc.stdout), proc.stdout

    # In neither the environment nor .env: the test fails at the code screen and names the variable.
    env.write_text(env.read_text(encoding="utf-8").replace("MOBISCOUT_OTP_SECRET=", "# "), encoding="utf-8")
    proc = _run_pytest(kit, model)
    assert proc.returncode != 0
    assert "Set MOBISCOUT_OTP_SECRET in the kit's .env file or in the environment" in proc.stdout, proc.stdout


def test_flat_bdd_kit_runs_its_empty_input_scenario(tmp_path):
    # The flat kit's "I enter" step needed a character between the quotes, so the empty-fields
    # row (`I enter "" into "Email"`) had no step definition: red on a healthy app.
    pytest.importorskip("pytest_bdd")
    result = _shop()
    proc = _run_pytest(_emit_bdd_kit(result, tmp_path), _fake_app(result, "com.x"), verbose=True)
    assert proc.returncode == 0, f"flat BDD kit failed on a healthy app:\n{proc.stdout}\n{proc.stderr}"
    assert re.search(r"empty_fields_is_rejected\S* PASSED", proc.stdout), proc.stdout


def _emit_python_bdd_kit(result: CrawlResult, tmp: Path, flavour: str, launch_args=None) -> Path:
    """A Page-Object BDD suite (pytest-bdd or Behave), run device-free: the fake app is
    prepended to the pytest-bdd conftest, and installed in-process ahead of Behave."""
    from framework.codegen.framework_bdd_python import render_behave, render_pytest_bdd
    from framework.codegen.framework_model import build_framework_model

    ios = next(iter(result.screens.values())).platform == "ios"
    package = "" if ios else "com.x"
    model = build_test_model(
        result, app_package="com.x", app_activity=None if ios else ".Main", launch_args=launch_args
    )
    render = render_behave if flavour == "behave" else render_pytest_bdd
    kit = tmp / flavour
    for name, content in render(build_framework_model(result, model, package or "com.x")).items():
        path = kit / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    if flavour == "pytest_bdd":
        conftest = kit / "conftest.py"
        conftest.write_text(
            _CONFTEST.read_text(encoding="utf-8") + "\n\n" + conftest.read_text(encoding="utf-8"), encoding="utf-8"
        )
    return kit


def _run_behave(kit: Path, model: dict) -> subprocess.CompletedProcess:
    """Run Behave on ``kit`` with the fake app installed in the same interpreter first."""
    model_file = kit / "_fake_app.json"
    model_file.write_text(json.dumps(model), encoding="utf-8")
    env = {**os.environ, "MOBISCOUT_FAKE_APP": str(model_file), "MOBISCOUT_APPIUM_SERVER": "http://fake"}
    launcher = (
        "import sys\n"
        f"exec(compile(open({str(_CONFTEST)!r}, encoding='utf-8').read(), 'fake_app', 'exec'))\n"
        "from behave.__main__ import main\n"
        "sys.exit(main(['--no-capture', '--format', 'plain']))\n"
    )
    return subprocess.run(
        [sys.executable, "-c", launcher], cwd=kit, capture_output=True, text=True, env=env, timeout=120
    )


def _run_python_bdd(kit: Path, model: dict, flavour: str) -> subprocess.CompletedProcess:
    return _run_behave(kit, model) if flavour == "behave" else _run_pytest(kit, model, verbose=True)


@pytest.mark.parametrize("flavour", ["pytest_bdd", "behave"])
@pytest.mark.parametrize("platform", ["android", "ios"])
def test_python_bdd_kit_runs_green_and_fails_when_the_tap_navigates_nowhere(tmp_path, flavour, platform):
    pytest.importorskip("behave" if flavour == "behave" else "pytest_bdd")
    result = _ios_login_catalog() if platform == "ios" else _shared_chrome()
    package = "" if platform == "ios" else "com.x"
    kit = _emit_python_bdd_kit(result, tmp_path, flavour)
    healthy = _run_python_bdd(kit, _fake_app(result, package), flavour)
    assert healthy.returncode == 0, f"{flavour} kit failed against a healthy app:\n{healthy.stdout}\n{healthy.stderr}"
    broken = _fake_app(result, package)
    broken["transitions"] = []
    proc = _run_python_bdd(kit, broken, flavour)
    assert proc.returncode != 0, f"broken navigation should fail the {flavour} kit but passed:\n{proc.stdout}"
    assert "Catalog" in proc.stdout, f"the failure should be arriving on the Catalog screen:\n{proc.stdout}"


@pytest.mark.parametrize("flavour", ["pytest_bdd", "behave"])
def test_python_bdd_negative_scenario_fails_when_the_app_accepts_invalid_input(tmp_path, flavour):
    pytest.importorskip("behave" if flavour == "behave" else "pytest_bdd")
    result = _wizard()
    kit = _emit_python_bdd_kit(result, tmp_path, flavour)
    proc = _run_python_bdd(kit, _fake_app(result, "com.x"), flavour)
    assert proc.returncode != 0, f"an app that accepts invalid input must fail the negative scenario:\n{proc.stdout}"
    out = proc.stdout
    # Every Examples row — the empty one too — must fail AT the "still on the form" check. A
    # row whose value no step definition captures also fails (and its title says "rejected"),
    # but for the wrong reason: its steps never ran.
    at_check = (
        out.count("Then I am still on the Your phone screen ... failed")
        if flavour == "behave"
        else out.count('@then("I am still on the Your phone screen")')
    )
    assert at_check == 2, f"a negative row did not reach its check:\n{out}"
    assert "undefined" not in out and "StepDefinitionNotFound" not in out, out


def test_back_navigation_test_runs_green_and_fails_when_back_goes_nowhere(tmp_path):
    # Only pairs the crawl OBSERVED returning become tests; this one pins home <- catalog.
    result = _shared_chrome()
    result.back_returns = [("catalog", "home")]
    kit = _emit_pom_kit(result, tmp_path)
    tests = _pom_tests(kit)
    assert "go_back()" in tests, tests
    healthy = _run_pytest(kit, _fake_app(result, "com.x"), verbose=True)
    assert healthy.returncode == 0, f"back test failed on a healthy app:\n{healthy.stdout}\n{healthy.stderr}"
    assert "back_from_catalog_returns_to_home PASSED" in healthy.stdout, healthy.stdout
    broken = _fake_app(result, "com.x")
    broken["back_works"] = False
    proc = _run_pytest(kit, broken, verbose=True)
    assert "back_from_catalog_returns_to_home FAILED" in proc.stdout, proc.stdout


@pytest.mark.parametrize("flavour", ["pytest", "pytest_bdd", "behave"])
def test_a_dead_session_costs_one_test_not_the_rest_of_the_run(tmp_path, flavour):
    # Tapping Sign in kills the SESSION (an Appium/driver crash). The tests that tap it fail;
    # every later test must get a new session and pass, not fail on the dead one.
    if flavour != "pytest":
        pytest.importorskip("behave" if flavour == "behave" else "pytest_bdd")
    result = _shared_chrome()
    kit = _emit_pom_kit(result, tmp_path) if flavour == "pytest" else _emit_python_bdd_kit(result, tmp_path, flavour)
    app = _fake_app(result, "com.x")
    app["session_killers"] = [[0, by, value] for by, value in _element_chain(result, "home", -1)]
    proc = _run_pytest(kit, app, verbose=True) if flavour == "pytest" else _run_python_bdd(kit, app, flavour)
    out = proc.stdout
    assert proc.returncode != 0, out  # the tests that crash the session do fail
    if flavour == "behave":
        assert re.search(r"[1-9]\d* scenarios? passed", out), f"nothing survived the dead session:\n{out}"
    else:
        passed = [ln for ln in out.splitlines() if " PASSED" in ln]
        assert any("home" in ln for ln in passed), f"the Home tests after the crash must pass:\n{out}"


def test_without_the_health_check_the_dead_session_would_fail_everything_after_it(tmp_path):
    # The negative control for the test above: switch the check off and the Home tests,
    # which never touch Sign in, fail on the dead session too — so it is the check that
    # saves them, not test order.
    result = _shared_chrome()
    kit = _emit_pom_kit(result, tmp_path)
    conftest = kit / "conftest.py"
    source = conftest.read_text(encoding="utf-8")
    assert "if self._driver is not None and not self._alive():" in source
    conftest.write_text(source.replace("and not self._alive():", "and False:"), encoding="utf-8")
    app = _fake_app(result, "com.x")
    app["session_killers"] = [[0, by, value] for by, value in _element_chain(result, "home", -1)]
    out = _run_pytest(kit, app, verbose=True).stdout
    assert not any("home" in ln and " PASSED" in ln for ln in out.splitlines()), out


def _re_rendering(app: dict) -> dict:
    """The app with every element re-rendering under the kit: the first action on each in a
    session — a visibility check, a tap, a read, typing — finds the reference expired."""
    app["stale_once"] = sorted({tuple(loc) for screen in app["screens"] for loc in screen})
    return app


# Every Python kit the product ships: the POM suites (pytest, pytest-bdd, behave share one
# BasePage) and the flat --style flat ones (python_pytest, python_pytest_bdd).
_PY_KITS = ["pom", "pom_pytest_bdd", "pom_behave", "flat", "flat_bdd"]


def _emit_python_kit(result: CrawlResult, tmp: Path, kit: str, launch_args=None) -> Path:
    """Emit Python kit ``kit`` (one of ``_PY_KITS``) for ``result``; returns its folder."""
    if kit in ("pom_pytest_bdd", "pom_behave"):
        flavour = kit[len("pom_") :]
        pytest.importorskip("behave" if flavour == "behave" else "pytest_bdd")
        return _emit_python_bdd_kit(result, tmp, flavour, launch_args=launch_args)
    if kit == "flat_bdd":
        pytest.importorskip("pytest_bdd")
    return {"pom": _emit_pom_kit, "flat": _emit_kit, "flat_bdd": _emit_bdd_kit}[kit](
        result, tmp, launch_args=launch_args
    )


def _run_emitted_python_kit(path: Path, kit: str, app: dict) -> subprocess.CompletedProcess:
    """Run the emitted Python kit ``kit`` at ``path`` against ``app``."""
    if kit in ("pom_pytest_bdd", "pom_behave"):
        return _run_python_bdd(path, app, kit[len("pom_") :])
    return _run_pytest(path, app, verbose=True)


def _run_python_kit(result: CrawlResult, tmp: Path, kit: str, app: dict):
    """Emit ``kit`` for ``result`` and run it against ``app``; returns the completed process
    and what the fake made go stale during the run (kit_fake_conftest ``stale_once``)."""
    path = _emit_python_kit(result, tmp, kit)
    proc = _run_emitted_python_kit(path, kit, app)
    log = path / "_fake_app.json.stale.log"
    return proc, log.read_text(encoding="utf-8") if log.exists() else ""


@pytest.mark.parametrize("kit", _PY_KITS)
def test_kit_survives_a_screen_that_re_renders_under_it(tmp_path, kit):
    # Live on an iOS simulator: a tap re-rendered the screen, so has_x() found the element
    # and then is_displayed() hit "stale element reference" — red on an element in plain
    # view. The kit must find it afresh and retry, not fail.
    result = _shared_chrome()
    proc, fired = _run_python_kit(result, tmp_path, kit, _re_rendering(_fake_app(result, "com.x")))
    assert proc.returncode == 0, f"{kit} kit failed on a re-rendering app:\n{proc.stdout}\n{proc.stderr}"
    assert fired, "nothing went stale: the test proves nothing"


@pytest.mark.parametrize("kit", _PY_KITS)
@pytest.mark.parametrize("action", ["click", "send_keys"])
def test_a_stale_tap_or_type_is_retried_on_its_own(tmp_path, kit, action):
    # Only the tap (or only the typing) meets the stale reference — a visibility check that
    # runs first cannot use the stale error up and hide a tap/type that does not retry.
    result = _shared_chrome() if action == "click" else _shop()
    screen, target = ("home", "signin") if action == "click" else ("login", "email")
    owned = _owned(result.screens[screen], "com.x")
    index = next(i for i, e in enumerate(owned) if e.resource_id.endswith(f"/{target}"))
    app = _fake_app(result, "com.x")
    app["stale_once"] = [[by, value, action] for by, value in _element_chain(result, screen, index)]
    proc, fired = _run_python_kit(result, tmp_path, kit, app)
    assert fired.startswith(action), f"the {action} never met the stale reference: {fired!r}\n{proc.stdout}"
    assert proc.returncode == 0, f"{kit} kit failed on a stale {action}:\n{proc.stdout}\n{proc.stderr}"


@pytest.mark.parametrize("kit", _PY_KITS)
def test_a_stale_element_reached_by_scrolling_is_still_retried(tmp_path, kit):
    # Finding a below-the-fold element takes the whole wait before the scroll that reveals
    # it — and recycled list cells are just the ones still re-rendering. A retry window that
    # opened before the find was already shut by the time the element went stale.
    result = _shared_chrome()
    app = _fake_app(result, "com.x")
    hidden = set(_element_chain(result, "home", -1))  # the Sign-in button, below the fold
    app["screens"][0] = [loc for loc in app["screens"][0] if tuple(loc) not in hidden]
    app["reveals"] = [[0, by, value] for by, value in hidden]
    app["stale_once"] = [[by, value] for by, value in hidden]
    proc, fired = _run_python_kit(result, tmp_path, kit, app)
    assert proc.returncode == 0, f"{kit} kit failed on a stale below-fold element:\n{proc.stdout}\n{proc.stderr}"
    assert fired, "nothing went stale: the test proves nothing"


# --- launch arguments: the session AND every relaunch carry them (live gates 2026-12-20) ---
#
# ChaosBank starts past its sign-in only with the launch arguments the crawl used. The C# kit
# relaunched each test with a plain ActivateApp, which drops them, and failed 20/20 on the
# sign-in gate; the Android kits never passed them at all. The fake app below opens on an empty
# gate unless it gets them — when the session opens and on every relaunch.

# The crawl's launch arguments and how each Appium driver takes them, written out from the driver
# docs (XCUITest: `appium:processArguments`, `mobile: launchApp` arguments; UiAutomator2:
# `appium:optionalIntentArguments`, `mobile: startActivity` extras as [type, key, value]) — not
# derived with the emitter's own helper.
LAUNCH_ARGS = {"android": ["--es", "START_UNLOCKED", "true", "--ez", "DEMO", "true"], "ios": ["-StartUnlocked", "YES"]}
LAUNCH = {
    "android": {
        "caps": {"appium:optionalIntentArguments": "--es START_UNLOCKED true --ez DEMO true"},
        "script": "mobile: startActivity",
        "params": {"extras": [["s", "START_UNLOCKED", "true"], ["z", "DEMO", "true"]]},
    },
    "ios": {
        "caps": {"appium:processArguments": {"args": ["-StartUnlocked", "YES"]}},
        "script": "mobile: launchApp",
        "params": {"arguments": ["-StartUnlocked", "YES"]},
    },
}


def needs_launch_args(app: dict, platform: str, launch=None) -> dict:
    """``app`` (a fake-app model) as an app that opens on an empty gate unless it is started
    with ``launch`` (by default the crawl's launch arguments, as ``platform``'s driver takes them)."""
    app["screens"].append([])
    app["gate"] = len(app["screens"]) - 1
    app["launch"] = launch or LAUNCH[platform]
    return app


def other_launch_args(platform: str) -> dict:
    """What an app that needs DIFFERENT launch arguments expects — the negative control."""
    other = json.loads(json.dumps(LAUNCH[platform]))
    for values in (other["caps"], other["params"]):
        for key in values:
            values[key] = json.loads(json.dumps(values[key]).replace("true", "false").replace("YES", "NO"))
    return other


def launches(log: Path) -> list:
    """The relaunches the fake app logged: [{"how", "ok"}, ...]."""
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


@pytest.mark.parametrize("platform", ["android", "ios"])
@pytest.mark.parametrize("kit", _PY_KITS)
def test_the_session_and_every_relaunch_carry_the_crawls_launch_args(tmp_path, monkeypatch, kit, platform):
    result = _ios_login_catalog() if platform == "ios" else _shared_chrome()
    package = "" if platform == "ios" else "com.x"
    path = _emit_python_kit(result, tmp_path, kit, launch_args=LAUNCH_ARGS[platform])
    caps_file = tmp_path / "caps.jsonl"
    monkeypatch.setenv("MOBISCOUT_FAKE_CAPS", str(caps_file))

    proc = _run_emitted_python_kit(path, kit, needs_launch_args(_fake_app(result, package), platform))
    assert proc.returncode == 0, f"{kit} on {platform} opened on the gate:\n{proc.stdout}\n{proc.stderr}"
    sessions = [json.loads(line) for line in caps_file.read_text(encoding="utf-8").splitlines()]
    ((cap, value),) = LAUNCH[platform]["caps"].items()
    assert sessions and all(
        {k.replace("appium:", "", 1): v for k, v in s.items()}.get(cap.replace("appium:", "", 1)) == value
        for s in sessions
    ), sessions
    relaunched = launches(path / "_fake_app.json.launch.log")
    assert all(r["ok"] for r in relaunched), relaunched
    if kit != "flat_bdd":  # the flat BDD kit opens a new session per scenario instead of relaunching
        assert relaunched, "the kit never relaunched the app: the test proves nothing"

    # The teeth: an app that needs other launch arguments keeps the same kit on its gate.
    (path / "_fake_app.json.launch.log").unlink(missing_ok=True)
    other = needs_launch_args(_fake_app(result, package), platform, other_launch_args(platform))
    proc = _run_emitted_python_kit(path, kit, other)
    assert proc.returncode != 0, f"{kit} on {platform} passed on an app it never got past the gate of:\n{proc.stdout}"


def test_a_relaunch_without_the_launch_args_lands_on_the_gate(tmp_path):
    # The regression itself: the kit as it was (each test restarted with a plain activate_app)
    # is red on the same app the kit above is green on.
    result = _shared_chrome()
    path = _emit_pom_kit(result, tmp_path, launch_args=LAUNCH_ARGS["android"])
    conftest = path / "conftest.py"
    source = conftest.read_text(encoding="utf-8")
    assert "        _launch(driver)\n" in source
    conftest.write_text(source.replace("        _launch(driver)\n", "        driver.activate_app(APP)\n"), "utf-8")
    proc = _run_pytest(path, needs_launch_args(_fake_app(result, "com.x"), "android"), verbose=True)
    assert proc.returncode != 0, proc.stdout
    assert {"how": "activateApp", "ok": False} in launches(path / "_fake_app.json.launch.log")
