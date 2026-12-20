"""
Shared, language-agnostic BDD helpers.

The Gherkin ``.feature`` file is the same regardless of which language the step
definitions are written in — that is the whole point of BDD. So feature
rendering and the friendly target/phrase logic live here and are reused by
every BDD emitter (pytest-bdd, Cucumber-JVM, Cucumber.js), guaranteeing
byte-identical feature files across languages.

Each language emitter only supplies its own step-definition template and its
own rendering of the LOCATORS registry (primary + ranked fallbacks).
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

from framework.codegen.emitters._escape import single_line
from framework.codegen.emitters._naming import snake
from framework.codegen.ir import ActionType, AssertionType, Selector, Step, TestCase, TestModel


def target_key(sel: Optional[Selector]) -> str:
    """A friendly, human-facing handle for a selector — the Gherkin target name
    and the LOCATORS registry key. Stable and readable."""
    if sel is None:
        return "element"
    return canonical_target(sel.description or sel.value)


def canonical_target(value: str) -> str:
    """The one spelling of a target used on *both* sides of the BDD contract.

    The registry is keyed by this and the feature step carries the same text, so
    the lookup at runtime is an exact hit. It has to be free of everything that
    only survives a round trip on one side: ``"`` and ``\\`` are Cucumber
    ``{string}`` escapes that cucumber-jvm/cucumber.js unescape but pytest-bdd's
    ``parsers.parse`` does not (the step would capture ``Say \\"hi\\"`` and miss
    the key), and a newline is *irreversibly* flattened to a space in the feature
    — so a key holding one can never match. Examples-table cells are trimmed by
    every Gherkin parser too, hence the whitespace collapse.
    """
    return re.sub(r"\s+", " ", value.replace('"', "'").replace("\\", "/")).strip()


def gherkin_quote(value: str) -> str:
    """Escape a value for safe embedding *between double quotes* in a Gherkin
    step (a Cucumber ``{string}`` argument).

    A raw ``"`` would close the argument early — unbalancing it so no step
    definition matches — and a raw newline would split the step across lines,
    corrupting the ``.feature`` for every Cucumber parser. So the backslash and
    the double quote are backslash-escaped (Cucumber ``{string}`` understands
    ``\\"``), and any newline/carriage-return is neutralised to a space, since a
    single step must stay on one line.
    """
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\r\n", " ").replace("\n", " ").replace("\r", " ")


def examples_cell(value: str) -> str:
    """Escape a value for a cell of a Gherkin ``Examples:`` table.

    Table cells are pipe-delimited, so a raw ``|`` in the value splits the row
    into extra columns (misaligning it against the header and corrupting the
    outline for every parser); a raw newline splits the single-line row in two.
    Gherkin escapes a literal pipe as ``\\|`` (and a literal backslash as
    ``\\\\``); newlines have no in-cell representation, so they are neutralised
    to a space — a cell must stay on one line.

    A ``"`` is escaped for the *step*, not the cell: the cell value is
    substituted into a quoted argument (``I enter "<email>" into ...``), so a raw
    quote would close that argument early and no Cucumber-expression step would
    match the outline at all.
    """
    escaped = value.replace("\\", "\\\\").replace("|", "\\|").replace('"', '\\"')
    return escaped.replace("\r\n", " ").replace("\n", " ").replace("\r", " ")


# Which Gherkin clause an action belongs to. Consecutive steps in the same
# clause render as "And" for readability.
_CLAUSE = {
    ActionType.LAUNCH: "Given",
    ActionType.TAP: "When",
    ActionType.TYPE: "When",
    ActionType.SWIPE: "When",
    ActionType.WAIT: "When",
    ActionType.BACK: "When",
    ActionType.ASSERT: "Then",
    ActionType.LONG_PRESS: "When",
    ActionType.SCROLL_TO: "When",
    ActionType.DEEP_LINK: "When",
    ActionType.PRESS_KEY: "When",
    ActionType.SWITCH_CONTEXT: "When",
}


def phrase(step: Step, type_param: Optional[str] = None) -> str:
    """The canonical Gherkin step text — must match the step-def parser in every
    language (Cucumber expressions: {string}, {int}).

    ``type_param``: when set, a TYPE step's value is rendered as a
    ``<placeholder>`` so the scenario becomes a data-driven Scenario Outline.
    """
    a = step.action
    if a is ActionType.LAUNCH:
        return "the app is launched"
    if a is ActionType.TYPE and step.otp:
        # An authenticator gate: the code is computed from the secret's variable when it runs.
        return f'I enter the one-time code from {step.env} into "{gherkin_quote(target_key(step.selector))}"'
    if a is ActionType.TYPE and step.env:
        # A sign-in value the kit reads from the environment at run time — only its name
        # is written down. (Never an Examples column: a table cell would hold the value.)
        return f'I enter the value of {step.env} into "{gherkin_quote(target_key(step.selector))}"'
    if a is ActionType.TYPE:
        # A <placeholder> is a Scenario-Outline column reference and must stay
        # literal; only a concrete typed value needs escaping.
        value = f"<{type_param}>" if type_param else gherkin_quote(step.text or "")
        return f'I enter "{value}" into "{gherkin_quote(target_key(step.selector))}"'
    if a is ActionType.TAP:
        return f'I tap "{gherkin_quote(target_key(step.selector))}"'
    if a is ActionType.SWIPE:
        return f"I swipe {step.direction or 'up'}"
    if a is ActionType.LONG_PRESS:
        return f'I long-press "{gherkin_quote(target_key(step.selector))}"'
    if a is ActionType.SCROLL_TO:
        return f'I scroll to "{gherkin_quote(target_key(step.selector))}"'
    if a is ActionType.DEEP_LINK:
        return f'I open the deep link "{gherkin_quote(step.text or "")}"'
    if a is ActionType.PRESS_KEY:
        return f'I press the "{gherkin_quote(step.text or "")}" key'
    if a is ActionType.SWITCH_CONTEXT:
        return "I switch to the web context" if step.text == "web" else "I switch to the native context"
    if a is ActionType.WAIT:
        return f"I wait {int(step.timeout or 5)} seconds"
    if a is ActionType.BACK:
        return "I press back"
    if a is ActionType.ASSERT:
        key = gherkin_quote(target_key(step.selector))
        if step.assertion is AssertionType.VISIBLE:
            return f'"{key}" is visible'
        if step.assertion is AssertionType.TEXT_EQUALS:
            return f'"{key}" text is "{gherkin_quote(step.expected or "")}"'
        if step.assertion is AssertionType.ENABLED:
            return f'"{key}" is enabled'
    raise ValueError(f"Unsupported step for BDD: {a} / {step.assertion}")


def scenario_lines(steps: List[Step]) -> List[Dict[str, str]]:
    """Assign Given/When/Then/And keywords to a case's steps."""
    lines: List[Dict[str, str]] = []
    prev_clause = None
    for step in steps:
        clause = _CLAUSE[step.action]
        keyword = "And" if clause == prev_clause else clause
        lines.append({"keyword": keyword, "phrase": phrase(step)})
        prev_clause = clause
    return lines


def collect_targets(model: TestModel) -> List[Tuple[str, Selector]]:
    """De-duplicated, ordered (target_key, selector) for every selector in the
    model. Each language emitter renders its own LOCATORS registry from this."""
    seen: Dict[str, Selector] = {}
    order: List[str] = []
    for case in model.cases:
        for step in case.steps:
            if step.selector is None:
                continue
            key = target_key(step.selector)
            if key not in seen:
                seen[key] = step.selector
                order.append(key)
    return [(k, seen[k]) for k in order]


def _param_name(target: str, used: set) -> str:
    """A clean Examples-column name for a form field (e.g. Email -> email)."""
    base = re.sub(r"[^0-9a-zA-Z_]", "_", snake(target)).strip("_") or "value"
    name, i = base, 2
    while name in used:
        name, i = f"{base}{i}", i + 1
    used.add(name)
    return name


def _type_outline(case: TestCase) -> Optional[List[str]]:
    """If the case fills a form, render it as a Scenario Outline whose typed
    values are Examples columns — the tester plugs their own data in the table."""
    type_steps = [s for s in case.steps if s.action is ActionType.TYPE and s.selector is not None and not s.env]
    if not type_steps:
        return None
    used: set = set()
    params = {id(s): _param_name(target_key(s.selector), used) for s in type_steps}
    lines = [f"  Scenario Outline: {single_line(case.description) or case.name}"]
    prev = None
    for step in case.steps:
        clause = _CLAUSE[step.action]
        keyword = "And" if clause == prev else clause
        lines.append(f"    {keyword} {phrase(step, params.get(id(step)))}")
        prev = clause
    names = [params[id(s)] for s in type_steps]
    lines.append("")
    lines.append("    Examples:")
    lines.append("      | " + " | ".join(names) + " |")
    # Only the data the crawl actually used. A single Examples row is valid Gherkin and
    # runs exactly the recorded flow; the tester adds their own rows. A previous version
    # fabricated a second row of invented values (user2@example.com, Secret123!) — but the
    # assertions aren't parameterized, so on an auth or negative-form case that second row
    # fed wrong input to a literal expectation and failed by construction.
    lines.append("      | " + " | ".join(examples_cell((s.text or "").strip()) for s in type_steps) + " |")
    return lines


def _visible_outline(case: TestCase) -> Optional[List[str]]:
    """If the case only asserts visibility of many elements, collapse it to one
    Scenario Outline over "<element>" is visible with an Examples table."""
    targets: List[str] = []
    seen: set = set()
    for step in case.steps:
        if step.action is ActionType.LAUNCH:
            continue
        if step.action is not ActionType.ASSERT or step.selector is None:
            return None  # has taps/types -> not a plain state case
        if step.assertion is AssertionType.VISIBLE:
            key = target_key(step.selector)
            if key not in seen:
                seen.add(key)
                targets.append(key)
        # ENABLED asserts are folded away — visibility already covers presence.
    if len(targets) < 2:
        return None
    lines = [
        f"  Scenario Outline: {single_line(case.description) or case.name}",
        "    Given the app is launched",
        '    Then "<element>" is visible',
        "",
        "    Examples:",
        "      | element |",
    ]
    lines += [f"      | {examples_cell(t)} |" for t in targets]
    return lines


def render_feature(model: TestModel) -> str:
    """Render the language-agnostic Gherkin feature file. Cases that fill forms or
    assert many elements become parameterized Scenario Outlines (Examples tables);
    the rest stay plain Scenarios. Identical bytes across step-def languages."""
    out: List[str] = [f"Feature: {model.name}"]
    if model.description:
        out.append(f"  {model.description}")
    out.append("")
    for case in model.cases:
        block = _type_outline(case) or _visible_outline(case)
        if block is None:
            block = [f"  Scenario: {single_line(case.description) or case.name}"]
            for line in scenario_lines(case.steps):
                block.append(f"    {line['keyword']} {line['phrase']}")
        out.extend(block)
        out.append("")
    return "\n".join(out) + "\n"
