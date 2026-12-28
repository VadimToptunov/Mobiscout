"""
Language-agnostic test-framework model — the shape every Page-Object renderer shares.

A crawl becomes what a senior automation engineer would hand-write:

* **pages** — one per screen: private ranked locators, intention methods
  (``tap_sign_in()`` returning the page it opens, ``enter_email(value)`` returning
  itself), queries only where a test needs them, and an *identity* element that proves
  the page is on screen (distinctive to that page, never shared chrome like a logo);
* **scenarios** — tests expressed as calls on those pages, not raw locators, grouped by
  the screen they are about.

Each language renderer (Python today; Java/Kotlin/JS/C# next) turns this into its own
idiomatic layout: a BasePage with the shared plumbing, one page class per screen, a
driver fixture/base test, and test modules that read like intent.
"""

from __future__ import annotations

import keyword
import re
from dataclasses import dataclass, field, replace
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from framework.codegen.emitters._naming import pascal, snake
from framework.codegen.ir import ActionType, AssertionType, Platform, Selector, Step, TestCase, TestModel
from framework.crawler.models import CrawlElement, CrawlResult, is_generic_error, is_relative_time
from framework.crawler.screen_union import ScreenAnalysis, analyze
from framework.crawler.to_codegen import (
    _ASSERTABLE_SCORE,
    Chrome,
    _assertable,
    _chrome,
    _contains,
    _is_build_badge,
    _is_universal_chrome,
    _looks_like_data,
    _looks_verbose,
    _own,
    _owned,
    _root_title,
    _screen_root,
    _screen_title,
    _shares_resource_id,
    ios_scope,
    persistent_chrome,
    proven,
    selector_for,
)

# Page stems a renderer already uses for its own classes (BasePage / base_page).
_RESERVED_STEMS = {"Base"}

# The IR cases whose taps are what they test — a tap that opens a screen, a journey — by the
# names to_codegen._navigation_cases and graph.multi_step_cases give them.
_ARRIVAL_CASES = ("tapping_", "navigate_to_", "journey")

# classify() types a user taps (inputs are typed into instead).
_TAP_TYPES = {"button", "checkbox", "switch", "radio"}


@dataclass
class ElementDef:
    """One located element on a page."""

    key: str  # snake_case, unique within the page — the stem of its method names
    selector: Selector  # ranked: primary + self-healing fallbacks
    role: str  # "tap" | "input" | "text"
    label: str = ""  # the crawl label, for distinctiveness checks
    navigates_to: Optional[str] = None  # page name a tap on it opens (from the crawl)
    # Cross-platform kit: the locator on each platform ("android"/"ios") that has the element.
    # Empty in a single-platform model, where ``selector`` is the only one.
    selectors: Dict[str, Selector] = field(default_factory=dict)
    # False for what another screen shows just the same (crawl chrome, the screen beneath, a
    # framework container, Back, a build badge): checking it proves nothing about this page.
    assertable: bool = True
    # The crawled elements this one locates (one, or several sharing its locator): what the
    # coverage report counts as exercised when a test calls it. Bookkeeping only, never rendered.
    sources: List[CrawlElement] = field(default_factory=list, repr=False, compare=False)


@dataclass
class PageDef:
    """One screen as a page object."""

    name: str  # PascalCase stem, unique — the class is ``{name}Page``
    title: str  # human-readable screen title for docs
    elements: List[ElementDef] = field(default_factory=list)
    identity: Optional[str] = None  # element key whose presence proves this page is on screen
    fingerprint: str = ""
    # Queries scenarios actually call ("has"/"lacks"/"text"/"enabled", key) — rendered on
    # demand so pages stay lean instead of growing a getter per label.
    queries: Set[Tuple[str, str]] = field(default_factory=set)
    # Cross-platform kit: the identity element on each platform that has this page.
    identities: Dict[str, Optional[str]] = field(default_factory=dict)
    # The screen's own root id when it names the screen (``markets.root``): the app has the
    # hook, so a page Mobiscout still cannot identify is its limitation, not the app's.
    root_id: str = ""

    @property
    def class_name(self) -> str:
        """The page class name (``LoginPage``)."""
        return f"{self.name}Page"

    def element(self, key: str) -> ElementDef:
        """The element with this key."""
        return next(e for e in self.elements if e.key == key)


@dataclass
class Call:
    """One step of a scenario, as a call on a page."""

    page: str  # PageDef.name
    op: str  # tap | enter | back | is_displayed | has | lacks | text_is | is_enabled | app_running
    element: Optional[str] = None
    value: Optional[str] = None


