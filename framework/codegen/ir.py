"""
Codegen IR — language-agnostic Intermediate Representation for generated tests.

This is the single source of truth for *what* a test does. It carries no
language- or framework-specific syntax. Emitters (one per target language)
turn an :class:`TestModel` into runnable source code via templates.

Pipeline:  AppModel / CrawlResult -> (app_model_adapter | crawler.to_codegen) -> TestModel -> Emitter -> files

Everything here is plain dataclasses with ``to_dict``/``from_dict`` so IR can
be serialized as JSON fixtures for golden-file tests (no device required).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional

from framework.domain import Platform


class ActionType(Enum):
    """A single interaction the test performs."""

    LAUNCH = "launch"  # start the app under test
    TAP = "tap"  # tap an element
    TYPE = "type"  # type text into an element
    SWIPE = "swipe"  # swipe in a direction
    WAIT = "wait"  # wait for an element / timeout
    BACK = "back"  # press the system back button
    ASSERT = "assert"  # verify an expectation
    LONG_PRESS = "long_press"  # long-press an element
    SCROLL_TO = "scroll_to"  # scroll until an element is on screen
    DEEP_LINK = "deep_link"  # open a deep link / URL scheme (step.text = url)
    PRESS_KEY = "press_key"  # press a hardware/soft key (step.text = key name)
    SWITCH_CONTEXT = "switch_context"  # switch native<->webview context (step.text = "web" | "native")


class AssertionType(Enum):
    """The expectation checked by an ``ASSERT`` action."""

    VISIBLE = "visible"
    NOT_VISIBLE = "not_visible"
    ENABLED = "enabled"
    TEXT_EQUALS = "text_equals"
    # The app under test is still running in the foreground (it did not crash). Carries no
    # selector; only the Page-Object framework kits render it (defect tests).
    APP_RUNNING = "app_running"


class SelectorStrategy(Enum):
    """Abstract locator strategy. Each emitter maps these to its own binding
    (e.g. AppiumBy.ID for Python, By.id(...) for Java). Keeping the strategy
    abstract is what keeps the IR language-agnostic.

    The ``FLUTTER_*`` strategies are the widget-tree finders of the
    appium-flutter-integration-driver (Route B): a Flutter app paints into one
    opaque canvas, so the only locators that resolve at runtime are the driver's
    own finders (W3C strategies ``-flutter key`` / ``-flutter semantics label`` /
    ``-flutter text`` / ``-flutter type``). They are a closed family — a Flutter
    selector never falls back to a native strategy, which would not resolve on
    the canvas — and only the Appium Python/Java/Kotlin kits bind them."""

    ID = "id"
    ACCESSIBILITY_ID = "accessibility_id"
    XPATH = "xpath"
    CLASS_NAME = "class_name"
    TEXT = "text"
    FLUTTER_KEY = "flutter_key"  # ValueKey — developer-assigned, most stable
    FLUTTER_SEMANTICS = "flutter_semantics"  # Semantics label (accessibility)
    FLUTTER_TEXT = "flutter_text"  # visible widget text
    FLUTTER_TYPE = "flutter_type"  # widget type — last resort (first of type)


# The finders only the appium-flutter-integration-driver understands. A kit that
# cannot emit them (a native kit like Espresso, or one with no published Flutter
# binding like WebdriverIO/.NET) must fail loudly rather than emit a native
# locator that would never resolve on the Flutter canvas.
FLUTTER_STRATEGIES = frozenset(
    {
        SelectorStrategy.FLUTTER_KEY,
        SelectorStrategy.FLUTTER_SEMANTICS,
        SelectorStrategy.FLUTTER_TEXT,
        SelectorStrategy.FLUTTER_TYPE,
    }
)


def unsupported_flutter(kit: str) -> ValueError:
    """A clear error for a kit asked to render a Flutter (Route B) locator it has
    no published finder for — see :data:`FLUTTER_STRATEGIES`."""
    return ValueError(
        f"{kit} cannot locate Flutter widgets (Route B): the "
        f"appium-flutter-integration-driver needs its own key/semantics/text/type "
        f"finders. Generate the Appium Python, Java, or Kotlin kit for a Flutter app."
    )


@dataclass
class Selector:
    """How to locate an element, with ranked fallbacks for self-healing.

    ``score`` is a stability estimate (0..1, higher = more stable): the strategy
    tier (accessibility-id > resource-id > text) with a penalty for dynamic text.
    The model path ranks candidates by it; emitters may surface it as a comment so
    a human can see how fragile a locator is.
    """

    strategy: SelectorStrategy
    value: str
    score: float = 1.0
    description: str = ""
    fallbacks: List["Selector"] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        """Serialize to a JSON-safe dict (enum → value; fallbacks recursed)."""
        return {
            "strategy": self.strategy.value,
            "value": self.value,
            "score": self.score,
            "description": self.description,
            "fallbacks": [f.to_dict() for f in self.fallbacks],
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Selector":
        """Rebuild a Selector (and its fallback chain) from :meth:`to_dict` output."""
        return cls(
            strategy=SelectorStrategy(data["strategy"]),
            value=data["value"],
            score=data.get("score", 1.0),
            description=data.get("description", ""),
            fallbacks=[cls.from_dict(f) for f in data.get("fallbacks", [])],
        )


_RESOURCE_ID_XPATH = re.compile(r"""//\*\[@resource-id=(?:"([^"]*)"|'([^']*)')\]""")


