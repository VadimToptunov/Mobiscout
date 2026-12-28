"""
Language-agnostic BDD model, built on the Page-Object framework model.

What a senior writes when a suite is BDD — and what the old generic glue was not:

* **declarative features** — one per screen, in the user's words. Steps name what the user
  does and sees (``When I tap Sign in``, ``Then I see Product``), never a locator, and the
  incidental clicks that only *reach* a screen collapse into ``Given I am on the Catalog
  screen``;
* **thin, typed step definitions** — each step is one call on a page object (the page owns
  locating, waiting and self-healing), grouped by the page they drive; no generic
  ``I tap "{string}"`` step dispatching on a locator registry;
* **Background** for the precondition every scenario of a feature shares, and **Scenario
  Outline** only where scenarios genuinely differ in data alone.

Step texts are unique across the whole suite (Cucumber matches a step regardless of its
Given/When/Then keyword), and free of every character a step pattern treats as syntax in
any target language, so one feature file drives every renderer. A step's single parameter,
where it has one, is a quoted string written ``{string}`` here; each renderer turns that
into its own pattern syntax.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

from framework.codegen.framework_model import (
    Call,
    FrameworkModel,
    PageDef,
    Scenario,
    _pascal_ident,
    readable_label,
    repeated,
)

PARAM = "{string}"

#: A scenario the kit could not build is still written, tagged ``@skip`` with its reason as its
#: description, so every runner reports it as skipped — the same count pytest, NUnit and JUnit
#: report for their skipped stubs. WebdriverIO and pytest-bdd skip the tag themselves; the
#: Cucumber-JVM, Behave and Reqnroll hooks do it for them. Its one step, never run, keeps it from
#: being an empty scenario, which Cucumber-JVM would run with no hooks and report as passed.
SKIP_TAG = "skip"
NOT_GENERATED_STEP = "this scenario was not generated"

#: Characters with pattern meaning somewhere — Cucumber expressions ( ) { } / \, parse-style
#: patterns { }, Gherkin outlines < > and tables |, quotes delimiting a parameter.
_UNSAFE = re.compile(r"[(){}\[\]/\\<>|\"`$^*+=~#@;:]")


@dataclass
class StepDef:
    """One step definition: a phrase bound to one page call (or, for ``arrive``, the taps
    that reach a page)."""

    keyword: str  # "Given" | "When" | "Then"
    text: str  # the pattern, with PARAM where the step takes a value
    page: str  # the PageDef it drives
    op: str  # "arrive", "stays" (still on the page after a tap on it) or a Call.op
    element: Optional[str] = None
    path: List[Call] = field(default_factory=list)  # arrive: the taps from the app's start
    sample: Optional[str] = (
        None  # enter_long: the fixed value it types (a long run of one char); tap: a list item's index
    )

    @property
    def has_param(self) -> bool:
        """Whether the step takes a (quoted string) value."""
        return PARAM in self.text


@dataclass
class GherkinStep:
    """One line of a scenario."""

    keyword: str  # "Given" | "When" | "Then" | "And"
    step: StepDef
    value: Optional[str] = None  # the concrete value, or "<column>" inside an outline

    @property
    def text(self) -> str:
        """The step as written in the feature file."""
        if not self.step.has_param:
            return self.step.text
        return self.step.text.replace(PARAM, f'"{self.value or ""}"')


@dataclass
class GherkinScenario:
    """A Scenario, or a Scenario Outline when ``examples`` is set."""

    title: str
    steps: List[GherkinStep]
    examples: Optional[Tuple[List[str], List[List[str]]]] = None  # (columns, rows)
    tags: List[str] = field(default_factory=list)  # e.g. "defect" — rendered as @defect


@dataclass
class Feature:
    """One feature file: the scenarios about one screen."""

    page: str
    title: str
    background: List[GherkinStep]
    scenarios: List[GherkinScenario]
    # Scenarios about this screen that could not be built, as (title, why) — rendered as
    # skipped scenarios (see SKIP_TAG) so the spec and the runner say what is missing.
    not_generated: List[Tuple[str, str]] = field(default_factory=list)


@dataclass
class BddModel:
    """Everything a BDD renderer needs: the page objects, the features and the step catalog."""

    fm: FrameworkModel
    features: List[Feature]
    steps: List[StepDef]  # only steps some feature uses, grouped by page in page order

    @property
    def skips(self) -> bool:
        """Whether a feature holds a scenario the kit could not build — the runner's hooks must
        then skip ``@skip`` scenarios and define their step (see SKIP_TAG)."""
        return any(f.not_generated for f in self.features)

    def steps_for(self, page: str) -> List[StepDef]:
        """The step definitions that drive ``page``."""
        return [s for s in self.steps if s.page == page]


def _words(text: str) -> str:
    """Free text made safe for a step phrase (see ``_UNSAFE``), whitespace collapsed."""
    return " ".join(_UNSAFE.sub(" ", text or "").split())


# The line boundaries besides \n and \r that Python's str.splitlines breaks at — behave reads a
# feature with it, so one raw in a step splits the step and the whole feature fails to parse.
_LINE_BOUNDARIES = "\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"


def step_value(value: Optional[str]) -> str:
    """A step's value as written between the quotes of a Gherkin step — escaped, never
    altered: ``\\`` ``"`` and line breaks become ``\\\\`` ``\\"`` ``\\n`` ``\\r``, any other
    line boundary (see ``_LINE_BOUNDARIES``) ``\\uXXXX``, and every step definition un-escapes
    it (``\\X`` -> ``X``, ``\\n``/``\\r``/``\\uXXXX`` -> that character), so a BDD kit types
    and compares exactly what the Page-Object kit does. A ``'`` right after a backslash is
    escaped as well: Cucumber's ``{string}`` itself turns ``\\'`` (and ``\\"``) into the bare
    quote, and must not eat a backslash the value really has."""
    out: List[str] = []
    prev = ""
    for ch in value or "":
        if ch in '\\"' or (ch == "'" and prev == "\\"):
            out.append("\\" + ch)
        elif ch in _LINE_BOUNDARIES:
            out.append(f"\\u{ord(ch):04x}")
        else:
            out.append({"\n": "\\n", "\r": "\\r"}.get(ch, ch))
        prev = ch
    return "".join(out)


def table_cell(value: str) -> str:
    """A :func:`step_value` as a Scenario Outline's Examples cell: the Gherkin parser
    un-escapes ``\\\\`` and ``\\|`` in a cell before substituting it into the step."""
    return value.replace("\\", "\\\\").replace("|", "\\|")


def _label(page: PageDef, key: str) -> str:
    """How a step names an element — by what it shows, or the words in its id
    (:func:`readable_label`: "notifications bell", never ``home.notificationsBell``), else its key
    in words."""
    return _words(readable_label(page.element(key))) or key.replace("_", " ")


def screen(title: str) -> str:
    """A screen's title as prose names the screen: "Queue screen", and "Configure home screen" —
    never "Configure home screen screen"."""
    return title if title.lower().endswith(" screen") else f"{title} screen"


def _screen(fm: FrameworkModel, page: PageDef) -> str:
    """How steps and feature titles name a page's screen: its title — numbered as its page class
    and the reports number it ("Search 7") only when another page bears that title too."""
    title = _words(page.title) or page.name
    stem = _pascal_ident(page.title)
    if sum(p.title == page.title for p in fm.pages) < 2 or not stem or not page.name.startswith(stem):
        return title
    number = page.name[len(stem) :]
    return f"{title} {number}" if number else title


def item_number(d: StepDef) -> Optional[int]:
    """The item (1 = the first) a step taps in a list — ``I tap item 3 of markets asset`` — or None."""
    return int(d.sample) + 1 if d.op == "tap" and d.sample is not None else None


def _phrase(op: str, title: str, label: str, sample: Optional[str] = None) -> Tuple[str, str]:
    """(keyword, phrase) for a page call on the ``title`` screen, about the element named ``label``."""
    return {
        "arrive": ("Given", f"I am on the {screen(title)}"),
        "tap": ("When", f"I tap item {int(sample) + 1} of {label}" if op == "tap" and sample else f"I tap {label}"),
        "enter": ("When", f"I enter {PARAM} into {label}"),
        "enter_long": ("When", f"I enter {len(sample or '')} characters into {label}"),
        "is_displayed": ("Then", f"I see the {screen(title)}"),
        "stays": ("Then", f"I am still on the {screen(title)}"),
        "has": ("Then", f"I see {label}"),
        "lacks": ("Then", f"I do not see {label}"),
        "text_is": ("Then", f"{label} shows {PARAM}"),
        "is_enabled": ("Then", f"{label} is enabled"),
        "app_running": ("Then", "the app is still running"),
        "back": ("When", "I go back"),
        "swipe": ("When", f"I swipe {sample}"),
    }[op]


def _arrival_paths(fm: FrameworkModel) -> Dict[str, List[Call]]:
    """Per page, the shortest run of navigating taps some scenario used to reach it from the
    app's start — a path known to work without input. The entry page is reached by none."""
    if not fm.pages:
        return {}
    entry = fm.pages[0].name
    paths: Dict[str, List[Call]] = {entry: []}
    for sc in fm.scenarios:
        current = entry
        taken: List[Call] = []
        for call in sc.calls:
            if call.op != "tap" or call.page != current or call.element is None:
                break
            target = fm.page(current).element(call.element).navigates_to
            if not target:
                break
            taken = [*taken, call]
            current = target
            if current not in paths or len(taken) < len(paths[current]):
                paths[current] = taken
    return paths


def _split(fm: FrameworkModel, sc: Scenario, paths: Dict[str, List[Call]]) -> Tuple[str, List[Call]]:
    """(the page the scenario starts on, the calls it makes there).

    The navigating taps that only *reach* the screen a scenario is about become ``Given I am
    on <screen>`` — unless reaching it IS the behaviour (all that follows is the arrival
    check, or the scenario is about those taps: "Tapping X opens Y", a journey), which stays
    a When/Then. And only when that Given takes the very same taps: one that reaches the
    screen another way would leave the scenario's own taps untested under its title."""
    entry = fm.pages[0].name
    current, k = entry, 0
    for i, call in enumerate(sc.calls):
        if call.op != "tap" or call.page != current or call.element is None:
            break
        target = fm.page(current).element(call.element).navigates_to
        if not target:
            break
        current, k = target, i + 1
    if k == 0 or current not in paths or fm.page(current).identity is None:
        return entry, sc.calls
    if sc.arrival or sc.calls[:k] != paths[current]:
        return entry, sc.calls
    rest = sc.calls[k:]
    if rest and rest[0].op == "is_displayed" and rest[0].page == current:
        rest = rest[1:]  # arriving already proves the screen is shown
    if not rest:
        return entry, sc.calls
    return current, rest


class _Catalog:
    """Builds step definitions on demand, one per (page, op, element), with phrases unique
    across the suite."""

    def __init__(self, fm: FrameworkModel, paths: Dict[str, List[Call]]):
        self.fm, self.paths = fm, paths
        self.defs: Dict[Tuple[str, str, Optional[str], Optional[str]], StepDef] = {}

    def get(self, page: str, op: str, element: Optional[str] = None, sample: Optional[str] = None) -> StepDef:
        """The step definition for a page call, created on first use."""
        key = (page, op, element, sample)
        if key not in self.defs:
            p = self.fm.page(page)
            keyword, text = _phrase(op, _screen(self.fm, p), _label(p, element) if element else "", sample)
            self.defs[key] = StepDef(keyword, text, page, op, element, list(self.paths.get(page, [])), sample)
        return self.defs[key]

    def _clashes(self) -> List[List[StepDef]]:
        """The step definitions sharing one phrase, in groups."""
        by_text: Dict[str, List[StepDef]] = {}
        for d in self.defs.values():
            by_text.setdefault(d.text, []).append(d)
        return [group for group in by_text.values() if len(group) > 1]

    def finish(self) -> List[StepDef]:
        """Disambiguate phrases shared by steps, then order by page. Two elements of one page that
        read the same are named by their keys instead ("topic selection" and "topic selection
        view"); one phrase on several pages names its screen ("I tap search on the Queue screen") —
        never the page class."""
        for clash in self._clashes():
            for d in clash:
                same_page = sum(o.page == d.page for o in clash) > 1
                if same_page and d.element is not None:
                    _, d.text = _phrase(
                        d.op, _screen(self.fm, self.fm.page(d.page)), _words(d.element.replace("_", " ")), d.sample
                    )
        for clash in self._clashes():
            if len({d.page for d in clash}) > 1:
                for d in clash:
                    d.text = f"{d.text} on the {screen(_screen(self.fm, self.fm.page(d.page)))}"
        seen: Set[str] = set()
        for d in self.defs.values():  # still shared (nothing else tells them apart): numbered
            text, n = d.text, 2
            while text in seen:
                text, n = f"{d.text} {n}", n + 1
            d.text = text
            seen.add(text)
        order = {p.name: i for i, p in enumerate(self.fm.pages)}
        clause = {"Given": 0, "When": 1, "Then": 2}
        return sorted(self.defs.values(), key=lambda d: (order[d.page], clause[d.keyword]))


def _lines(catalog: _Catalog, start: str, calls: List[Call], with_given: bool) -> List[GherkinStep]:
    """A scenario's steps, keywords folded to And where the clause repeats."""
    steps: List[GherkinStep] = []
    if with_given:
        steps.append(GherkinStep("Given", catalog.get(start, "arrive")))
        if len(calls) > 1 and calls[0].op == "is_displayed" and calls[0].page == start:
            calls = calls[1:]  # the Given already proved this screen is shown
    for i, call in enumerate(calls):
        op = call.op
        if op in ("app_running", "back"):  # not about any one screen: one definition, on the entry page
            d = catalog.get(catalog.fm.pages[0].name, op)
            steps.append(GherkinStep(d.keyword, d))
            continue
        if op == "is_displayed" and i and calls[i - 1].op == "tap" and calls[i - 1].page == call.page:
            op = "stays"  # the tap was meant to go nowhere (a rejected form)
        if op == "enter" and repeated(call.value):  # too-long input: say its length, not 300 x's
            d = catalog.get(call.page, "enter_long", call.element, sample=call.value)
            steps.append(GherkinStep(d.keyword, d))
            continue
        # A list's item: the step says which (``I tap item 3 of ...``), a swipe its direction
        # (``I swipe left``): the value is no parameter.
        d = catalog.get(call.page, op, call.element, sample=call.value if op in ("tap", "swipe") else None)
        steps.append(GherkinStep(d.keyword, d, step_value(call.value) if d.has_param else None))
    prev = None
    for s in steps:
        clause = s.step.keyword
        s.keyword = "And" if clause == prev else clause
        prev = clause
    return steps


def _title(sc: Scenario) -> str:
    """A scenario's title: its description's first sentence, as a phrase."""
    return _words(sc.title) or sc.name.replace("_", " ")


def _outlines(scenarios: List[GherkinScenario]) -> List[GherkinScenario]:
    """Merge scenarios that differ ONLY in the values they enter into one Scenario Outline —
    the data table then carries the variation. Anything else stays a plain Scenario."""
    groups: List[List[GherkinScenario]] = []
    by_shape: Dict[tuple, List[GherkinScenario]] = {}
    for sc in scenarios:
        shape = (tuple(sc.tags), *((s.step.text, s.value if s.step.op != "enter" else None) for s in sc.steps))
        if any(s.step.op == "enter" for s in sc.steps) and shape in by_shape:
            by_shape[shape].append(sc)
            continue
        group = [sc]
        by_shape.setdefault(shape, group)
        groups.append(group)
    for group in (g for g in groups if len(g) > 1):
        sc = group[0]
        enters = [i for i, s in enumerate(sc.steps) if s.step.op == "enter"]
        columns: List[str] = []
        for i in enters:
            base = sc.steps[i].step.element or "value"
            name, n = base, 2
            while name in columns:
                name, n = f"{base}_{n}", n + 1
            columns.append(name)
        rows = [[v.steps[i].value or "" for i in enters] for v in group]
        sc.title = _merged_title([v.title for v in group])
        for i, col in zip(enters, columns):
            sc.steps[i].value = f"<{col}>"
        sc.examples = (columns, rows)
    return [g[0] for g in groups]


def _merged_title(titles: List[str]) -> str:
    """One title for scenarios merged into an Outline: the words they share, with the parts
    that differ joined by "or" — "Submitting the form with invalid data or empty fields is
    rejected"."""
    if len(set(titles)) == 1:
        return titles[0]
    words = [t.split() for t in titles]
    head = 0
    while all(len(w) > head for w in words) and len({w[head] for w in words}) == 1:
        head += 1
    tail = 0
    while all(len(w) > head + tail for w in words) and len({w[-1 - tail] for w in words}) == 1:
        tail += 1
    middles = []
    for w in words:
        middle = " ".join(w[head : len(w) - tail])
        if middle and middle not in middles:
            middles.append(middle)
    parts = [
        " ".join(words[0][:head]),
        " or ".join(middles),
        " ".join(words[0][len(words[0]) - tail :] if tail else []),
    ]
    return " ".join(p for p in parts if p)


def _titled_apart(missing: List[Tuple[str, str]], taken: Set[str]) -> List[Tuple[str, str]]:
    """The skipped scenarios, each titled apart from ``taken`` and from one another: a runner
    names its tests by the title, and two of one name report as one."""
    out: List[Tuple[str, str]] = []
    for title, why in missing:
        name, n = title, 2
        while name in taken:
            name, n = f"{title} ({n})", n + 1
        taken.add(name)
        out.append((name, why))
    return out


def build_bdd_model(fm: FrameworkModel) -> BddModel:
    """The Page-Object framework model -> declarative features + a thin step catalog."""
    if not fm.pages:
        return BddModel(fm=fm, features=[], steps=[])
    paths = _arrival_paths(fm)
    catalog = _Catalog(fm, paths)
    by_group: Dict[str, List[Scenario]] = {}
    for sc in fm.scenarios:
        by_group.setdefault(sc.group, []).append(sc)

    features: List[Feature] = []
    for page in fm.pages:
        missing = [(_title(sc), sc.skip or "") for sc in fm.skipped if sc.group == page.name]
        if page.name not in by_group:
            if missing:  # nothing runnable, but the spec still says what is missing and why
                features.append(Feature(page.name, _screen(fm, page), [], [], _titled_apart(missing, set())))
            continue
        scenarios: List[GherkinScenario] = []
        titles: Set[str] = set()
        for sc in by_group[page.name]:
            start, calls = _split(fm, sc, paths)
            # "Given I am on <start>" needs something to prove it — the start page's identity.
            with_given = fm.page(start).identity is not None
            title, n = _title(sc), 2
            while title in titles:  # a runner names its tests by the title: two of one name report as one
                title, n = f"{_title(sc)} ({n})", n + 1
            titles.add(title)
            tags = (["defect"] if sc.defect else []) + list(sc.platforms or [])
            scenarios.append(GherkinScenario(title, _lines(catalog, start, calls, with_given), tags=tags))
        scenarios = _outlines(scenarios)
        background: List[GherkinStep] = []
        firsts = {gs.steps[0].step.text if gs.steps else None for gs in scenarios}
        if (
            len(scenarios) > 1
            and len(firsts) == 1
            and all(gs.steps and gs.steps[0].keyword == "Given" for gs in scenarios)
        ):
            background = [scenarios[0].steps[0]]
            for gs in scenarios:
                gs.steps = gs.steps[1:]
                if gs.steps and gs.steps[0].keyword == "And":
                    gs.steps[0].keyword = gs.steps[0].step.keyword
        missing = _titled_apart(missing, {gs.title for gs in scenarios})
        features.append(Feature(page.name, _screen(fm, page), background, scenarios, missing))
    return BddModel(fm=fm, features=features, steps=catalog.finish())


def render_feature(feature: Feature, app_name: str) -> str:
    """One ``.feature`` file — identical for every step-definition language."""
    out = [
        f"Feature: {screen(_words(feature.title) or feature.page)}",
        f"  What the {screen(_words(feature.title) or feature.page)} of {app_name} shows and does.",
        "  Auto-generated by Mobiscout. Regenerate rather than hand-edit.",
        "",
    ]
    if feature.background:
        out.append("  Background:")
        out += [f"    {s.keyword} {s.text}" for s in feature.background]
        out.append("")
    for sc in feature.scenarios:
        if sc.tags:
            out.append("  " + " ".join(f"@{t}" for t in sc.tags))
        out.append(f"  {'Scenario Outline' if sc.examples else 'Scenario'}: {sc.title}")
        out += [f"    {s.keyword} {s.text}" for s in sc.steps]
        if sc.examples:
            columns, rows = sc.examples
            out += ["", "    Examples:", "      | " + " | ".join(columns) + " |"]
            out += ["      | " + " | ".join(table_cell(cell) for cell in row) + " |" for row in rows]
        out.append("")
    for title, why in feature.not_generated:
        # The reason as the scenario's description: free text, so nothing in it is Gherkin syntax
        # once it starts with words of ours and sits on one line.
        out.append(f"  @{SKIP_TAG}")
        out.append(f"  Scenario: {title}")
        out.append(f"    Not generated, needs attention: {' '.join(why.split())}")
        out.append("")
        out.append(f"    Given {NOT_GENERATED_STEP}")
        out.append("")
    return "\n".join(out)