@dataclass
class Scenario:
    """One test, as a sequence of page calls."""

    name: str  # snake_case, unique
    description: str
    calls: List[Call]
    group: str  # the page this scenario is about — its test module
    # Set for a defect the crawl found (its evidence): the test reproduces the bug and fails
    # until it is fixed. Renderers mark it (a "defect" marker/tag/group) so a team can run or
    # exclude known defects deliberately.
    defect: Optional[str] = None
    # Set when the scenario could NOT be built (why): it is rendered as a skipped test with
    # this reason — never silently dropped — and listed in the kit's generation report.
    skip: Optional[str] = None
    # Cross-platform kit: the platforms it runs on, when not all of them (Back is Android-only).
    platforms: Optional[List[str]] = None
    # True when the taps that reach its screen are what it tests ("Tapping X opens Y", a
    # journey): a BDD renderer must show them, never fold them into "Given I am on Y".
    arrival: bool = False

    @property
    def title(self) -> str:
        """The description's first sentence — what a test NAME carries (a defect's second
        sentence, the evidence, stays in its docstring)."""
        return self.description.split(". ", 1)[0].rstrip(".")


@dataclass
class PlatformApp:
    """The app under test on one platform of a cross-platform kit."""

    app_id: str  # Android package / iOS bundle id
    app_activity: Optional[str] = None
    launch_args: List[str] = field(default_factory=list)


@dataclass
class FrameworkModel:
    """Everything a renderer needs to write a Page-Object framework."""

    app_package: str
    app_activity: Optional[str]
    platform: Platform
    launch_args: List[str]
    pages: List[PageDef]
    scenarios: List[Scenario]
    skipped: List[Scenario] = field(default_factory=list)  # could not be built; each carries .skip
    # Cross-platform kit: the app on each platform ("android"/"ios"), in run order. Empty in a
    # single-platform model (``platform``/``app_package``/... describe its one app).
    apps: Dict[str, "PlatformApp"] = field(default_factory=dict)

    def page(self, name: str) -> PageDef:
        """The page with this name."""
        return next(p for p in self.pages if p.name == name)

    @property
    def app_name(self) -> str:
        """How the kit names the app under test — both ids in a cross-platform kit."""
        if self.apps:
            return " / ".join(f"{app.app_id} ({platform})" for platform, app in self.apps.items())
        return self.app_package


def repeated(value: Optional[str]) -> Optional[Tuple[str, int]]:
    """(char, count) when ``value`` is one character repeated at length (too-long input), so
    a renderer writes ``"x" * 300`` / ``"x".repeat(300)`` instead of a 300-char literal."""
    if value and len(value) >= 40 and len(set(value)) == 1:
        return value[0], len(value)
    return None


def _sentence(text: str) -> str:
    """A description as a sentence — capitalised, ending in a full stop — so generated
    docstrings / Javadoc read like prose, not fragments."""
    text = " ".join((text or "").split())
    if not text:
        return text
    text = text[0].upper() + text[1:]
    return text if text[-1] in ".!?" else f"{text}."


def _sel_key(selector: Selector) -> Tuple[str, str]:
    """Links a model step to a page element: both come from ``selector_for`` on the same
    crawl elements, so the primary locator's (strategy, value) matches on both sides."""
    return (selector.strategy.value, selector.value)


def _label(e: CrawlElement, platform: str = "android", owned: Sequence[CrawlElement] = ()) -> str:
    """The element's crawl label (content-desc, text or id). On iOS the accessibility label,
    else the identifier — also when the label is a value and the identifier is the element's
    own on the screen (``owned``): the bell labelled by its badge's "3", but not a keypad's
    "1".."0", whose keys share one identifier. The XCUI ``value`` (``text``) is the element's
    state — a switch's "0"/"1", a field's input — and names only an unlabelled field, by a
    placeholder that is no value ("Email", not "2000"), as an EditText's text does on Android.
    The label leads, as the visible text does on Android, so a cross-platform kit pairs the
    two platforms' elements by one name."""
    if platform == "ios":
        label, ident, value = e.content_desc.strip(), e.resource_id.strip(), e.text.strip()
        if label and not (ident and _looks_like_data(label) and not _shares_resource_id(e, list(owned))):
            return label
        if not label and value and _role(e) == "input" and not _looks_like_data(value):
            return value
        return ident or label
    return (e.content_desc or e.text or e.resource_id or "").strip()


def _element_key(e: CrawlElement, platform: str = "android", owned: Sequence[CrawlElement] = ()) -> str:
    """A readable, valid identifier stem for an element's methods (``sign_in`` ->
    ``tap_sign_in``). A paragraph is never a name — it becomes ``description`` — and nor is a
    displayed value (an amount, a count, an emoji): a value that has an id is named by it. A
    control's label still names it — keypad keys sharing one id are ``e_1``..``e_0``. On iOS
    it is named as :func:`_label` reads it — never by its XCUI ``value`` (a switch's "0", a
    field's "2000") but an unlabelled field's placeholder."""
    rid = e.resource_id.split("/")[-1] if e.resource_id else ""
    if platform == "ios":
        raw = _label(e, platform, owned) or e.class_name.strip()
    else:
        raw = (e.content_desc or e.text or rid or e.class_name.split(".")[-1] or "").strip()
    if rid and raw != rid and not e.clickable and _looks_like_data(raw):
        raw = rid  # an amount or count names nothing: "home.totalBalance", not "e_17_379_28"
    if _looks_verbose(raw):
        raw = rid or ("description" if not e.clickable else e.class_name.split(".")[-1])
    name = re.sub(r"_+", "_", re.sub(r"[^0-9a-zA-Z_]", "_", snake(raw))).strip("_")[:30].strip("_")
    if not name:
        name = "element"
    if name[0].isdigit():
        name = f"e_{name}"
    if keyword.iskeyword(name):
        name = f"{name}_"
    return name