def bare_resource_id(sel: Selector) -> Optional[str]:
    """The bare resource-id (no ``:id/``: a Compose testTag or React Native testID) an
    Android ``//*[@resource-id="..."]`` locator names, or None for any other selector.
    A bare id is located by that XPath because UiAutomator2 rewrites a bare ID lookup to
    ``<pkg>:id/<id>`` and never finds it."""
    m = _RESOURCE_ID_XPATH.fullmatch(sel.value) if sel.strategy is SelectorStrategy.XPATH else None
    rid = None if m is None else (m.group(1) if m.group(1) is not None else m.group(2))
    return rid if rid is not None and ":id/" not in rid else None


@dataclass
class Step:
    """One step of a test case."""

    action: ActionType
    selector: Optional[Selector] = None
    text: Optional[str] = None  # for TYPE
    # For TYPE: the environment variable whose value is typed at run time, instead of ``text``.
    # A secret the crawl used (a sign-in password) is never written into the kit's tests: only its
    # name (the value is in the kit's .env).
    env: Optional[str] = None
    # For TYPE with ``env``: the variable holds the account's base32 authenticator secret, and
    # the step types the current one-time code computed from it (RFC 6238), not the value.
    otp: bool = False
    # For TYPE with ``env``: words naming the sign-in field (its id, label or text contains one),
    # so a runner that cannot use the step's XPath (Maestro, Espresso) still finds the field.
    hints: Optional[List[str]] = None
    assertion: Optional[AssertionType] = None  # for ASSERT
    expected: Optional[str] = None  # for ASSERT TEXT_EQUALS
    direction: Optional[str] = None  # for SWIPE: up/down/left/right
    timeout: Optional[float] = None  # for WAIT
    description: str = ""
    # For a TAP built from a crawl: the crawled element (a ``CrawlElement``) it taps. Its locator
    # can find several (a list's rows sharing one), and a page object must tap the row the crawl
    # tapped. Bookkeeping only: never serialized, never compared.
    element: Optional[Any] = field(default=None, repr=False, compare=False)

    def to_dict(self) -> Dict[str, Any]:
        """Serialize to a compact dict, omitting the fields this action doesn't use."""
        out: Dict[str, Any] = {"action": self.action.value}
        if self.selector is not None:
            out["selector"] = self.selector.to_dict()
        if self.text is not None:
            out["text"] = self.text
        if self.env is not None:
            out["env"] = self.env
        if self.otp:
            out["otp"] = True
        if self.hints is not None:
            out["hints"] = list(self.hints)
        if self.assertion is not None:
            out["assertion"] = self.assertion.value
        if self.expected is not None:
            out["expected"] = self.expected
        if self.direction is not None:
            out["direction"] = self.direction
        if self.timeout is not None:
            out["timeout"] = self.timeout
        if self.description:
            out["description"] = self.description
        return out

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Step":
        """Rebuild a Step from :meth:`to_dict` output, restoring enums and nested selector."""
        return cls(
            action=ActionType(data["action"]),
            selector=Selector.from_dict(data["selector"]) if data.get("selector") else None,
            text=data.get("text"),
            env=data.get("env"),
            otp=bool(data.get("otp")),
            hints=list(data["hints"]) if data.get("hints") is not None else None,
            assertion=AssertionType(data["assertion"]) if data.get("assertion") else None,
            expected=data.get("expected"),
            direction=data.get("direction"),
            timeout=data.get("timeout"),
            description=data.get("description", ""),
        )


