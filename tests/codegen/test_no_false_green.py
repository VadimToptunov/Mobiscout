"""No generated test passes on the wrong screen (KQ-7a).

The ChaosBank Android kit proved "EUR opens Transactions" by ``nav.back`` — a Back control
every pushed screen has — so the test stayed green when EUR opened Notifications. Other tests
checked ``android:id/content``, the build badge, or Home's header still in the tree beneath a
pushed screen, and some ended on an action nothing checked. These tests pin the rules on a
ChaosBank-shaped crawl, in the model every target renders from, in the text of every target,
and by running the kit against a fake app whose EUR tap opens the wrong screen.
"""

import re

import pytest

from framework.codegen.framework_model import build_framework_model
from framework.codegen.ir import ActionType
from framework.codegen.targets import available_targets
from framework.crawler.app_crawler import CrawlElement, CrawlResult, CrawlScreen
from framework.crawler.models import Transition
from framework.crawler.page_kit import target_files
from framework.crawler.to_codegen import build_test_model
from tests.codegen.test_kit_execution import _emit_kit, _emit_pom_kit, _fake_app, _run_pytest

APP = "com.x"
# What every screen of the crawl shows: none of it may carry a check.
_CHROME_IDS = ("android:id/content", "nav.back", "build.badge")
_ACTIONS = {"tap", "enter", "back"}


@pytest.fixture(autouse=True)
def _heuristic_only(monkeypatch):
    monkeypatch.setenv("MOBISCOUT_ML_AUTOTRAIN", "0")
    monkeypatch.setenv("MOBISCOUT_ML_MODEL", "/nonexistent.pkl")


def _el(rid="", text="", clk=False, bounds=(40, 300, 1040, 400), cls="android.view.View"):
    return CrawlElement(
        resource_id=rid, text=text, content_desc="", class_name=cls, clickable=clk, bounds=bounds, package=APP
    )


def _home_beneath():
    """Home's root as it stays in the tree under a screen pushed over it (Compose)."""
    return [
        _el("android:id/content", bounds=(0, 0, 1080, 2400), cls="android.widget.FrameLayout"),
        _el("home.root", bounds=(0, 0, 1080, 2200), cls="android.widget.ScrollView"),
    ]


def _eur():
    return _el("home.currencySegment.EUR", "EUR", clk=True, bounds=(40, 400, 300, 500))


def _bell():
    return _el("home.notificationsBell", clk=True, bounds=(900, 200, 1000, 300))


def _chaosbank(badge_loop: bool = True) -> CrawlResult:
    """Home -> EUR -> Transactions, Home -> bell -> Notifications; both pushed screens keep Home
    beneath them and carry the same Back control, and the build badge is on Home. With
    ``badge_loop``, the crawl also tapped the badge on Transactions and stayed there."""
    home = CrawlScreen(
        "home",
        [
            *_home_beneath(),
            _el(text="Home", bounds=(40, 100, 400, 160), cls="android.widget.TextView"),
            _el("build.badge", "sandbox · 1.0 · clean", clk=True, bounds=(700, 100, 1040, 160)),
            _bell(),
            _eur(),
        ],
    )
    transactions = CrawlScreen(
        "transactions",
        [
            *_home_beneath(),
            _el("nav.back", clk=True, bounds=(0, 80, 120, 180)),
            _el("transactions.root", bounds=(0, 0, 1080, 2400), cls="android.widget.ScrollView"),
            _el(text="Transactions", bounds=(140, 100, 600, 160), cls="android.widget.TextView"),
            _el("transactions.searchField", bounds=(40, 300, 1040, 400), cls="android.widget.EditText"),
        ],
    )
    notifications = CrawlScreen(
        "notifications",
        [
            *_home_beneath(),
            _el("nav.back", clk=True, bounds=(0, 80, 120, 180)),
            _el("notifications.root", bounds=(0, 0, 1080, 2400), cls="android.widget.ScrollView"),
            _el(text="Notifications", bounds=(140, 100, 600, 160), cls="android.widget.TextView"),
            _el("notifications.row.n1", "Transfer received", clk=True, bounds=(40, 300, 1040, 400)),
        ],
    )
    result = CrawlResult(screens={"home": home, "transactions": transactions, "notifications": notifications})
    result.transitions = [Transition("home", _eur(), "transactions"), Transition("home", _bell(), "notifications")]
    if badge_loop:
        badge = _el("build.badge", "sandbox · 1.0 · clean", True, (700, 100, 1040, 160))
        result.transitions.append(Transition("transactions", badge, "transactions"))
    return result


def _models():
    result = _chaosbank()
    model = build_test_model(result, APP, app_activity=".Main")
    return result, model, build_framework_model(result, model, APP)