def _role(e: CrawlElement) -> str:
    """How a test uses the element: ``tap``, ``input`` or ``text``."""
    from framework.crawler.classify import classify

    kind = classify(e)[0]
    if kind == "input":
        return "input"
    if kind in _TAP_TYPES or e.clickable:
        return "tap"
    return "text"


def _pascal_ident(text: str) -> str:
    """A PascalCase identifier from free text (letters/digits only)."""
    return re.sub(r"[^0-9a-zA-Z]", "", pascal(text.strip()))[:40]


def _page_stem(index: int, owned: List[CrawlElement], chrome: Chrome = frozenset()) -> Tuple[str, str]:
    """(class stem, human title) from the title the screen's tests are named after
    (:func:`_screen_title`) — not its first text, which is often a description paragraph,
    nor ``chrome`` most screens share (an app-bar title names none of them). Failing that, a
    control-only screen is named after a clickable's label — never what every screen shows
    (:func:`_is_universal_chrome`: a Back, a build badge); failing everything, ``Screen{N}``."""
    own = _own(owned, chrome)
    titles = [_screen_title(owned, chrome)]
    for e in owned:
        label = (e.label or "").strip()
        if e.clickable and label and not _looks_verbose(label) and own(e) and not _is_universal_chrome(e):
            titles.append(label)
    for title in filter(None, titles):  # pascal("") is a placeholder name, not a title
        stem = _pascal_ident(title)
        if stem and not stem[0].isdigit():
            return stem, title
    return f"Screen{index}", f"Screen {index}"


def _page_names(
    result: CrawlResult, app_package: str, chrome: Chrome, analysis: Optional[ScreenAnalysis] = None
) -> Dict[str, Tuple[str, str, str]]:
    """Per screen: (class stem, title, name). The stem is unique — two screens titled the same
    are AccountPage / Account5Page, the number being the second one's place in the crawl,
    re-checked since a numbered stem can itself be taken ("Step 3", "Step", "Step" -> Step3,
    Step, Step4); the name is the title numbered the same way ("Account 5"), which the
    reports use, so a screen reads the same in them as in its page class. States of one logical
    screen (:func:`screen_union.analyze`: a segment picked, a toggle flipped) are one page, named
    after the first of them the crawl recorded. The reports list each state apart (their graph and
    coverage are per state), so the others are named as states of that page: "Markets (state 2)"."""
    analysis = analysis or analyze(result, app_package)
    order = list(result.screens)
    names: Dict[str, Tuple[str, str, str]] = {}
    stems: List[str] = []
    for group in analysis.groups:
        head = group.members[0]
        i = order.index(head) + 1
        stem, title = _page_stem(i, _owned(result.screens[head], app_package), chrome)
        if stem in _RESERVED_STEMS:  # a screen titled "Base" must not shadow BasePage
            stem = f"{stem}Screen"
        candidate, n = stem, i
        while candidate in stems:
            candidate, n = f"{stem}{n}", n + 1
        stems.append(candidate)
        name = title if candidate == stem else f"{title} {candidate[len(stem):]}"
        names.update({fp: (candidate, title, name) for fp in group.members[:1]})
        names.update({fp: (candidate, title, f"{name} (state {k})") for k, fp in enumerate(group.members[1:], 2)})
    return {fp: names[fp] for fp in order}


def screen_names(result: CrawlResult, app_package: str) -> Dict[str, str]:
    """Each screen's name in the kit's reports (fingerprint -> name): the title its page class is
    named after (HomePage -> "Home"), "Screen N" only when nothing on it names it."""
    return {
        fp: name for fp, (_stem, _title, name) in _page_names(result, app_package, _chrome(result, app_package)).items()
    }


def _located_by_value(el: ElementDef) -> bool:
    """Whether an element is found by a value it shows: a time relative to now ("Updated Just
    Now", which reads "Updated 11 minutes ago" on the next run), or a count or an amount that is
    its whole locator (a badge's "3"). Such a locator proves no page. A keypad key located by its
    id and its "5" is found by its name."""
    return is_relative_time(el.label) or (el.selector.value == el.label and _looks_like_data(el.label))