@dataclass
class TestCase:
    """A named sequence of steps — typically one path through the app flow."""

    __test__ = False  # not a pytest test class despite the name
    name: str
    steps: List[Step] = field(default_factory=list)
    description: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "steps": [s.to_dict() for s in self.steps],
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "TestCase":
        return cls(
            name=data["name"],
            description=data.get("description", ""),
            steps=[Step.from_dict(s) for s in data.get("steps", [])],
        )


@dataclass
class TestModel:
    """A full generated test suite, ready to hand to any emitter."""

    __test__ = False  # not a pytest test class despite the name
    name: str  # suite / class name, e.g. "LoginFlow"
    app_package: str  # app under test, e.g. "com.example.app"
    platform: Platform = Platform.ANDROID
    cases: List[TestCase] = field(default_factory=list)
    app_activity: Optional[str] = None  # Android entry activity
    description: str = ""
    # UI toolkit of the app under test: native | compose | flutter | hybrid. It
    # changes how elements must be located, so emitters surface the right guidance.
    toolkit: str = "native"
    # Whether every interactive control the crawl saw carries a resource-id
    # (coverage_report.has_stable_ids): such an app already exposes stable ids, so the kit
    # must not tell it to add them. False when unknown.
    stable_ids: bool = False
    # App launch arguments used during the crawl (e.g. skip a login gate). Emitted
    # into the driver setup so generated tests start in the same state the crawl did.
    launch_args: List[str] = field(default_factory=list)
    # Android: the package the app's R class is generated in — its module's Gradle namespace,
    # read from the source, the build or the installed app (devices.app_metadata). It is not the installed
    # package when the build adds an applicationIdSuffix. None: not read.
    namespace: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "app_package": self.app_package,
            "platform": self.platform.value,
            "app_activity": self.app_activity,
            "description": self.description,
            "toolkit": self.toolkit,
            "stable_ids": self.stable_ids,
            "launch_args": list(self.launch_args),
            "namespace": self.namespace,
            "cases": [c.to_dict() for c in self.cases],
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "TestModel":
        return cls(
            name=data["name"],
            app_package=data["app_package"],
            platform=Platform(data.get("platform", "android")),
            app_activity=data.get("app_activity"),
            description=data.get("description", ""),
            toolkit=data.get("toolkit", "native"),
            stable_ids=bool(data.get("stable_ids", False)),
            launch_args=list(data.get("launch_args", [])),
            namespace=data.get("namespace"),
            cases=[TestCase.from_dict(c) for c in data.get("cases", [])],
        )


def env_inputs(model: TestModel) -> List[str]:
    """The environment variables the model's steps type at run time (:attr:`Step.env`), in
    first-use order — what a kit must say to set before it runs, and the only form in which a
    credential the crawl used reaches the kit."""
    names: List[str] = []
    for case in model.cases:
        for step in case.steps:
            if step.env and step.env not in names:
                names.append(step.env)
    return names


def uses_otp(model: TestModel) -> bool:
    """Whether a step types a one-time code (:attr:`Step.otp`): a kit renders the code
    generator only then."""
    return any(step.otp for case in model.cases for step in case.steps)


def uses_flutter_finders(model: TestModel) -> bool:
    """Whether a model locates with Flutter integration-driver finders (Route B) rather
    than native locators (Route A).

    A ``toolkit == "flutter"`` model can be either: **Route B** (a cooperating build +
    the integration driver) carries ``FLUTTER_*`` selectors — real widget finders — while
    **Route A** (a foreign app with no integration driver) carries the native
    semantics/text locators the app projects into the accessibility tree. The two need
    different guidance, so the emitters tell them apart by the selector strategies the
    model actually uses, not by ``toolkit`` alone.
    """

    def _is_flutter(sel: Selector) -> bool:
        return sel.strategy in FLUTTER_STRATEGIES or any(_is_flutter(f) for f in sel.fallbacks)

    return any(step.selector is not None and _is_flutter(step.selector) for case in model.cases for step in case.steps)