def test_no_check_rests_on_what_every_screen_shows():
    _, model, fm = _models()
    for case in model.cases:
        for step in case.steps:
            if step.action is ActionType.ASSERT and step.selector is not None:
                values = {s.value for s in [step.selector, *step.selector.fallbacks]}
                assert not values & set(_CHROME_IDS), (case.name, values)
                assert not any("sandbox" in v for v in values), (case.name, values)
    for sc in fm.scenarios:
        for c in sc.calls:
            if c.op not in _ACTIONS and c.element is not None:
                assert fm.page(c.page).element(c.element).assertable, (sc.name, c)


def test_no_test_ends_on_an_action():
    _, model, fm = _models()
    for case in model.cases:
        steps = [s for s in case.steps if s.action is not ActionType.SWITCH_CONTEXT]
        assert steps[-1].action is ActionType.ASSERT, (case.name, steps[-1])
    for sc in fm.scenarios:
        assert sc.calls[-1].op not in _ACTIONS, (sc.name, sc.calls)


def test_every_page_a_test_moves_to_is_proven_by_its_identity_first():
    _, _, fm = _models()
    assert fm.scenarios
    for sc in fm.scenarios:
        proven = fm.pages[0].name
        for c in sc.calls:
            if c.op == "back":
                proven = None
            elif c.op == "tap":
                dst = fm.page(c.page).element(c.element).navigates_to
                proven = None if dst not in (None, c.page) else proven
            elif c.op == "is_displayed":
                proven = c.page
            elif c.op in ("has", "text_is", "is_enabled"):
                assert c.page == proven, f"{sc.name}: {c} checked before {c.page} was proven: {sc.calls}"


def test_a_journey_skips_a_tap_that_stays_on_its_screen():
    _, model, _ = _models()
    badge = [
        c.name for c in model.cases for s in c.steps if s.selector is not None and "build.badge" in s.selector.value
    ]
    assert badge == [], badge


def _test_files(files: dict) -> str:
    """Everything a target emits but its page objects (which locate chrome to tap it)."""
    return "\n".join(text for path, text in files.items() if "page" not in path.lower())


@pytest.mark.parametrize("target", sorted(t.id for t in available_targets()))
@pytest.mark.parametrize("pom", [True, False])
def test_no_target_checks_what_every_screen_shows(target, pom):
    result, model, _ = _models()
    files, _ = target_files(target, result, model, APP, pom)
    text = _test_files(files)
    for chrome in _CHROME_IDS:
        assert chrome not in text, f"{target}: {chrome}"
    squashed = re.sub(r"[^a-z0-9]", "", text.lower())
    for chrome in ("navback", "sandbox10clean", "buildbadge"):
        assert chrome not in squashed, f"{target}: {chrome}"


def _wrong_destination(app: dict, result: CrawlResult) -> dict:
    """The fake app with EUR opening Notifications instead of Transactions."""
    fps = list(result.screens)
    broken = {**app, "transitions": [list(t) for t in app["transitions"]]}
    for t in broken["transitions"]:
        if "EUR" in t[2] and fps[t[3]] == "transactions":
            t[3] = fps.index("notifications")
    return broken


def _tests_tapping_eur(kit):
    """Names of the kit's tests that tap EUR (flat: a click on its locator; POM: its tap method)."""
    tap = re.compile(r'"home\.currencySegment\.EUR"\),[^\n]*e\.click\(\)|\.tap_eur\(\)')
    names = set()
    for path in kit.rglob("test_*.py"):
        for body in re.split(r"\n(?=def test_)", path.read_text(encoding="utf-8"))[1:]:
            if tap.search(body):
                names.add(re.match(r"def (test_\w+)", body).group(1))
    return names


@pytest.mark.parametrize("style", ["pom", "flat"])
def test_a_tap_that_opens_the_wrong_screen_fails_every_test_that_takes_it(tmp_path, style):
    # Today's ChaosBank kit: EUR -> Notifications kept "EUR opens Transactions" green on nav.back.
    result = _chaosbank(badge_loop=False)
    kit = _emit_pom_kit(result, tmp_path) if style == "pom" else _emit_kit(result, tmp_path)
    app = _fake_app(result, APP)
    healthy = _run_pytest(kit, app)
    assert healthy.returncode == 0, f"the kit failed against a healthy app:\n{healthy.stdout}\n{healthy.stderr}"
    taking_eur = _tests_tapping_eur(kit)
    assert taking_eur, "expected tests that tap EUR"
    proc = _run_pytest(kit, _wrong_destination(app, result), verbose=True)
    passed = set(re.findall(r"::(test_\w+) PASSED", proc.stdout))
    assert not passed & taking_eur, f"green although EUR opened Notifications: {passed & taking_eur}\n{proc.stdout}"