def _data_items(owned: List[CrawlElement]) -> Set[int]:
    """The ``id()`` of every element that is a list's data item or inside one: a row (another
    element of its class spans the same columns at the same height, above or below it) that shows
    a value — an amount, a date, a count, a time (a text with a digit that :func:`_looks_like_data`,
    or a relative time). A transaction, a holding, a feed item: the next run lists others, so none
    proves its page. A menu's rows show names ("Downloads", "Settings"), and still can."""

    def value(e: CrawlElement) -> bool:
        return any(
            (text := t.strip())
            and (is_relative_time(text) or (_looks_like_data(text) and any(c.isdigit() for c in text)))
            for t in (e.text, e.content_desc)
        )

    rows = [
        e
        for e in owned
        if any(
            o is not e
            and o.class_name == e.class_name
            and (o.bounds[0], o.bounds[2]) == (e.bounds[0], e.bounds[2])
            and o.bounds[3] - o.bounds[1] == e.bounds[3] - e.bounds[1]
            and o.bounds[1] != e.bounds[1]
            for o in owned
        )
    ]
    data = [r for r in rows if value(r) or any(_contains(r, e) and value(e) for e in owned)]
    return {id(e) for e in owned if any(e is r or _contains(r, e) for r in data)}


def _build_pages(result: CrawlResult, app_package: str) -> Tuple[List[PageDef], Dict[str, PageDef]]:
    """One PageDef per logical screen with locatable elements, plus a fingerprint -> page map. The
    states of one screen (:func:`screen_union.analyze`) make one page holding the locators of all
    of them: Markets on Watchlist and on Stocks is MarketsPage, with both lists' rows."""
    pages: List[PageDef] = []
    by_fp: Dict[str, PageDef] = {}
    chrome = _chrome(result, app_package)  # what most screens share names none of them
    # Grouped with analyze's own chrome (read in a fixed order), so the pages do not depend on
    # the order the crawl met its screens in, and are the groups its tests pin.
    analysis = analyze(result, app_package)
    names = _page_names(result, app_package, chrome, analysis)
    persistent = persistent_chrome(result, app_package, chrome)
    # Per page: the states each of its elements was found on, so its identity is one every state shows.
    found_on: Dict[int, Set[str]] = {}
    members: Dict[str, List[str]] = {}
    data: Set[int] = set()  # the crawled elements that are a list's data items (:func:`_data_items`)
    for group in analysis.groups:
        elements: List[ElementDef] = []
        by_locator: Dict[Tuple[str, str], ElementDef] = {}
        taken: Set[str] = set()
        for fp in group.members:
            screen = result.screens[fp]
            owned = _owned(screen, app_package)
            assertable = _assertable(owned, chrome)
            data |= _data_items(owned)
            for e in owned:
                sel = selector_for(e, owned, screen.platform)
                if sel is None:
                    continue
                # A build badge is decoration, not a control: no tap method of its own unless a
                # recorded tap on it opens a page (its ``navigates_to`` still renders one).
                role = "text" if _is_build_badge(e) else _role(e)
                # A check proves only what its locator finds alone and finds on no chrome.
                proved = proven(sel, e, owned, screen.platform, persistent) if assertable(e) else None
                checks = proved is not None
                sel = proved if proved is not None else sel
                same = by_locator.get(_sel_key(sel))
                if same is not None:
                    # One locator is one element of the page, whatever else it found (a wrapper and
                    # its label, a heading and its nav bar, the same control in another state): a
                    # second name for it is noise.
                    same.role = "tap" if "tap" in (same.role, role) else same.role
                    same.assertable = same.assertable and checks
                    same.sources.append(e)
                    found_on[id(same)].add(fp)
                    continue
                # Two elements sharing a label (a header and the button under it) must BOTH stay
                # drivable — dropping one silently deletes every step that targets it. Unique in
                # the PascalCase the JVM/JS/C# methods use too: "tier_2" and "tier2" are both Tier2.
                base, label = _element_key(e, screen.platform, owned), _label(e, screen.platform, owned)
                scope = ios_scope(e, owned) if sel.value.endswith(f"]//XCUIElementType{e.class_name}") else None
                if scope is not None:  # located through its Toggle (an inner switch): named after it too
                    base = f"{_element_key(scope, 'ios', owned)}_{snake(e.class_name)}"
                    label = f"{_label(scope, 'ios', owned)} {e.class_name.lower()}"
                key, n = base, 2
                while pascal(key) in taken:
                    key, n = f"{base}_{n}", n + 1
                taken.add(pascal(key))
                elements.append(
                    ElementDef(key=key, selector=sel, role=role, label=label, assertable=checks, sources=[e])
                )
                by_locator[_sel_key(sel)] = elements[-1]
                found_on[id(elements[-1])] = {fp}
        if not elements:
            continue
        head = group.members[0]
        owned = _owned(result.screens[head], app_package)
        stem, title, _name = names[head]
        root = _screen_root(owned, chrome)
        root_id = root.resource_id if root is not None and _root_title(owned, chrome) else ""
        page = PageDef(name=stem, title=title, elements=elements, fingerprint=head, root_id=root_id)
        pages.append(page)
        members[page.name] = group.members
        by_fp.update({fp: page for fp in group.members})

    # Identity: an element whose locator resolves on this page and on no other the crawl saw
    # (never shared chrome such as a logo or app bar, which is on screen before a tap too —
    # asserting it passes even when the tap navigated nowhere). Chosen by LOCATOR, not label:
    # a unique title located by a toolbar id every screen reuses is found on the next screen
    # just as well. Its fallbacks that resolve elsewhere are dropped, so self-healing cannot
    # bind it to a look-alike on another screen — the guarantee graph._non_advance_anchor
    # gives a "the form did not advance" check. Prefer the page title; never rest on a
    # positional/fragile locator, nor on one that also finds a hidden node (a covered screen
    # under a sheet): the driver may return that one, and it is never displayed — selector_for
    # scores such a locator below the assertion bar.
    values = {p.name: {s.value for e in p.elements for s in [e.selector, *e.selector.fallbacks]} for p in pages}
    for page in pages:
        elsewhere: Set[str] = set().union(*(values[p.name] for p in pages if p is not page))
        # Never an error message: it is the bug, and the page must still be recognised once
        # the bug is fixed and the message is gone.
        # Nor one found by a value it shows (:func:`_located_by_value`), nor a list's data item
        # (:func:`_data_items`: transaction t01 is gone once the account has newer ones). And it is
        # on every state of the page: the "Frozen" badge proves the Card page only while the card
        # is frozen.
        distinctive = [
            e
            for e in page.elements
            if e.label
            and e.assertable
            and e.selector.value not in elsewhere
            and e.selector.score >= _ASSERTABLE_SCORE
            and not is_generic_error(e.label)
            and not _located_by_value(e)
            and not any(id(source) in data for source in e.sources)
            and found_on[id(e)] == set(members[page.name])
        ]
        titled = [e for e in distinctive if e.label == page.title]
        pool = titled or distinctive
        page.identity = pool[0].key if pool else None
        if pool:
            sel = pool[0].selector
            pool[0].selector = replace(sel, fallbacks=[f for f in sel.fallbacks if f.value not in elsewhere])
    return pages, by_fp


def _defect_edges(result: CrawlResult) -> List[Tuple[str, CrawlElement, str]]:
    """The taps (src, element, dst) that landed on a generic error screen — the bug, not a
    destination: once it is fixed, the tap goes somewhere else."""
    return [(f.src, f.element, f.dst) for f in result.findings if f.kind == "error_screen" and f.dst]


def _defect_screens(result: CrawlResult) -> Set[str]:
    """Fingerprints only a defect tap reaches. A fingerprint ignores text, so an ordinary page
    whose label once read "Something went wrong" shares it with that error state: the launch
    screen, and any screen another tap enters, is a page of the app, not the bug."""
    defect_edges = _defect_edges(result)
    entry = next(iter(result.screens), None)
    entered = {t[2] for t in result.transitions if t[0] != t[2] and tuple(t) not in defect_edges}
    return {dst for _, _, dst in defect_edges} - entered - {entry}


def _wire_navigation(result: CrawlResult, app_package: str, by_fp: Dict[str, PageDef]) -> None:
    """Record, per tappable element, the page its tap opens — so ``tap_x()`` can return the
    next page object, the way a hand-written POM chains pages. Only real taps: a ``probe``
    (a form submitted invalid to reach its error state) and a ``gate`` (the synthetic auth
    crossing) are not what tapping the control does, and the tap that hit a defect's error
    screen is the bug (its ``defect`` test), not navigation."""
    defect_edges = _defect_edges(result)
    for transition in result.transitions:
        if getattr(transition, "kind", "tap") != "tap" or tuple(transition) in defect_edges:
            continue
        tapped = _tapped(result, app_package, by_fp, transition)
        if tapped is None:
            continue
        el = next((e for e in tapped[1] if e.navigates_to is None), None)
        if el is not None:
            el.navigates_to = tapped[2].name


def _tapped(
    result: CrawlResult, app_package: str, by_fp: Dict[str, PageDef], transition: Any
) -> Optional[Tuple[PageDef, List[ElementDef], PageDef]]:
    """The page a tap happened on, its elements the tap's locator finds and the page it opened —
    None for a tap that stays on its page or touches no element of it."""
    from_fp, element, to_fp = transition
    src, dst = by_fp.get(from_fp), by_fp.get(to_fp)
    if src is None or dst is None or src is dst:
        return None
    screen = result.screens[from_fp]
    sel = selector_for(element, _owned(screen, app_package), screen.platform)
    if sel is None:
        return None
    els = [e for e in src.elements if _sel_key(e.selector) == _sel_key(sel)]
    return (src, els, dst) if els else None


def _defect_taps(result: CrawlResult, app_package: str, by_fp: Dict[str, PageDef]) -> Dict[Tuple[str, str], str]:
    """(page, element) -> the defect's error page that tap opened. Not navigation (see
    :func:`_wire_navigation`), but a test taking it is on that error page, not still where it tapped."""
    out: Dict[Tuple[str, str], str] = {}
    for edge in _defect_edges(result):
        tapped = _tapped(result, app_package, by_fp, edge)
        if tapped is not None:
            out.setdefault((tapped[0].name, tapped[1][0].key), tapped[2].name)
    return out


def _navigation_scenarios(pages: List[PageDef], skipped: List[Scenario], launch: List[CrawlElement]) -> List[Scenario]:
    """From the entry page: tap each control that opens another page and prove arrival
    by that page's identity — a test with teeth (a tap that goes nowhere fails it). One
    that cannot be proven goes to ``skipped`` with the reason.

    Only a control the app shows on launch (``launch``: the entry's first recorded state): one
    found only on another state of the entry page — "Enter the app" on an onboarding's third
    page — is not on screen when a test starts, and tapping it there would fail."""
    if not pages:
        return []
    entry = pages[0]
    shown = {id(e) for e in launch}
    out: List[Scenario] = []
    seen: Set[str] = set()
    for el in entry.elements:
        if el.navigates_to is None or el.key in seen or not any(id(s) in shown for s in el.sources):
            continue
        dst = next(p for p in pages if p.name == el.navigates_to)
        seen.add(el.key)
        sc = Scenario(
            name=f"{el.key}_opens_{snake(dst.name)}",
            description=f"On {entry.title}, tapping {el.label or el.key} opens {dst.title}.",
            calls=[Call(entry.name, "tap", el.key), Call(dst.name, "is_displayed")],
            group=dst.name,
            arrival=True,
        )
        if dst.identity is None:
            sc.calls, sc.skip = [], _unprovable(dst, entry)
            skipped.append(sc)
            continue
        out.append(sc)
    return out


def _unprovable(page: PageDef, entry: PageDef) -> str:
    """Why a test cannot prove it reached ``page``, which has no identity. Advice to add an id
    only when the screen lacks one: with its own root id the app already has the hook, and the
    gap is Mobiscout's. A root it shares with the entry is the entry's, still in the tree
    beneath a sheet or overlay — not its own."""
    own_root = page.root_id if page.root_id != entry.root_id else ""
    if own_root:
        return (
            f"The {page.title} screen already has its own root id `{own_root}`, but Mobiscout found nothing "
            "on it that tells it apart from the other screens it mapped, so it cannot prove the tap arrived "
            "there. This is a Mobiscout limitation, not a missing id in the app."
        )
    return (
        f"Nothing on the {page.title} screen is distinctive enough to prove the tap arrived there; "
        "give the screen an accessibility id or a unique title."
    )


def _unbuilt(missing: str, unproven: Optional[PageDef], entry: PageDef) -> str:
    """Why a flow case was not built: a page it must check has no identity (``unproven``), a
    control it acts on has no locator (``missing``), or nothing it reaches can be checked."""
    if unproven is not None:
        return _unprovable(unproven, entry)
    if missing:
        return (
            f"'{missing}' has no stable locator on any screen the crawl mapped, so the steps after it "
            "cannot be driven; give it an accessibility id."
        )
    return "Nothing it reaches is stable enough to check, so it would pass without testing anything."


def _flow_scenarios(
    cases: List[TestCase],
    pages: List[PageDef],
    skipped: Optional[List[Scenario]] = None,
    defect_taps: Optional[Dict[Tuple[str, str], str]] = None,
) -> List[Scenario]:
    """The IR's behavioural cases (screen state, journeys, form filling, negative input)
    as page calls. The current page is tracked through the steps, so an element that
    appears on several pages (a Back button) is resolved on the page actually on screen.

    A case is never emitted broken: an interaction with no page element means its later
    assertions would check a screen the test never reached; a case left with no assertion
    would pass unconditionally under a name claiming it verified something. Such a case goes
    to ``skipped`` with the reason instead.

    Nor does a case pass on the wrong screen: the first check after the test moves to another
    page is that page's identity (:func:`_build_pages`), added when the case checks something
    else there, and a case that must check a page with no identity is skipped. Actions after the
    last check are dropped — nothing verifies them. A tap in ``defect_taps`` (see
    :func:`_defect_taps`) moves the test to the defect's error page."""
    if not pages:
        return []
    entry = pages[0]
    by_name = {p.name: p for p in pages}
    on_pages: Dict[Tuple[str, str], List[PageDef]] = {}
    for p in pages:
        for e in p.elements:
            on_pages.setdefault(_sel_key(e.selector), []).append(p)

    out: List[Scenario] = []
    for case in cases:
        current = entry
        history: List[PageDef] = []  # pages a navigating tap left, for Back to return to
        last_asserted: Optional[PageDef] = None
        acted = entry  # the page the last tap/entry happened on
        proven: Optional[PageDef] = entry  # the page a check proved on screen since the last move
        calls: List[Call] = []
        ok, asserted = True, False
        missing, unproven = "", None
        for step in case.steps:
            if step.action is ActionType.LAUNCH:
                current, history, proven = entry, [], entry
                continue
            if step.action is ActionType.BACK:
                calls.append(Call(current.name, "back"))
                current, proven = (history.pop() if history else entry), None
                continue
            if step.assertion is AssertionType.APP_RUNNING:
                # About the screen that was acted on (a form that got too-long input), not
                # wherever its submit would lead.
                asserted, last_asserted = True, acted
                calls.append(Call(acted.name, "app_running"))
                continue
            if step.selector is None:
                continue  # waits / back / swipe: the page layer covers settling
            candidates = on_pages.get(_sel_key(step.selector), [])
            if not candidates:
                if step.action in (ActionType.TAP, ActionType.TYPE):
                    ok, missing = False, step.selector.description or step.selector.value
                    break
                continue
            page = current if current in candidates else candidates[0]
            el = next(e for e in page.elements if _sel_key(e.selector) == _sel_key(step.selector))
            if step.action in (ActionType.TAP, ActionType.TYPE):
                acted = page
            if step.action is ActionType.TAP:
                calls.append(Call(page.name, "tap", el.key))
                current = by_name.get(el.navigates_to or (defect_taps or {}).get((page.name, el.key), ""), page)
                if current is not page:
                    history.append(page)
                    proven = None
            elif step.action is ActionType.TYPE:
                calls.append(Call(page.name, "enter", el.key, step.text or ""))
                current = page
            elif step.action is ActionType.ASSERT:
                call = _assert_call(page, el, step)
                if call is None:
                    continue
                checks = _on_proven_page(page, proven, call)
                if checks is None:
                    ok, unproven = False, page
                    break
                asserted = True
                current = last_asserted = proven = page
                calls.extend(checks)
        if not ok or not asserted:
            if skipped is not None:
                reason = _unbuilt(missing, unproven, entry)
                group = (unproven or current).name
                skipped.append(
                    Scenario(snake(case.name) or "scenario", _sentence(case.description or case.name), [], group)
                )
                skipped[-1].skip = reason
            continue
        calls = _still_here(_checks_once(_through_last_check(calls)), by_name)
        out.append(
            Scenario(
                name=snake(case.name) or "scenario",
                description=_sentence(case.description or case.name),
                calls=calls,
                group=(last_asserted or current).name,
                arrival=case.name.startswith(_ARRIVAL_CASES),
            )
        )
    return out


def _on_proven_page(page: PageDef, proven: Optional[PageDef], call: Call) -> Optional[List[Call]]:
    """``call`` preceded by ``page``'s identity check when the test moved since ``page`` was last
    proven on screen — so it cannot pass on another screen showing the same thing. None when
    ``page`` has no identity to prove it by. "The error is gone" (a defect's check) holds
    wherever the fixed tap leads, so it needs no proof."""
    if page is proven or call.op in ("is_displayed", "lacks"):
        return [call]
    if page.identity is None:
        return None
    return [Call(page.name, "is_displayed"), call]


def _assert_call(page: PageDef, el: ElementDef, step: Step) -> Optional[Call]:
    """An ASSERT step as the page call that checks it — None when it cannot be checked soundly.

    A step whose locator the graph stripped of fallbacks (the non-advance / back anchor: unique
    to its screen) claims "THIS screen is on display". The page element's self-healing chain
    would weaken that into "something like it is on display", which the next screen can
    satisfy — so it is proven by the page's identity (unique by locator, see _build_pages),
    or not at all."""
    if not el.assertable:
        return None  # another screen shows it just the same: it proves nothing here
    if step.assertion is AssertionType.NOT_VISIBLE:
        return Call(page.name, "lacks", el.key)
    if step.assertion is AssertionType.TEXT_EQUALS and step.expected is not None:
        return Call(page.name, "text_is", el.key, step.expected)
    if step.assertion is AssertionType.ENABLED:
        return Call(page.name, "is_enabled", el.key)
    exact = step.selector is not None and not step.selector.fallbacks and bool(el.selector.fallbacks)
    if el.key == page.identity or (exact and page.identity is not None):
        return Call(page.name, "is_displayed")
    if exact:
        return None
    return Call(page.name, "has", el.key)


_ACTIONS = {"tap", "enter", "back"}


def _through_last_check(calls: List[Call]) -> List[Call]:
    """``calls`` up to the last check: an action after it is never verified."""
    last = max((i for i, c in enumerate(calls) if c.op not in _ACTIONS), default=len(calls) - 1)
    return calls[: last + 1]


def _checks_once(calls: List[Call]) -> List[Call]:
    """``calls`` without a check repeated before anything acts again (the identity check
    proving arrival, then the same check from the case)."""
    out: List[Call] = []
    since: List[Call] = []  # checks made since the last action
    for c in calls:
        if c.op in _ACTIONS:
            since = []
        elif c in since:
            continue
        else:
            since.append(c)
        out.append(c)
    return out


def _still_here(calls: List[Call], by_name: Dict[str, PageDef]) -> List[Call]:
    """ "The control I just tapped is still shown" means "the tap did not leave this screen"
    (a rejected form) — so prove it by the page's identity. The control itself proves
    nothing: the next screen of a wizard has an identical Continue, so the check would pass
    even when the app accepted invalid input and moved on."""
    out: List[Call] = []
    for i, c in enumerate(calls):
        prev = calls[i - 1] if i else None
        stays = prev is not None and prev.op == "tap" and (prev.page, prev.element) == (c.page, c.element)
        if c.op == "has" and stays and by_name[c.page].identity is not None:
            out.append(Call(c.page, "is_displayed"))
        else:
            out.append(c)
    return out


def build_framework_model(result: CrawlResult, model: TestModel, app_package: str) -> FrameworkModel:
    """A crawl + its test model -> the language-agnostic Page-Object framework model."""
    pages, by_fp = _build_pages(result, app_package)
    _wire_navigation(result, app_package, by_fp)
    defect_taps = _defect_taps(result, app_package, by_fp)

    unique: List[Tuple[Scenario, tuple]] = []
    seen_sigs: Set[tuple] = set()
    from framework.crawler.graph import defect_cases, robustness_form_cases  # lazy: graph imports the crawler

    # The app must survive too-long input and special characters (whatever it does with them).
    skipped: List[Scenario] = []
    robustness = _flow_scenarios(robustness_form_cases(result, app_package), pages, skipped, defect_taps)
    defects: List[Scenario] = []
    for case, evidence in defect_cases(result, app_package):
        for sc in _flow_scenarios([case], pages, skipped, defect_taps):
            sc.defect = evidence
            defects.append(sc)
    launch = result.screens[pages[0].fingerprint].elements if pages else []
    navigation = _navigation_scenarios(pages, skipped, launch)
    # Only a defect test may visit a defect's error screen: any other test there asserts the bug.
    defect_pages = {by_fp[fp].name for fp in _defect_screens(result) if fp in by_fp}
    for sc in navigation + _flow_scenarios(model.cases, pages, skipped, defect_taps) + robustness + defects:
        if sc.defect is None and any(c.page in defect_pages for c in sc.calls):
            sc.calls, sc.skip = [], (
                "It visits the error screen of a recorded defect, so it would pass only while the bug is there; "
                "the defect's own test covers that screen."
            )
            skipped.append(sc)
            continue
        sig = tuple((c.page, c.op, c.element, c.value) for c in sc.calls)
        if sig in seen_sigs:  # the same test reached two ways — keep one
            continue
        seen_sigs.add(sig)
        unique.append((sc, sig))

    # A scenario whose steps are a strict prefix of another's adds no coverage — the longer
    # one performs and checks all of it first — only run time. Drop it: a fast suite
    # doesn't repeat itself.
    scenarios: List[Scenario] = []
    used_names: Set[str] = set()
    for sc, sig in unique:
        if any(len(other) > len(sig) and other[: len(sig)] == sig for _, other in unique):
            continue
        name, n = sc.name, 2
        while name in used_names:
            name, n = f"{sc.name}_{n}", n + 1
        used_names.add(name)
        sc.name = name
        scenarios.append(sc)

    # Pages grow query methods only for what a scenario actually calls.
    kinds = {"has": "has", "lacks": "lacks", "text_is": "text", "is_enabled": "enabled"}
    by_name = {p.name: p for p in pages}
    for sc in scenarios:
        for c in sc.calls:
            if c.op in kinds and c.element is not None:
                by_name[c.page].queries.add((kinds[c.op], c.element))

    return FrameworkModel(
        app_package=app_package,
        app_activity=model.app_activity,
        platform=model.platform,
        launch_args=list(model.launch_args or []),
        pages=pages,
        scenarios=scenarios,
        skipped=_unique_names(skipped, used_names),
    )


def _unique_names(skipped: List[Scenario], taken: Set[str]) -> List[Scenario]:
    """The skipped scenarios, one per name, renamed clear of the built ones."""
    out: List[Scenario] = []
    for sc in skipped:
        if any(o.name == sc.name and o.skip == sc.skip for o in out):
            continue
        name, n = sc.name, 2
        while name in taken:
            name, n = f"{sc.name}_{n}", n + 1
        taken.add(name)
        sc.name = name
        out.append(sc)
    return out
