"""
Language-agnostic test-framework model — the shape every Page-Object renderer shares.

A crawl becomes what a senior automation engineer would hand-write:

* **pages** — one per screen: private ranked locators, intention methods
  (``tap_sign_in()`` returning the page it opens, ``enter_email(value)`` returning
  itself), queries only where a test needs them, and an *identity* element that proves
  the page is on screen (distinctive to that page, never shared chrome like a logo). A
  list's data items (transactions, tickers, feed rows) are ONE collection locator with item
  accessors (``tap_markets_asset(2)``), never a locator per row named after its data;
* **scenarios** — tests expressed as calls on those pages, not raw locators, grouped by
  the screen they are about.

Each language renderer (Python today; Java/Kotlin/JS/C# next) turns this into its own
idiomatic layout: a BasePage with the shared plumbing, one page class per screen, a
driver fixture/base test, and test modules that read like intent.
"""

from __future__ import annotations

import keyword
import re
from collections import Counter, deque
from dataclasses import dataclass, field, replace
from typing import AbstractSet, Any, Callable, Dict, FrozenSet, Iterator, List, Optional, Sequence, Set, Tuple

from framework.codegen.emitters._naming import TAB_BAR_ID as _TAB_BAR_ID
from framework.codegen.emitters._naming import id_words, pascal, screen_name, snake
from framework.codegen.ir import (
    ActionType,
    AssertionType,
    Platform,
    Selector,
    SelectorStrategy,
    Step,
    TestCase,
    TestModel,
)
from framework.crawler.locator_check import resolve, resolves_to
from framework.crawler.models import (
    GESTURE_KINDS,
    CrawlElement,
    CrawlResult,
    CrawlScreen,
    is_generic_error,
    is_relative_time,
)
from framework.crawler.parse import _fingerprint, is_busy
from framework.crawler.screen_union import ScreenAnalysis, analyze
from framework.crawler.to_codegen import (
    _ASSERTABLE_SCORE,
    _BAR_CLASSES,
    Chrome,
    Owned,
    _assertable,
    _chrome,
    _has_data_digits,
    _contains,
    _is_build_badge,
    _is_universal_chrome,
    _looks_like_data,
    _looks_verbose,
    _owned,
    _root_title,
    _screen_root,
    _screen_title,
    heading_title,
    _shares_resource_id,
    _slug,
    _xpath_literal,
    ios_scope,
    persistent_chrome,
    proven,
    selector_for,
    shows_adjusted_value,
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
    # True for a list's data items (see :func:`_collections`): ``selector`` finds every item, and
    # a tap names the item by its index (``Call.value``). Never a page's identity.
    collection: bool = False
    # A collection: the page a tap on each item index the crawl recorded opened, and the state
    # (fingerprint) it tapped that item on — the same index lists another record in another state.
    targets: Dict[int, str] = field(default_factory=dict)
    target_states: Dict[int, str] = field(default_factory=dict, repr=False, compare=False)
    # A collection: the ``id()`` of each crawled element it stands for -> the index of the item it
    # is, or is in — what a call on item N (or a check that the list shows its first) exercises.
    indexes: Dict[int, int] = field(default_factory=dict, repr=False, compare=False)
    # True for an item of the app's tab bar (:func:`_in_tab_bar`): app-wide navigation, which opens
    # the same page from every page that shows it. Never rendered.
    tab: bool = field(default=False, repr=False, compare=False)
    # True when its locator finds an element on every other page too, and there are at least two
    # (a bottom bar's label the chrome count missed): seeing it proves nothing about this page.
    # With one other page, sharing a control is no sign of app-wide chrome. Never rendered.
    everywhere: bool = field(default=False, repr=False, compare=False)
    # True for an empty state's content (:func:`_in_empty_state`: a "Welcome" panel, "No saved
    # updates"): gone once the account holds data, so no check rests on it. Never rendered.
    transient: bool = field(default=False, repr=False, compare=False)
    # The screen states (fingerprints) the crawl recorded a tap on it landing on — another page's,
    # or another state of its own page (a segment picked): which states a test that taps it reaches,
    # for the coverage report. Never rendered.
    enters: Set[str] = field(default_factory=set, repr=False, compare=False)
    # The states (fingerprints) of its page the crawl found it on: one some states lack (the
    # "Recent searches" heading, there only once something was searched) is checked only by a
    # test that put the page in such a state itself (see :func:`_assert_call`). Never rendered.
    states: Set[str] = field(default_factory=set, repr=False, compare=False)
    # True when the crawl saw a tap on it keep the app on this page (a segment picked, a toggle
    # flipped, a form refused), or it is the tab of this very page: ``tap_x()`` returns the page
    # itself. A control with no target and no such record returns no page — where it leads is not
    # known, and returning this page would claim the tap stays here (see :func:`_wire_navigation`).
    stays: bool = False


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
    # The locator (strategy, value) of each crawled element inside a list -> (the collection's
    # key, the index of its item — None when the locator is on several items: rows sharing it, or
    # one row at another place in another state), and of one whose crawl locator was not unique ->
    # (the key of the element now located apart, None): how a crawl step on it is resolved, when
    # the step does not say which element it was. Never rendered.
    aliases: Dict[Tuple[str, str], Tuple[str, Optional[int]]] = field(default_factory=dict, repr=False, compare=False)
    # Each crawled element in a list (:func:`_node`) -> (the collection's key, its item's index):
    # which item a crawled tap was on. Never rendered.
    items: Dict[tuple, Tuple[str, Optional[int]]] = field(default_factory=dict, repr=False, compare=False)
    # The screen states (fingerprints) this page holds, ``fingerprint`` first: what the coverage
    # report counts a call on the page against. Never rendered.
    states: List[str] = field(default_factory=list, repr=False, compare=False)

    @property
    def class_name(self) -> str:
        """The page class name (``LoginPage``)."""
        return f"{self.name}Page"

    def element(self, key: str) -> ElementDef:
        """The element with this key."""
        return next(e for e in self.elements if e.key == key)

    def locate(self, sel_key: Tuple[str, str]) -> Optional[Tuple[ElementDef, Optional[int]]]:
        """The element a crawl locator (:func:`_sel_key`) finds on this page, with the index of
        the item when it is in a list's row (see ``aliases``) — None when it finds none."""
        alias = self.aliases.get(sel_key)
        if alias is not None:
            return self.element(alias[0]), alias[1]
        el = next((e for e in self.elements if _sel_key(e.selector) == sel_key), None)
        return (el, None) if el is not None else None

    def item_at(self, node: Optional[CrawlElement]) -> Optional[Tuple[ElementDef, Optional[int]]]:
        """The collection a crawled element (``node``) is an item of, or in, and that item's index
        (None when the crawl saw that element at several indexes) — None when it is in no list."""
        hit = self.items.get(_node(node)) if node is not None else None
        return (self.element(hit[0]), hit[1]) if hit is not None else None


@dataclass
class Call:
    """One step of a scenario, as a call on a page."""

    page: str  # PageDef.name
    op: str  # tap | enter | back | swipe | is_displayed | has | lacks | text_is | is_enabled | app_running
    element: Optional[str] = None
    # what ``enter`` types, what ``text_is`` expects; a collection tap's item index; a swipe's finger direction
    value: Optional[str] = None
    # a swipe's: the screen state the crawl's swipe landed in (the coverage report counts it as reached)
    reaches: Optional[str] = field(default=None, repr=False, compare=False)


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
    # Per platform: the XPath of what shows the app is busy — the platform's spinner class and every
    # loading indicator the crawl recorded (:func:`busy_xpath`). A kit waits it out after a launch and
    # after each action.
    busy: Dict[str, str] = field(default_factory=dict)

    def page(self, name: str) -> PageDef:
        """The page with this name."""
        return next(p for p in self.pages if p.name == name)

    def busy_for(self, platform: str) -> str:
        """The XPath of what shows the app is busy on ``platform`` (see ``busy``)."""
        return self.busy.get(platform) or _SPINNERS[platform]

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


# What shows an app of each platform is busy whatever the app: the platform's spinner.
_SPINNERS = {"android": "//android.widget.ProgressBar", "ios": "//XCUIElementTypeActivityIndicator"}


def busy_xpath(result: CrawlResult, platform: str) -> str:
    """The XPath of what shows the app is busy on ``platform``: the platform's spinner, and each
    loading indicator the crawl recorded (:func:`is_busy`) that no spinner class finds — Now in
    Android's Compose wheel is a ``View`` tagged ``loadingWheel`` and described "Loading for you…" —
    by its id, else its label, else its text. A kit waits it out after a launch and after each action."""
    parts = [_SPINNERS[platform]]
    for screen in result.screens.values():
        if screen.platform != platform:
            continue
        for e in [*screen.elements, *(el for state in screen.extra_states for el in state.elements)]:
            part = _busy_locator(e, platform) if is_busy(e) else ""
            if part and part not in parts:
                parts.append(part)
    return " | ".join(parts)


def _busy_locator(e: CrawlElement, platform: str) -> str:
    """The XPath that finds a recorded loading indicator again — '' for a spinner its platform's
    class already finds (see :data:`_SPINNERS`)."""
    if e.class_name in ("android.widget.ProgressBar", "ActivityIndicator"):
        return ""
    attrs = ("name", "label", "value") if platform == "ios" else ("resource-id", "content-desc", "text")
    for attr, value in zip(attrs, (e.resource_id, e.content_desc, e.text)):
        if value.strip():
            return f"//*[@{attr}={_xpath_literal(value.strip())}]"
    return ""


def kit_xpaths(fm: "FrameworkModel") -> Tuple[Dict[str, str], Dict[str, str]]:
    """(per platform of the kit, the XPath of what shows its app is busy; and of anything of its app
    on screen — see :func:`busy_xpath`, :func:`ready_xpath`)."""
    ids = {p: app.app_id for p, app in fm.apps.items()} or {fm.platform.value: fm.app_package}
    return {p: fm.busy_for(p) for p in ids}, {p: ready_xpath(p, app_id) for p, app_id in ids.items()}


def ready_xpath(platform: str, app_id: str) -> str:
    """The XPath of anything of the app on screen — a control to tap, a text to read — which a cold
    start shows only once the app has drawn its first frame: before that, Android's tree holds the
    app's bare window (or no root at all), and iOS's no element of the app's windows."""
    if platform == "ios":
        return "//XCUIElementTypeWindow//*[string-length(@label) > 0 or string-length(@value) > 0]"
    return (
        f"//*[@package={_xpath_literal(app_id)} and "
        '(@clickable="true" or string-length(@text) > 0 or string-length(@content-desc) > 0)]'
    )


def _sentence(text: str) -> str:
    """A description as a sentence — capitalised, ending in a full stop — so generated
    docstrings / Javadoc read like prose, not fragments."""
    text = " ".join((text or "").split())
    if not text:
        return text
    text = text[0].upper() + text[1:]
    return text if text[-1] in ".!?" else f"{text}."


def _node(e: CrawlElement) -> tuple:
    """A crawled element as what it is on its screen — its kind, place, id and labels — so the
    element a transition or a step recorded is found again, the same object or a copy of it."""
    return (e.class_name, tuple(e.bounds), e.resource_id, e.text, e.content_desc)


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
    ``tap_sign_in``). A paragraph is never a name — its first clause is, when that is a short
    label ("information and history: Tab 1 of 4" -> ``information_and_history``), else it
    becomes ``description`` — and nor is a displayed value (an amount, a count, an emoji): a
    value that has an id is named by it. A control's label still names it — keypad keys sharing
    one id are ``e_1``..``e_0``, as is a field by its id, never the value it holds ("2000"). A
    label carrying a count or a position is named by the words before it ("Today 14 unread" ->
    ``today``, "wonder 1 of 8." -> ``wonder``). On
    iOS it is named as :func:`_label` reads it — never by its XCUI ``value`` (a switch's "0", a
    field's "2000") but an unlabelled field's placeholder. A long name is cut between words, never
    inside one."""
    rid = e.resource_id.split("/")[-1] if e.resource_id else ""
    if platform == "ios":
        raw = _label(e, platform, owned) or e.class_name.strip()
    else:
        raw = (e.content_desc or e.text or rid or e.class_name.split(".")[-1] or "").strip()
    if rid and raw != rid and (not e.clickable or _role(e) == "input") and _looks_like_data(raw):
        raw = rid  # an amount or count names nothing: "home.totalBalance", not "e_17_379_28"
    elif _has_data_digits(raw) or re.search(r"\d+ of \d+", raw):
        words = re.split(r"\s*\S*\d", raw, maxsplit=1)[0].strip()
        raw = words if words and not _looks_like_data(words) else raw
    if _looks_verbose(raw):
        clause = re.split(r"[:;,]\s|\s[—–-]\s", raw, maxsplit=1)[0].strip()
        short = clause != raw and not _looks_verbose(clause) and not _looks_like_data(clause)
        raw = rid or (clause if short else "description" if not e.clickable else e.class_name.split(".")[-1])
    name = _words_upto(re.sub(r"_+", "_", re.sub(r"[^0-9a-zA-Z_]", "_", snake(raw))).strip("_"), 30)
    if not name:
        name = "element"
    if name[0].isdigit():
        name = f"e_{name}"
    if keyword.iskeyword(name):
        name = f"{name}_"
    return name


def _words_upto(name: str, limit: int) -> str:
    """``name`` (snake_case) cut to at most ``limit`` characters between its words —
    ``navigation_bar_item_content`` from ``navigation_bar_item_content_container``, not
    ``navigation_bar_item_content_co``. A first word longer than that is cut where it must be."""
    out = ""
    for word in name.split("_"):
        candidate = f"{out}_{word}" if out else word
        if len(candidate) > limit:
            break
        out = candidate
    return out or name[:limit]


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
    """A PascalCase identifier from free text (ASCII letters/digits only) — empty for a text
    with none ("简体中文"), never ``pascal``'s placeholder name."""
    if not re.search(r"[0-9A-Za-z]", text):
        return ""
    return re.sub(r"[^0-9a-zA-Z]", "", pascal(text.strip()))[:40]


def _page_stem(index: int, title: str) -> Tuple[str, str]:
    """(class stem, human title) from the screen's title (see :func:`_page_title`), else
    ``Screen{N}`` — never a control's label ("Open main menu" names a button, not the screen it
    is on), a value or a hash."""
    stem = _pascal_ident(title)
    if stem and not stem[0].isdigit():
        return stem, title
    return f"Screen{index}", f"Screen {index}"


def _row_data(result: CrawlResult, app_package: str, fp: str) -> Set[str]:
    """What the list rows whose tap opened screen ``fp`` show — their texts and labels (a ticker
    row's "AAPL", "$187.88"): on the screen it opened, such a text is the record shown, not a name."""
    out: Set[str] = set()
    for src, element, dst in result.transitions:
        if dst != fp or src == fp or src not in result.screens:
            continue
        screen = result.screens[src]
        owned = _owned(screen, app_package)
        node = next((e for e in owned if e is element), None) or next(
            (e for e in owned if _node(e) == _node(element)), None
        )
        if node is None:
            continue
        for c in _collections(screen, owned, screen.platform)[0]:
            index = c.index_of.get(id(node))
            if index is not None:
                shown = (t.strip() for e in owned if c.index_of.get(id(e)) == index for t in (e.text, e.content_desc))
                out |= {t for t in shown if t}
    return out


def _item_root(result: CrawlResult, app_package: str, fp: str, chrome: Chrome) -> str:
    """The root id of a screen a list's item opened, titled by that item's data (an asset's detail,
    headed "AAPL" like the row tapped), when the root names the screen (``asset.root``): what names
    its page, and what every item's detail shares — one page, whichever item opened it. '' else."""
    owned = _owned(result.screens[fp], app_package)
    root = _screen_root(owned, chrome)
    if root is None or not _root_title(owned, chrome):
        return ""
    title = _screen_title(owned, chrome)
    return root.resource_id if title and title in _row_data(result, app_package, fp) else ""


def _page_title(result: CrawlResult, app_package: str, fp: str, chrome: Chrome) -> str:
    """The title a screen's page is named after: its own (:func:`_own_title`), else, for one with
    none, what it is over the page that opened it — "Queue menu", "Queue sheet"
    (:func:`_overlay_kind`); "More menu" when a tab bar's item opened it — or what the control that
    opened it names ("Open main menu" -> "Main menu"), and only failing those its most salient
    control."""
    own = _own_title(result, app_package, fp, chrome)
    if own:
        return own
    screen = result.screens[fp]
    owned = _owned(screen, app_package)
    opener = _opener(result, fp)
    kind = _overlay_kind(owned)
    if kind and opener is not None:
        src, control = opener
        bar = _owned(result.screens[src], app_package)
        if _in_tab_bar(control, bar) or _in_bottom_bar(control, bar):
            # A tab bar's item opens it over whichever page shows the bar: it is that item's ("More menu").
            return f"{_label(control, screen.platform)} {kind}"
        base = _overlay_base(result, app_package, fp, chrome)
        if base is not None:
            return f"{_page_title(result, app_package, base, chrome)} {kind}"
    opened = _OPENS.fullmatch(_label(opener[1], screen.platform)) if opener is not None else None
    if opened is not None and not _data_text(opened.group(1)):
        return opened.group(1)[0].upper() + opened.group(1)[1:]
    _lists, listed = _collections(screen, owned, screen.platform)
    return _screen_title([e for e in owned if id(e) not in listed], chrome)


def _own_title(result: CrawlResult, app_package: str, fp: str, chrome: Chrome) -> str:
    """The title a screen gives itself, never read from its own lists' data (the first result's
    author is no name for a search screen, the Feeds list's first row "Today" none for the Feeds
    list): its navigation bar's title (:func:`_bar_title`), else its heading (:func:`heading_title`;
    a Flutter one read off its semantics label, :func:`_flutter_heading`); '' when it has none. A
    screen headed by the data of the list item that opened it ("AAPL", tapped on the AAPL row) is
    named by its root id when it has one ("Asset"); a heading that only repeats a row's name (a
    settings row's "Privacy", a feed's "Today") still names its screen."""
    screen = result.screens[fp]
    owned = _owned(screen, app_package)
    if _item_root(result, app_package, fp, chrome):
        return _root_title(owned, chrome)
    bar = _bar_title(owned) if screen.platform == "ios" else ""
    if bar:
        return bar
    _lists, listed = _collections(screen, owned, screen.platform)
    unlisted = [e for e in owned if id(e) not in listed]
    return heading_title(unlisted, chrome) or (_flutter_heading(unlisted) if screen.toolkit == "flutter" else "")


def _opener(result: CrawlResult, fp: str) -> Optional[Tuple[str, CrawlElement]]:
    """(the screen, the control) of the first tap the crawl made from another screen into ``fp``."""
    return next(((src, element) for src, element, dst in result.transitions if dst == fp and src != fp), None)


def _overlay_base(result: CrawlResult, app_package: str, fp: str, chrome: Chrome) -> Optional[str]:
    """The screen the untitled overlay ``fp`` is over: the screen that opened it, or, when that is
    an untitled overlay itself (a menu that opened a sheet), the one under it — "Queue sheet", not
    "Queue menu sheet". None when the climb comes back round to a screen it passed: untitled
    overlays that open each other (a map's start sheet and the place details it opens, whose Close
    leads back) are over no page of their own, and each is named as any untitled screen is."""
    climbed = [fp]
    opener = _opener(result, fp)
    src = opener[0] if opener is not None else None
    while src is not None and _untitled_overlay(result, app_package, src, chrome):
        if src in climbed:
            return None
        climbed.append(src)
        opener = _opener(result, src)
        src = opener[0] if opener is not None else None
    return src


def _untitled_overlay(result: CrawlResult, app_package: str, fp: str, chrome: Chrome) -> bool:
    """Whether ``fp`` is an overlay with no title of its own that some other screen opened: one
    named after the screen under it (:func:`_overlay_base`)."""
    return (
        _opener(result, fp) is not None
        and not _own_title(result, app_package, fp, chrome)
        and bool(_overlay_kind(_owned(result.screens[fp], app_package)))
    )


def _bar_title(owned: Owned) -> str:
    """The title of the iOS navigation bar on top (the last in the source): the bar's name, when
    the bar shows it (a static text in it reads the same) — the name of a bar showing no title is
    a view controller's, not the screen's (an article's bar is named "Feeds", after the list
    beneath it) — or when it is the title a search gives its query ("Search: test", the search
    field holding "test" -> "Search"). '' when there is none, or it reads as a value."""
    bars = [e for e in owned if e.class_name == "NavigationBar" and e.resource_id.strip()]
    if not bars:
        return ""
    bar = bars[-1]
    name = bar.resource_id.strip()
    shown = any(e.class_name == "StaticText" and e.text.strip() == name and _contains(bar, e) for e in owned)
    query = re.fullmatch(r"(.+?):\s*(.+)", name)
    if not shown and query is not None:
        searched = {e.text.strip() for e in owned if e.class_name == "SearchField"}
        name, shown = query.group(1).strip(), query.group(2).strip() in searched
    return name if shown and not _data_text(name) else ""


# A Flutter label that names nothing: a pager's place ("page 1 of 3.", "wonder 1 of 8.").
_POSITION_LABEL = re.compile(r"\b\d+ of \d+\b")


def _flutter_heading(owned: Sequence[CrawlElement]) -> str:
    """A Flutter screen's heading — Flutter draws text with no ``text`` of its own, only a
    semantics label (``content-desc``): the first short one-line label of a non-control element
    ("Wonderous"), never a paragraph, a value, a pager's place or an adjustable control's value."""
    from framework.crawler.classify import classify

    for e in owned:
        label = e.content_desc.strip()
        if (
            not e.clickable
            and not e.text.strip()
            and label
            and "\n" not in label
            and re.search(r"[A-Za-z]", label)
            and classify(e)[0] in ("text", "generic")
            and not _looks_verbose(label)
            and not _data_text(label)
            and not _POSITION_LABEL.search(label)
            and not _is_universal_chrome(e)
            and not shows_adjusted_value(e, list(owned))
        ):
            return label
    return ""


# A bottom sheet's container: Material's ``design_bottom_sheet`` (``bottomSheet``, ``bottom_sheet``).
_BOTTOM_SHEET_ID = re.compile(r"bottom_?sheet", re.IGNORECASE)
# The containers a pop-up menu or a picker lists its options in (a PopupWindow's ``ListView``, a
# ``UIMenu``'s ``CollectionView``).
_OPTION_LISTS = ("ListView", "RecyclerView", "Table", "CollectionView")
# A control that names the screen it opens: "Open main menu" -> "Main menu".
_OPENS = re.compile(r"open\s+(.+)", re.IGNORECASE)


def _overlay_kind(owned: Sequence[CrawlElement]) -> str:
    """What a screen with no heading is: a ``"sheet"`` when it sits in a bottom sheet (its
    container's id, :data:`_BOTTOM_SHEET_ID`), a ``"menu"`` when it is only options — two or more
    labelled controls in one list (:data:`_OPTION_LISTS`), one under another at one left edge (a
    pop-up's or a picker's rows: Refresh, Configure home screen; EUR, USD, GBP), no field and no
    labelled control outside that list — else ''."""
    from framework.crawler.classify import classify

    if any(_BOTTOM_SHEET_ID.search(e.resource_id) for e in owned):
        return "sheet"
    if any(classify(e)[0] == "input" for e in owned):
        return ""
    options = [e for e in owned if e.clickable and (e.text or e.content_desc).strip() and not _is_universal_chrome(e)]
    lists = [e for e in owned if e.class_name.split(".")[-1].removeprefix("XCUIElementType") in _OPTION_LISTS]
    listed = any(all(_contains(o, e) for e in options) for o in lists)
    one_column = len({e.bounds[0] for e in options}) == 1 and len({e.bounds[1] for e in options}) == len(options)
    return "menu" if len(options) >= 2 and listed and one_column else ""


def _analyze(result: CrawlResult, app_package: str) -> ScreenAnalysis:
    """The crawl's logical screens (:func:`screen_union.analyze`), two unanchored states sharing a
    title read as their pages are titled (:func:`_page_title`): never from a list's data, so a
    search showing results is not titled by the first of them."""
    return analyze(result, app_package, title_of=lambda fp, chrome: _page_title(result, app_package, fp, chrome))


def _page_groups(result: CrawlResult, app_package: str, analysis: ScreenAnalysis, chrome: Chrome) -> List[List[str]]:
    """The screen states each page holds, in crawl order: a group of :func:`screen_union.analyze`
    each, but the details a list's items open (:func:`_item_root`: AAPL's, NVDA's, BTC's, each
    ``asset.root``) are one page — one logical screen showing another record."""
    pages: List[List[str]] = []
    by_root: Dict[str, List[str]] = {}
    for group in analysis.groups:
        root = _item_root(result, app_package, group.members[0], chrome)
        if root and root in by_root:
            by_root[root].extend(group.members)
            continue
        pages.append(list(group.members))
        if root:
            by_root[root] = pages[-1]
    return pages


def _page_names(
    result: CrawlResult, app_package: str, chrome: Chrome, analysis: Optional[ScreenAnalysis] = None
) -> Dict[str, Tuple[str, str, str, str]]:
    """Per screen: (class stem, title, name, its page's name). The stem is unique — two screens titled the same
    are AccountPage / Account5Page, the number being the second one's place in the crawl,
    re-checked since a numbered stem can itself be taken ("Step 3", "Step", "Step" -> Step3,
    Step, Step4); the name is the title numbered the same way ("Account 5"), which the
    reports use, so a screen reads the same in them as in its page class. States of one logical
    screen (:func:`screen_union.analyze`: a segment picked, a toggle flipped) are one page, named
    after the first of them the crawl recorded. A state the reports list apart (the inventory, the
    flows) is named as a state of that page, "Markets (state 2)"; its page's name ("Markets") is
    what the graph and the coverage report group the states under."""
    analysis = analysis or _analyze(result, app_package)
    order = list(result.screens)
    names: Dict[str, Tuple[str, str, str, str]] = {}
    stems: List[str] = []
    for members in _page_groups(result, app_package, analysis, chrome):
        head = members[0]
        i = order.index(head) + 1
        stem, title = _page_stem(i, _page_title(result, app_package, head, chrome))
        if stem in _RESERVED_STEMS:  # a screen titled "Base" must not shadow BasePage
            stem = f"{stem}Screen"
        candidate, n = stem, i
        while candidate in stems:
            candidate, n = f"{stem}{n}", n + 1
        stems.append(candidate)
        name = title if candidate == stem else f"{title} {candidate[len(stem):]}"
        names.update({fp: (candidate, title, name, name) for fp in members[:1]})
        names.update({fp: (candidate, title, f"{name} (state {k})", name) for k, fp in enumerate(members[1:], 2)})
    return {fp: names[fp] for fp in order}


def screen_names(result: CrawlResult, app_package: str) -> Dict[str, str]:
    """Each screen's name in the kit's reports (fingerprint -> name): the title its page class is
    named after (HomePage -> "Home"), "Screen N" only when nothing on it names it."""
    return {fp: name for fp, (name, _page) in screen_pages(result, app_package).items()}


def screen_pages(result: CrawlResult, app_package: str) -> Dict[str, Tuple[str, str]]:
    """Each screen state's (name, its page's name) in the kit's reports: ("Markets (state 2)",
    "Markets") — the states of one logical screen share the page's name, which is what the graph
    and the coverage report show them as, one node and one row per page."""
    pages = _page_names(result, app_package, _chrome(result, app_package))
    return {fp: (name, page) for fp, (_stem, _title, name, page) in pages.items()}


def _located_by_value(el: ElementDef) -> bool:
    """Whether an element is found by a value it shows: a time relative to now ("Updated Just
    Now", which reads "Updated 11 minutes ago" on the next run), or a count or an amount that is
    its whole locator (a badge's "3"). Such a locator proves no page. A keypad key located by its
    id and its "5" is found by its name."""
    return is_relative_time(el.label) or (el.selector.value == el.label and _looks_like_data(el.label))


def _shows_value(e: CrawlElement, platform: str = "android") -> bool:
    """Whether ``e`` shows a value — an amount, a date, a count, a time (a text with a digit that
    :func:`_looks_like_data`, or a relative time): what a list's data item shows. On iOS by its
    label alone: the XCUI ``value`` of a control is its state (a selected segment's "1")."""
    return any(
        (text := t.strip()) and (is_relative_time(text) or (_looks_like_data(text) and any(c.isdigit() for c in text)))
        for t in ((e.content_desc,) if platform == "ios" else (e.text, e.content_desc))
    )


def _data_items(owned: List[CrawlElement]) -> Set[int]:
    """The ``id()`` of every element that is a list's data item or inside one: a row (another
    element of its class spans the same columns at the same height, above or below it) that shows
    a value — an amount, a date, a count, a time (a text with a digit that :func:`_looks_like_data`,
    or a relative time). A transaction, a holding, a feed item: the next run lists others, so none
    proves its page. A menu's rows show names ("Downloads", "Settings"), and still can."""
    value = _shows_value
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


# A record-keyed id: a list's rows tagged by what each one shows (``markets.asset.AAPL``,
# ``home.activity.t01``) — the prefix names the list, the last segment is the row's data.
_KEYED_ID = re.compile(r"^(.+\.)([^./:\s]+)$")

# Rows: the elements that make up each row of a list (one, or a SwiftUI row's parts).
Rows = List[List[CrawlElement]]


@dataclass
class _Collection:
    """A list's data items on one screen, found together by ONE locator (see :func:`_collections`)."""

    key: str  # the stem of its methods (``markets_asset`` -> ``tap_markets_asset(index)``)
    label: str  # how docs and steps name it
    selector: Selector  # finds every item, and nothing else, in the recorded state
    items: List[CrawlElement]  # what ``selector`` finds there, in document order
    # The ``id()`` of each crawled element that is an item, inside one, or part of its row -> the
    # item's index: which item a crawled tap or check on that element was on.
    index_of: Dict[int, int] = field(default_factory=dict)


def _inside(outer: CrawlElement, inner: CrawlElement, elements: Sequence[CrawlElement]) -> bool:
    """Whether ``inner`` lies inside ``outer``: its parent chain in the snapshot (``elements``)
    reaches ``outer`` — a Compose row's label has the row's very bounds — or, for a snapshot that
    recorded no structure, ``outer``'s bounds contain it."""
    if inner is outer:
        return False
    if inner.parent < 0:
        return _contains(outer, inner)
    i, steps = inner.parent, 0
    while 0 <= i < len(elements) and steps <= len(elements):
        if elements[i] is outer:
            return True
        i, steps = elements[i].parent, steps + 1
    return False


def _area_of(e: CrawlElement) -> int:
    """The element's on-screen area."""
    x1, y1, x2, y2 = e.bounds
    return max(0, x2 - x1) * max(0, y2 - y1)


_ROW_SLACK = 2  # px two rows of one list may differ in height by (layout rounding)


def _row_groups(owned: Sequence[CrawlElement]) -> List[Rows]:
    """Candidate lists on a screen, each as its rows. First the rows a record-keyed id tags
    (:data:`_KEYED_ID` — one row per id; the parts of a SwiftUI row all carry it), then elements
    laid out as rows: one class, the same columns and height (within :data:`_ROW_SLACK`), stacked
    (outermost first); an iOS table's lone cell is a list of one. Whether a candidate is a list of
    DATA is :func:`_is_data_list`'s call."""
    keyed: Dict[str, Dict[str, List[CrawlElement]]] = {}
    for e in owned:
        m = _KEYED_ID.match(e.resource_id.strip())
        if m is not None:
            keyed.setdefault(m.group(1), {}).setdefault(m.group(2), []).append(e)
    groups: List[Rows] = [
        list(rows.values())
        for _, rows in sorted(keyed.items(), key=lambda kv: len(kv[0]))
        if _alike(list(rows.values()))
    ]
    columns: Dict[Tuple[str, int, int], List[CrawlElement]] = {}
    for e in owned:
        if e.bounds[3] > e.bounds[1]:
            columns.setdefault((e.class_name, e.bounds[0], e.bounds[2]), []).append(e)
    shapes: List[Dict[int, CrawlElement]] = []
    for column in columns.values():
        # One height, give or take a pixel or two of rounding (a 51pt row and a 52pt one).
        base = None
        for e in sorted(column, key=lambda e: e.bounds[3] - e.bounds[1]):
            height = e.bounds[3] - e.bounds[1]
            if base is None or height - base > _ROW_SLACK:
                base = height
                shapes.append({})
            shapes[-1].setdefault(e.bounds[1], e)
    for stacked in sorted(
        (sorted(rows.values(), key=lambda e: e.bounds[1]) for rows in shapes), key=lambda rows: -_area_of(rows[0])
    ):
        groups.append([[e] for e in stacked])
    groups = [g for g in groups if len(g) > 1]
    # A table's cells are its rows even when it shows one (a search with a single result).
    cells = [e for e in owned if e.class_name == "Cell"]  # an XCUIElementTypeCell
    if len(cells) == 1:
        groups.append([cells])
    return groups


def _alike(rows: Rows) -> bool:
    """Whether record-keyed rows are rows of one list: at least two are made of the same kinds of
    element, and every other is a part of such a row (one cut off at the list's edge) — not a
    screen's controls that merely share its namespace (``card.number``, ``card.freezeToggle``)."""
    shapes = Counter(tuple(sorted(p.class_name for p in row)) for row in rows)
    shape, count = shapes.most_common(1)[0]
    return count > 1 and all(not (Counter(other) - Counter(shape)) for other in shapes)


def _row_of(rows: Rows, e: CrawlElement, elements: Sequence[CrawlElement]) -> int:
    """The index of the row ``e`` is part of or lies in, or -1."""
    return next((i for i, row in enumerate(rows) if any(p is e or _inside(p, e, elements) for p in row)), -1)


def _shared(
    e: CrawlElement, rows: Rows, inside: Set[int], owned: Owned, platform: str, elements: Sequence[CrawlElement]
) -> Optional[Selector]:
    """``e``'s locator when it finds one element in each of several rows and nothing outside the
    list (``inside``) — a control every row repeats ("Follow interest"): one locator for them all."""
    sel = selector_for(e, owned, platform)
    hits = resolve(sel, [*owned, *owned.hidden], platform) if sel is not None else None
    if sel is None or not hits or len(hits) < 2 or any(id(h) not in inside for h in hits):
        return None
    in_rows = [_row_of(rows, h, elements) for h in hits]
    return replace(sel, fallbacks=[]) if -1 not in in_rows and len(set(in_rows)) == len(in_rows) else None


def _is_data_list(
    rows: Rows,
    content: List[CrawlElement],
    scope: Optional[CrawlElement],
    owned: Owned,
    platform: str,
    elements: Sequence[CrawlElement],
) -> bool:
    """Whether candidate rows (:func:`_row_groups`) are a list of data items: most rows show a value
    (an amount, a date, a count — :func:`_shows_value`; a heading above a balance is no list), a
    row is keyed by a record (``t01``), or repeats a control every other row has ("Follow
    interest" on each topic), or is one of three or more stacked in a scrolling container of their
    own (``scope``) where every row holds a control of its own beside the row (topics to pick, each
    with its follow toggle).

    A form is no list: rows that are, or hold, input fields (a sign-up form's fields in a
    ScrollView) keep their ``enter_*`` methods. Nor is a menu, whose rows show names and are each
    one control (a settings screen's "Notifications", "Privacy": ``tap_privacy()``, not item 2),
    nor a segmented control's segments or a row of buttons."""
    inputs = {_row_of(rows, e, elements) for e in content if _role(e) == "input"}
    if 2 * len(inputs) > len(rows):
        return False
    valued = {_row_of(rows, e, elements) for e in content if _shows_value(e, platform)}
    if 2 * len(valued) > len(rows):
        return True
    keys = [_KEYED_ID.match(row[0].resource_id.strip()) for row in rows]
    if any(k is not None and re.search(r"\d{2,}", k.group(2)) for k in keys):
        return True
    heads = {id(p) for row in rows for p in row}
    actions = {_row_of(rows, e, elements) for e in content if e.clickable and id(e) not in heads}
    if (
        scope is not None
        and scope.scrollable
        and len(rows) >= 3
        and len({row[0].bounds[1] for row in rows}) == len(rows)
        and len(actions) == len(rows)
    ):
        return True
    inside = {id(e) for e in content}
    return any(
        _shared(e, rows, inside, owned, platform, elements) for e in content if e.clickable and id(e) not in heads
    )


def _xpath_condition(sel: Selector, platform: str) -> str:
    """``sel`` (an id, a text or an XPath ``//*[...]``) as the condition inside an XPath ``//*[...]``."""
    if sel.strategy is SelectorStrategy.XPATH and sel.value.startswith("//*[") and sel.value.endswith("]"):
        return sel.value[4:-1]
    if sel.strategy is SelectorStrategy.TEXT:
        attr = "label" if platform == "ios" else "text"
    elif platform == "ios":
        attr = "name"
    else:
        attr = "content-desc" if sel.strategy is SelectorStrategy.ACCESSIBILITY_ID else "resource-id"
    return f"@{attr}={_xpath_literal(sel.value)}"


def _scope(
    rows: Rows, owned: Owned, platform: str, elements: Sequence[CrawlElement]
) -> Optional[Tuple[CrawlElement, str]]:
    """The list's own container and the XPath condition that finds it: the smallest element with
    an id holding every row and nothing else with an id (``markets.list``, ``interests:topics`` —
    not the screen's root, which holds the balance above the list too). None when there is none."""
    flat = [p for row in rows for p in row]
    holders = [o for o in owned if o.resource_id.strip() and all(_inside(o, p, elements) for p in flat)]
    for holder in sorted(holders, key=_area_of):
        strays = [
            o
            for o in owned
            if _inside(holder, o, elements) and o.resource_id.strip() and _row_of(rows, o, elements) < 0
        ]
        sel = selector_for(holder, owned, platform)
        if strays or sel is None or not resolves_to(sel, holder, [*owned, *owned.hidden], platform):
            return None
        return holder, _xpath_condition(sel, platform)
    return None


def _type_of(e: CrawlElement, platform: str) -> Tuple[str, str]:
    """(the XPath attribute holding an element's type, its value): iOS ``type``, Android ``class``."""
    return ("type", f"XCUIElementType{e.class_name}") if platform == "ios" else ("class", e.class_name)


def _exactly(sel: Selector, want: List[CrawlElement], owned: Owned, platform: str, extra: Set[int]) -> Optional[list]:
    """What ``sel`` finds, when that is every element of ``want`` and nothing else (but ``extra``: a
    row partly scrolled in) — else None. Hidden nodes count: the driver searches them too."""
    hits = resolve(sel, [*owned, *owned.hidden], platform)
    wanted = {id(e) for e in want}
    if not hits or not wanted <= {id(h) for h in hits} or any(id(h) not in wanted | extra for h in hits):
        return None
    return hits


def _collections(screen: CrawlScreen, owned: Owned, platform: str) -> Tuple[List[_Collection], Set[int]]:
    """A screen's lists of data items (transactions, tickers, holdings, feed rows, topics) as
    collections, and the ``id()`` of every element of those lists — none of which gets a locator of
    its own: a locator per row breaks when the data changes, and is named after it.

    A collection is ONE locator that finds every item and nothing else in the recorded state
    (proven with :func:`resolve`): the rows themselves, where one locator finds them all — record-
    keyed rows by their id prefix (``//*[starts-with(@name, "markets.asset.") and
    @type="XCUIElementTypeButton"]``), rows sharing a locator, table cells by their type —, else a
    column of the controls in them: one every row repeats by its shared locator ("Follow
    interest"), the others by their type inside the list's container
    (``//*[@resource-id="interests:topics"]//android.widget.TextView``). A row cut off at the
    list's edge belongs to it too. A list no locator can find keeps its elements' own locators:
    losing every step on it would be worse; so does a control in a whole row that no collection
    finds (a tap the crawl made on it must stay drivable). A list's texts no collection finds are
    its data, and a row cut off at the list's edge is no place to tap: they get none."""
    elements = screen.elements
    found: List[_Collection] = []
    listed: Set[int] = set()
    for rows in _row_groups(owned):
        flat = [p for row in rows for p in row]
        if any(id(p) in listed for p in flat) or any(_is_universal_chrome(p) for p in flat):
            continue
        content = [e for e in owned if _row_of(rows, e, elements) >= 0]
        scope = _scope(rows, owned, platform, elements)
        if not _is_data_list(rows, content, scope[0] if scope else None, owned, platform, elements):
            continue
        # In the list's container but no whole row's, and of a kind its rows are made of: a row
        # partly in view, a row's part beside it — not a form's button inside the same ScrollView.
        kinds = {e.class_name for e in content}
        partial = [
            e
            for e in owned
            if scope is not None
            and _inside(scope[0], e, elements)
            and _row_of(rows, e, elements) < 0
            and e.class_name in kinds
        ]
        lists = _list_collections(rows, content, partial, scope, owned, platform, elements)
        if lists:
            found += lists
            covered = {i for c in lists for i in c.index_of}
            listed |= {id(e) for e in content if id(e) in covered or not e.clickable} | {id(e) for e in partial}
    return found, listed


def _shown_in(sel: Selector, e: CrawlElement) -> bool:
    """Whether ``sel`` is built from what ``e`` shows (its text or label): a row located by its
    data ("Unread, Manton Reece, ..., For a minor update ...") finds nothing once the data changes."""
    return any(t and t in sel.value for t in (e.text.strip(), e.content_desc.strip()))


def _row_locators(
    rows: Rows, scope: Optional[Tuple[CrawlElement, str]], owned: Owned, platform: str
) -> Iterator[Tuple[Selector, str, str, List[CrawlElement]]]:
    """Candidate locators for a list's rows themselves, best first: (selector, key, label, the one
    element of each row it must find). A locator finds one element per row, never a row's parts:
    the n-th match is then the n-th item (``item(1)`` is the second transaction, not a part of the
    first)."""
    flat = [p for row in rows for p in row]
    type_attr = _type_of(flat[0], platform)[0]
    keyed = _KEYED_ID.match(flat[0].resource_id.strip())
    if keyed is not None and all(p.resource_id.strip().startswith(keyed.group(1)) for p in flat):
        prefix = keyed.group(1)
        cond = f"starts-with(@{'name' if platform == 'ios' else 'resource-id'}, {_xpath_literal(prefix)})"
        name = prefix.rstrip(".")
        # The rows' parts all carry the key (a SwiftUI row's Image and its three texts): locate the
        # kind of part each row has at most one of, the one most rows have (a row cut off at the
        # list's edge may lack it).
        per_kind: Dict[str, List[List[CrawlElement]]] = {}
        for row in rows:
            for kind in {_type_of(p, platform)[1] for p in row}:
                per_kind.setdefault(kind, []).append([p for p in row if _type_of(p, platform)[1] == kind])
        for kind, parts in sorted(per_kind.items(), key=lambda kv: -len(kv[1])):
            if len(parts) > 1 and all(len(p) == 1 for p in parts):
                cond_typed = f"{cond} and @{type_attr}={_xpath_literal(kind)}"
                yield Selector(SelectorStrategy.XPATH, f"//*[{cond_typed}]", score=0.85), name, name, [
                    p[0] for p in parts
                ]
        return
    kind = _type_of(flat[0], platform)[1]
    if any(_type_of(p, platform)[1] != kind for p in flat) or any(len(row) > 1 for row in rows):
        return
    own = selector_for(flat[0], owned, platform)
    if own is not None and not _shown_in(own, flat[0]):  # rows sharing an id, never the first row's text
        yield replace(own, fallbacks=[]), _element_key(flat[0], platform, owned), _label(flat[0], platform, owned), flat
    typed = f"//*[{scope[1]}]//{kind}" if scope else f"//*[@{type_attr}={_xpath_literal(kind)}]"
    name = _element_key(scope[0], platform, owned) if scope else snake(flat[0].class_name.split(".")[-1])
    yield Selector(SelectorStrategy.XPATH, typed, score=0.85), name, f"{name.replace('_', ' ')} list", flat


def _indexed(
    items: List[CrawlElement], rows: Optional[Rows], owned: Sequence[CrawlElement], elements: Sequence[CrawlElement]
) -> Dict[int, int]:
    """:attr:`_Collection.index_of` of ``items``: each item and what lies inside it, and with
    ``rows`` (a locator finding one element per row) every part of the item's row too."""
    index_of: Dict[int, int] = {}
    for i, item in enumerate(items):
        row = _row_of(rows, item, elements) if rows is not None else -1
        for e in owned:
            if e is item or _inside(item, e, elements) or (row >= 0 and _row_of(rows or [], e, elements) == row):
                index_of.setdefault(id(e), i)
    return index_of


def _list_collections(
    rows: Rows,
    content: List[CrawlElement],
    partial: List[CrawlElement],
    scope: Optional[Tuple[CrawlElement, str]],
    owned: Owned,
    platform: str,
    elements: Sequence[CrawlElement],
) -> List[_Collection]:
    """The collections of one list (see :func:`_collections`)."""
    extra = {id(e) for e in partial}
    for sel, key, label, want in _row_locators(rows, scope, owned, platform):
        hits = _exactly(sel, want, owned, platform, extra)
        if hits is not None:
            return [
                _Collection(
                    _ident(key), label, replace(sel, description=label), hits, _indexed(hits, rows, owned, elements)
                )
            ]
    # No locator finds the rows: a column of the controls in them, one per row.
    out: List[_Collection] = []
    taken: Set[int] = set()
    inside = {id(e) for e in content} | extra
    scope_key = _element_key(scope[0], platform, owned) if scope else ""
    flat = {id(p) for row in rows for p in row}
    for e in content:
        if not e.clickable or id(e) in taken or id(e) in flat:
            continue
        shared = _shared(e, rows, inside, owned, platform, elements)
        if shared is not None:
            hits = resolve(shared, [*owned, *owned.hidden], platform) or []
            out.append(
                _Collection(
                    _element_key(e, platform, owned),
                    _label(e, platform, owned),
                    shared,
                    hits,
                    _indexed(hits, None, owned, elements),
                )
            )
            taken |= {id(h) for h in hits}
            continue
        column = _typed_column(e, content, partial, taken, scope, owned, platform)
        if column is not None:
            sel, hits = column
            key = (
                scope_key
                if all(c.key != scope_key for c in out)
                else f"{scope_key}_{snake(e.class_name.split('.')[-1])}"
            )
            out.append(
                _Collection(
                    key,
                    f"{_label(scope[0], platform, owned)} list" if scope else key,
                    replace(sel, description=key),
                    hits,
                    _indexed(hits, None, owned, elements),
                )
            )
            taken |= {id(h) for h in hits}
    return out


def _typed_column(
    e: CrawlElement,
    content: List[CrawlElement],
    partial: List[CrawlElement],
    taken: Set[int],
    scope: Optional[Tuple[CrawlElement, str]],
    owned: Owned,
    platform: str,
) -> Optional[Tuple[Selector, list]]:
    """The controls of ``e``'s type in a list's rows, as one locator inside the list's container
    (``//*[@resource-id="interests:topics"]//android.widget.TextView``) — on Android, where layout of
    that type sits beside them (a Compose toggle is a ``View`` like its row), the clickable ones
    (``//*[@resource-id="forYou:topicSelection"]//*[@class="android.view.View" and @clickable="true"]``).
    None when no such locator finds exactly them."""
    if scope is None:
        return None
    cls = _type_of(e, platform)[1]
    column = [o for o in content if o.clickable and _type_of(o, platform)[1] == cls and id(o) not in taken]
    if len(column) < 2:
        return None
    extra = {id(o) for o in partial if o.clickable}
    candidates = [Selector(SelectorStrategy.XPATH, f"//*[{scope[1]}]//{cls}", score=0.85)]
    if platform != "ios":
        candidates.append(
            Selector(
                SelectorStrategy.XPATH,
                f'//*[{scope[1]}]//*[@class={_xpath_literal(cls)} and @clickable="true"]',
                score=0.85,
            )
        )
    for sel in candidates:
        hits = _exactly(sel, column, owned, platform, extra)
        if hits is not None:
            return sel, hits
    return None


def _ident(text: str) -> str:
    """A snake_case identifier stem from an id or label (``markets.asset`` -> ``markets_asset``)."""
    name = _words_upto(re.sub(r"_+", "_", re.sub(r"[^0-9a-zA-Z_]", "_", snake(text))).strip("_"), 30) or "items"
    return f"e_{name}" if name[0].isdigit() else name


def _unique_key(base: str, taken: Set[str]) -> str:
    """``base``, numbered clear of the keys ``taken`` — unique in the PascalCase the JVM/JS/C#
    methods use too: "tier_2" and "tier2" are both Tier2. Records the key it returns."""
    key, n = base, 2
    while pascal(key) in taken:
        key, n = f"{base}_{n}", n + 1
    taken.add(pascal(key))
    return key


# What a user calls a control a library drew, by its layout id: Material's scrim behind a sheet.
_ID_PHRASES = {"touch_outside": "outside the sheet"}


def _gist(text: str) -> str:
    """A whole record's text — a feed row's "Unread, Manton Reece, , For a minor update, iOS 27.3
    ended up breaking ..." — cut to its lead parts ("Unread, Manton Reece"), as many as stay a
    label: prose names the row, never reads it out. Text with no part that short stays whole."""
    parts = [p.strip() for p in re.split(r"[,;:]\s|\s[—–-]\s", text) if p.strip()]
    gist = ""
    for part in parts:
        longer = f"{gist}, {part}" if gist else part
        if len(longer) > 40 or len(longer.split()) > 6:  # past what a label runs to (_looks_verbose)
            break
        gist = longer
    return gist or text


def readable_label(el: ElementDef) -> str:
    """How prose — a Gherkin step, a scenario's title — names an element: by what it shows, and
    an element the crawl knew only by its id (``home.notificationsBell``, ``searchTextField``) or a
    list named by its id (``markets.asset``) by the words in that id (``id_words``) — the id itself
    stays in the page object, where its locator is. Nothing is named by a value it shows — a field
    by what it held ("2000"), a text by the data it reads ("0 episodes • 0 minutes left", false as
    soon as the data changes) — but by its id ("info bar")."""
    ids = [s.resource_id.strip() for s in el.sources if s.resource_id.strip()]
    label = el.label.strip()
    entry = label.split("/")[-1]
    if entry in _ID_PHRASES and any(i.split("/")[-1] == entry for i in ids):
        return _ID_PHRASES[entry]
    if ids and (_looks_like_data(label) if el.role == "input" else _data_text(label)):
        label = ids[0]
    if _looks_verbose(label):
        label = _gist(label)
    # An iOS element's name echoes its label when the app gave it no identifier: "Home" is no id.
    shown = {t.strip() for s in el.sources for t in (s.text, s.content_desc)}
    if not el.collection and (label not in ids or label in shown):
        return label
    words = " ".join(t if t == "list" else id_words(t) for t in label.split())
    return words if not el.collection or words.endswith("list") else f"{words} list"


def doc_label(el: ElementDef) -> str:
    """How a page object's docs name an element ("Whether ... is shown"): by its crawl label, but
    never by a value it shows ("0 episodes • 0 minutes left") — that one by the words of its id
    (:func:`readable_label`: "info bar")."""
    label = el.label.strip()
    if label and _data_text(label) and any(s.resource_id.strip() for s in el.sources):
        return readable_label(el)
    return label or el.key.replace("_", " ")


def _in_tab_bar(e: CrawlElement, owned: Sequence[CrawlElement]) -> bool:
    """Whether ``e`` is an item of the app's tab bar — a control inside an iOS ``TabBar``, or
    tagged by one — not the icon inside it."""
    return e.clickable and (
        bool(_TAB_BAR_ID.search(e.resource_id))
        or any(o.class_name.removeprefix("XCUIElementType") == "TabBar" and _contains(o, e) for o in owned)
    )


def _in_bottom_bar(e: CrawlElement, owned: Sequence[CrawlElement]) -> bool:
    """Whether ``e`` is an item of a bottom navigation bar nothing names as one (a Compose
    ``NavigationBar``, whose items carry no id): a labelled control along the bottom fifth of the
    screen with labels in at least two other columns beside it — a row of three or more, as no lone
    "Next" or "Save" button is, nor a keypad's keys, whose labels are digits. The control's label
    may be its own or a text inside it; a neighbour need not be clickable: the selected tab often
    is not."""

    def labelled(o: CrawlElement) -> bool:
        label = (o.content_desc or o.text).strip()
        return bool(label) and not _data_text(label)

    if not e.clickable or not (labelled(e) or any(labelled(o) and _contains(e, o) for o in owned)):
        return False
    x1, y1, x2, y2 = e.bounds
    top = min((o.bounds[1] for o in owned), default=0)
    bottom = max((o.bounds[3] for o in owned), default=0)
    if x2 <= x1 or y2 <= y1 or e.center[1] < top + 0.8 * (bottom - top):
        return False
    beside = sorted(
        o.center[0]
        for o in owned
        if labelled(o) and y1 <= o.center[1] <= y2 and (o.bounds[2] <= x1 or o.bounds[0] >= x2)
    )
    columns: List[int] = []  # an icon and its caption are one column: centres half a control apart are two
    for x in beside:
        if not columns or x - columns[-1] >= (x2 - x1) / 2:
            columns.append(x)
    return len(columns) >= 2


def _in_bottom_row(e: CrawlElement, owned: Sequence[CrawlElement]) -> bool:
    """Whether ``e`` is in a bottom navigation bar's row (:func:`_in_bottom_bar`) — the selected
    tab too, which the bar often makes not clickable: an item beside the bar's tabs."""
    return _in_bottom_bar(e, owned) or (
        e.parent >= 0 and any(o is not e and o.parent == e.parent and _in_bottom_bar(o, owned) for o in owned)
    )


def _tab_name(el: ElementDef) -> str:
    """What a tab shows ("card"), however its locator finds it on each page (``Card`` by its
    accessibility id on Markets, by name and type beside a "Card" quick action on Home): its
    label, else the last part of its id (``tabBar.home`` -> "home"), else the text its locator
    finds it by (a Compose item's caption)."""
    shown = (t.strip() for s in el.sources for t in (s.content_desc, s.text) if t.strip() and not _data_text(t))
    ids = (s.resource_id.strip() for s in el.sources if s.resource_id.strip())
    name = next(shown, "") or re.split(r"[./:]", next(ids, ""))[-1] or el.label or el.selector.value
    return name.strip().lower()


# A count inside a label: "On My iPhone 404 unread Expanded", "Today 14 unread" — not a position ("Tab 1 of 4").
_COUNT_IN = re.compile(r"\b\d[\d.,]*\s+(?!of\b)[a-z]+")


def _data_text(text: str) -> bool:
    """Whether a shown text is a value (an amount, a count, a date, a relative time, a symbol —
    :func:`_looks_like_data`), a label carrying a count ("On My iPhone 404 unread Expanded": the
    next run counts others) or a paragraph carrying a value ("... 700 BCE to 1644 CE")."""
    return (
        _looks_like_data(text)
        or is_relative_time(text)
        or bool(_COUNT_IN.search(text))
        or (_has_data_digits(text) and _looks_verbose(text))
    )


def _located_by_data(e: CrawlElement, sel: Selector, shown: AbstractSet[str] = frozenset()) -> bool:
    """Whether a text (no control) is found by the value it shows — an iOS ``€4,820.55`` whose
    accessibility id is its value, "Updated 11 minutes ago", or the record a list's item opened its
    screen on (``shown``: "AAPL" heading the asset tapped): the next run shows another, so the
    locator finds nothing, and a name built from it (``e_4_820_55``, ``aapl``) names nothing. A
    value with an id of its own (``home.totalBalance``) is located, and named, by the id."""
    if e.clickable:
        return False
    if any(t and _data_text(t) and t in sel.value for t in (e.text.strip(), e.content_desc.strip())):
        return True
    # On iOS a heading's name is its text too (the navigation bar "AAPL").
    return any(t and t in shown and t in sel.value for t in (e.text.strip(), e.content_desc.strip(), e.resource_id))


# The layout ids Android and its libraries give the frame around an app's content — a dialog's
# panels (AlertDialog), a bottom sheet's frame (Material), a search view's parts (AppCompat). The app
# drew none of them, a user sees none of them as a thing, and no test checks one.
_FRAMEWORK_LAYOUT_IDS = frozenset(
    {
        "parentPanel",
        "topPanel",
        "title_template",
        "contentPanel",
        "customPanel",
        "buttonPanel",
        "scrollIndicatorUp",
        "scrollIndicatorDown",
        "coordinator",
        "container",
        "design_bottom_sheet",
        "search_bar",
        "search_edit_frame",
        "search_mag_icon",
        "search_plate",
        "submit_area",
    }
)


# An Android row's on/off control, by its widget class, and the word prose names it by.
_ROW_TOGGLES = {
    "CheckBox": "checkbox",
    "Switch": "switch",
    "SwitchCompat": "switch",
    "SwitchMaterial": "switch",
    "RadioButton": "radio button",
    "ToggleButton": "toggle",
}
# The ids that name only the widget a toggle is (``android:id/checkbox``, a preference's
# ``switch_widget``), lower-cased with "_" dropped: they say nothing of what it turns on.
_WIDGET_IDS = {"checkbox", "check", "switch", "switchwidget", "toggle", "radio", "radiobutton", "togglebutton"}


def _row_toggle_label(e: CrawlElement, owned: Sequence[CrawlElement], elements: Sequence[CrawlElement]) -> str:
    """How prose names an unlabelled Android on/off control whose id names only its widget
    (``checkbox``): after the row it sits in — "Lock queue checkbox" for the checkbox of the "Lock
    queue" menu item. The row is the nearest element around it holding one label (its own text or
    content-desc, no value); a row with several, or none, leaves it unnamed (empty)."""
    word = _ROW_TOGGLES.get(e.class_name.split(".")[-1])
    rid = e.resource_id.split("/")[-1].replace("_", "").lower()
    if word is None or (e.text or e.content_desc).strip() or rid not in _WIDGET_IDS:
        return ""
    i, steps = e.parent, 0
    while 0 <= i < len(elements) and steps < 4:
        labels = {
            label
            for o in owned
            if _inside(elements[i], o, elements)
            for label in [(o.content_desc or o.text).strip()]
            if label and not _data_text(label)
        }
        if labels:
            return f"{labels.pop()} {word}" if len(labels) == 1 else ""
        i, steps = elements[i].parent, steps + 1
    return ""


def _named(
    e: CrawlElement, platform: str, owned: Sequence[CrawlElement], elements: Sequence[CrawlElement]
) -> Tuple[str, str]:
    """(key stem, label) of a page element: as :func:`_element_key` and :func:`_label` name it, but
    an unlabelled Android row toggle after its row (:func:`_row_toggle_label`): "Lock queue
    checkbox", ``lock_queue_checkbox`` — never just its widget's id, "checkbox"."""
    base, label = _element_key(e, platform, owned), _label(e, platform, owned)
    row = _row_toggle_label(e, owned, elements) if platform != "ios" else ""
    if row:
        return _words_upto(re.sub(r"[^0-9a-z_]", "", snake(row)), 30) or base, row
    return base, label


def _framework_layout(e: CrawlElement) -> bool:
    """Whether ``e`` is a frame Android or a library drew around the app's content
    (:data:`_FRAMEWORK_LAYOUT_IDS`) — no control, no text: never a locator of the page."""
    return (
        not e.clickable
        and not (e.text or e.content_desc).strip()
        and e.resource_id.split("/")[-1] in _FRAMEWORK_LAYOUT_IDS
    )


def _redundant(e: CrawlElement, owned: Owned, elements: Sequence[CrawlElement], chrome: Chrome) -> bool:
    """Whether ``e`` is a locator no test needs: the text inside an element that reads the same
    (the "Queue" text of the Queue tab, selected or not — the tab is the element), or layout every
    screen has (``drawer_layout``, ``main_content_view``: no control, no text, an id most screens
    share)."""
    if e.clickable:
        return False
    label = (e.text or e.content_desc).strip()
    if not label:
        return not e.scrollable and ("id", e.resource_id.strip()) in chrome
    return any(_inside(o, e, elements) and (o.content_desc or o.text).strip() == label for o in owned)


Screens = List[Tuple[List[CrawlElement], str]]  # recorded screens: (what a locator searches there, platform)


def _other_screens(result: CrawlResult, app_package: str, states: List[str]) -> Callable[[], Screens]:
    """The recorded screens of every page but the one holding ``states``, read on first use."""
    read: List[Screens] = []

    def screens() -> Screens:
        if not read:
            owned = [(_owned(s, app_package), s.platform) for fp, s in result.screens.items() if fp not in states]
            read.append([([*o, *o.hidden], platform) for o, platform in owned])
        return read[0]

    return screens


def _heading_in_place(e: CrawlElement, sel: Selector, owned: Owned, platform: str, others: Screens) -> bool:
    """Whether a text whose words alone prove nothing — they are crawl chrome, as the "Home" tab's
    label is on every screen — proves its page through the locator that scopes it to its own
    container (``//*[@resource-id="toolbar"]//*[@text="Home"]``: the title, not the tab): that
    locator finds it alone here and nothing on any other page's recorded screen. Never a control,
    an item of a bar, chrome on every screen (a Back) or the value an adjustable control is set to."""
    if e.clickable or not (e.text.strip() or e.content_desc.strip()):
        return False
    if _is_universal_chrome(e) or shows_adjusted_value(e, owned):
        return False
    if any(o.class_name.removeprefix("XCUIElementType") in _BAR_CLASSES and _contains(o, e) for o in owned):
        return False
    if not resolves_to(sel, e, [*owned, *owned.hidden], platform):
        return False
    for elements, other_platform in others:
        hits = resolve(sel, elements, other_platform)
        if hits is None or hits:
            return False
    return True


def _ambiguous_layout(e: CrawlElement, sel: Selector, owned: Owned, platform: str) -> bool:
    """Whether ``e`` is layout — no control, no text — whose locator finds several elements on its
    screen (a bottom navigation's five ``navigation_bar_item_icon_view``): a lookup returns the first,
    and nothing a test does is about it."""
    if e.clickable or e.text.strip() or e.content_desc.strip():
        return False
    hits = resolve(sel, [*owned, *owned.hidden], platform)
    return hits is not None and len(hits) > 1


def _unique(
    e: CrawlElement, sel: Selector, owned: Owned, platform: str, elements: Sequence[CrawlElement]
) -> Optional[Selector]:
    """A locator that finds ``e`` and nothing else on its screen (the recorded page source, hidden
    nodes too): ``sel`` when it does, else ``sel`` inside the nearest container with a locator of
    its own that tells them apart (``//*[@resource-id="toolbar"]//*[@text="Home"]`` — the title,
    not the "Home" tab), else None — also when it finds nothing there. A locator finding several
    returns the first: a test on it checks or taps whichever that is. One the matcher cannot
    evaluate (positional) stands."""
    searched = [*owned, *owned.hidden]
    hits = resolve(sel, searched, platform)
    if hits is None or len(hits) == 1:
        return sel
    if not hits:
        return None  # it finds nothing in the very source it was built from (a label's trailing space)
    for outer in sorted((o for o in owned if o.resource_id.strip() and _inside(o, e, elements)), key=_area_of):
        own = selector_for(outer, owned, platform)
        if own is None or not resolves_to(own, outer, searched, platform):
            continue
        scoped = replace(
            sel,
            strategy=SelectorStrategy.XPATH,
            value=f"//*[{_xpath_condition(own, platform)}]//*[{_xpath_condition(sel, platform)}]",
            fallbacks=[],
        )
        if resolves_to(scoped, e, searched, platform):
            return scoped
    return None


def _index_items(
    coll: ElementDef,
    found: _Collection,
    owned: Owned,
    platform: str,
    items: Dict[tuple, Tuple[str, Optional[int]]],
    row_items: Dict[Tuple[str, str], Set[Tuple[str, int]]],
) -> None:
    """Record, for one state's list (``found``) of a page's collection (``coll``), which item each
    of its crawled elements is or is in: on ``coll`` (:attr:`ElementDef.indexes`), by the element
    itself (``items``: :attr:`PageDef.items`) and by its crawl locator (``row_items``)."""
    for e in owned:
        index = found.index_of.get(id(e))
        if index is None:
            continue
        coll.indexes[id(e)] = index
        # The same element recorded at another index in another state names no item.
        known = items.setdefault(_node(e), (coll.key, index))
        if known != (coll.key, index):
            items[_node(e)] = (known[0], None)
        row_sel = selector_for(e, owned, platform)
        if row_sel is not None:
            row_items.setdefault(_sel_key(row_sel), set()).add((coll.key, index))


def _varying_labels(result: CrawlResult, app_package: str, states: List[str]) -> Set[Tuple[str, str]]:
    """The crawl locators (:func:`_sel_key`) of a page's elements whose label differs between its
    states — the symbol field of an asset's detail reads "Apple Inc." on one, "NVIDIA Corp." on
    another: it shows the record, so its label names nothing."""
    labels: Dict[Tuple[str, str], Set[str]] = {}
    for fp in states:
        screen = result.screens[fp]
        owned = _owned(screen, app_package)
        for e in owned:
            sel = selector_for(e, owned, screen.platform)
            if sel is not None:
                labels.setdefault(_sel_key(sel), set()).add(_label(e, screen.platform, owned))
    return {key for key, seen in labels.items() if len(seen) > 1}


def _build_pages(result: CrawlResult, app_package: str) -> Tuple[List[PageDef], Dict[str, PageDef]]:
    """One PageDef per logical screen with locatable elements, plus a fingerprint -> page map. The
    states of one screen (:func:`screen_union.analyze`) make one page holding the locators of all
    of them: Markets on Watchlist and on Stocks is MarketsPage, with both lists' rows."""
    pages: List[PageDef] = []
    by_fp: Dict[str, PageDef] = {}
    chrome = _chrome(result, app_package)  # what most screens share names none of them
    # Grouped with analyze's own chrome (read in a fixed order), so the pages do not depend on
    # the order the crawl met its screens in, and are the groups its tests pin.
    analysis = _analyze(result, app_package)
    names = _page_names(result, app_package, chrome, analysis)
    persistent = persistent_chrome(result, app_package, chrome)
    # Per page: the states each of its elements was found on, so its identity is one every state shows.
    found_on: Dict[int, Set[str]] = {}
    members: Dict[str, List[str]] = {}
    data: Set[int] = set()  # the crawled elements that are a list's data items (:func:`_data_items`)
    for group in _page_groups(result, app_package, analysis, chrome):
        elements: List[ElementDef] = []
        by_locator: Dict[Tuple[str, str], ElementDef] = {}
        taken: Set[str] = set()
        aliases: Dict[Tuple[str, str], Tuple[str, Optional[int]]] = {}
        items: Dict[tuple, Tuple[str, Optional[int]]] = {}
        # Per crawl locator of an element in a list: every (collection, item index) it was on.
        row_items: Dict[Tuple[str, str], Set[Tuple[str, int]]] = {}
        varying = _varying_labels(result, app_package, group)
        others = _other_screens(result, app_package, group)
        for fp in group:
            screen = result.screens[fp]
            owned = _owned(screen, app_package)
            assertable = _assertable(owned, chrome)
            # The record a list's item opened this screen on, when its root id names the screen
            # (an asset's detail headed "AAPL"); a heading repeating a row's name ("Today") still names it.
            shown = _row_data(result, app_package, fp) if _item_root(result, app_package, fp, chrome) else set()
            data |= _data_items(owned)
            # A list's data items are one collection each (:func:`_collections`), never a locator per row.
            lists, listed = _collections(screen, owned, screen.platform)
            data |= listed
            for c in lists:
                coll = by_locator.get(_sel_key(c.selector))
                if coll is None:
                    role = "tap" if any(item.clickable for item in c.items) else "text"
                    coll = ElementDef(
                        key=_unique_key(c.key, taken), selector=c.selector, role=role, label=c.label, collection=True
                    )
                    elements.append(coll)
                    by_locator[_sel_key(c.selector)] = coll
                    found_on[id(coll)] = set()
                coll.sources += c.items
                found_on[id(coll)].add(fp)
                _index_items(coll, c, owned, screen.platform, items, row_items)
            for e in owned:
                # A build badge is build metadata, not part of any page: never a locator, never tapped.
                if (
                    id(e) in listed
                    or _is_build_badge(e)
                    or _redundant(e, owned, screen.elements, chrome)
                    or _framework_layout(e)
                ):
                    continue
                crawled = selector_for(e, owned, screen.platform)
                if (
                    crawled is None
                    or _located_by_data(e, crawled, shown)
                    or _ambiguous_layout(e, crawled, owned, screen.platform)
                ):
                    continue
                role = _role(e)
                # A check proves only what its locator finds alone and finds on no chrome.
                proved = proven(crawled, e, owned, screen.platform, persistent) if assertable(e) else None
                checks = proved is not None and not shows_adjusted_value(e, owned)
                sel = _unique(e, proved or crawled, owned, screen.platform, screen.elements)
                if sel is None:
                    if not e.clickable:
                        continue  # a text no locator singles out ("Markets" the title and the tab)
                    # A control the crawl may have tapped stays drivable, but a check on a locator
                    # that is not its alone proves nothing.
                    sel, checks = proved or crawled, False
                elif not checks and _sel_key(sel) != _sel_key(proved or crawled):
                    checks = _heading_in_place(e, sel, owned, screen.platform, others())
                same = by_locator.get(_sel_key(sel))
                if same is not None:
                    # One locator is one element of the page, whatever else it found (a wrapper and
                    # its label, a heading and its nav bar, the same control in another state): a
                    # second name for it is noise.
                    same.role = "tap" if "tap" in (same.role, role) else same.role
                    same.assertable = same.assertable and checks
                    same.sources.append(e)
                    found_on[id(same)].add(fp)
                    if _sel_key(crawled) != _sel_key(sel):
                        aliases.setdefault(_sel_key(crawled), (same.key, None))
                    continue
                # Two elements sharing a label (a header and the button under it) must BOTH stay
                # drivable — dropping one silently deletes every step that targets it. Unique in
                # the PascalCase the JVM/JS/C# methods use too: "tier_2" and "tier2" are both Tier2.
                base, label = _named(e, screen.platform, owned, screen.elements)
                if _sel_key(crawled) in varying and e.resource_id.strip():
                    # It shows each record's own ("Apple Inc.", "NVIDIA Corp."): named, and found, by its id.
                    base = label = _ident(e.resource_id.strip().split("/")[-1])
                    sel = replace(sel, fallbacks=[f for f in sel.fallbacks if not _shown_in(f, e)])
                scope = ios_scope(e, owned) if sel.value.endswith(f"]//XCUIElementType{e.class_name}") else None
                if scope is not None:  # located through its Toggle (an inner switch): named after it too
                    base = f"{_element_key(scope, 'ios', owned)}_{snake(e.class_name)}"
                    label = f"{_label(scope, 'ios', owned)} {e.class_name.lower()}"
                if pascal(base) in taken and (_in_tab_bar(e, owned) or _in_bottom_row(e, owned)):
                    base = f"{base}_tab"  # the Card tab beside a "Card" quick action: tap_card_tab, not tap_card_3
                key = _unique_key(base, taken)
                elements.append(
                    ElementDef(
                        key=key,
                        selector=sel,
                        role=role,
                        label=label,
                        assertable=checks,
                        sources=[e],
                        tab=_in_tab_bar(e, owned) or _in_bottom_bar(e, owned),
                        transient=_in_empty_state(e, owned, screen.elements),
                    )
                )
                by_locator[_sel_key(sel)] = elements[-1]
                found_on[id(elements[-1])] = {fp}
                if _sel_key(crawled) != _sel_key(sel):  # a crawl step on it still finds it
                    aliases.setdefault(_sel_key(crawled), (key, None))
        if not elements:
            continue
        if all(el.transient for el in elements if el.assertable):
            for el in elements:  # nothing to check outside it: that "empty state" is the screen itself
                el.transient = False
        head = group[0]
        owned = _owned(result.screens[head], app_package)
        stem, title, _name, _page = names[head]
        root = _screen_root(owned, chrome)
        root_id = root.resource_id if root is not None and _root_title(owned, chrome) else ""
        for sel_key, on in row_items.items():
            first = min(on)
            aliases[sel_key] = first if len(on) == 1 else (first[0], None)  # a row's locator: the list's
        page = PageDef(
            name=stem,
            title=title,
            elements=elements,
            fingerprint=head,
            root_id=root_id,
            aliases=aliases,
            items=items,
            states=list(group),
        )
        pages.append(page)
        members[page.name] = group
        by_fp.update({fp: page for fp in group})

    _choose_identities(pages, members, found_on, data, result)
    return pages, by_fp


def _choose_identities(
    pages: List[PageDef],
    members: Dict[str, List[str]],
    found_on: Dict[int, Set[str]],
    data: Set[int],
    result: CrawlResult,
) -> None:
    """Set each page's identity (and mark the elements every other page shows too).

    ``members``: each page's states; ``found_on``: the states each element was found on;
    ``data``: the crawled elements that are a list's data items; ``result``: the crawl, whose
    recorded page sources an identity must find nothing in off its page."""
    # Identity: an element whose locator resolves on this page and on no other the crawl saw
    # (never shared chrome such as a logo or app bar, which is on screen before a tap too —
    # asserting it passes even when the tap navigated nowhere). Proved by RESOLVING the locator
    # in every other page's recorded page source (hidden nodes too: a navigation bar still in the
    # tree under a sheet layered over its page counts), not only by comparing locator strings:
    # ``//*[@name="Today" and @label="Today"]`` is no other page's locator, yet it finds the
    # "Today" row of the Feeds list. Its fallbacks that resolve elsewhere are dropped, so
    # self-healing cannot bind it to a look-alike on another screen — the guarantee
    # graph._non_advance_anchor gives a "the form did not advance" check. Prefer the page title;
    # never rest on a positional/fragile locator, nor on one that also finds a hidden node (a
    # covered screen under a sheet): the driver may return that one, and it is never displayed —
    # selector_for scores such a locator below the assertion bar.
    for page in pages:  # what each element's page was found showing it (see _assert_call)
        for el in page.elements:
            el.states = set(found_on[id(el)])
    values = {p.name: {s.value for e in p.elements for s in [e.selector, *e.selector.fallbacks]} for p in pages}
    snapshots = _snapshots(result)
    for page in pages:
        others = [values[p.name] for p in pages if p is not page]
        elsewhere: Set[str] = set().union(*others)
        for e in page.elements:
            e.everywhere = len(others) >= 2 and all(e.selector.value in other for other in others)
        alone, held = _alone_on(page, members, result, elsewhere, snapshots), _held(page)
        # Never an error message: it is the bug, and the page must still be recognised once
        # the bug is fixed and the message is gone.
        # Nor one found by a value it shows (:func:`_located_by_value`), nor a list's data item
        # (:func:`_data_items`: transaction t01 is gone once the account has newer ones), nor a
        # busy indicator (:func:`is_busy`: the spinner is gone once the page has loaded), nor an
        # element tagged with an item's index (:func:`_indexed_tag`: ``newsResourceCard:2`` is
        # another card once the feed changes). And it is on every state of the page: the "Frozen"
        # badge proves the Card page only while the card is frozen.
        distinctive = [
            e
            for e in page.elements
            if e.label
            and e.assertable
            and not e.collection
            and not is_generic_error(e.label)
            and not _located_by_value(e)
            and not any(id(source) in data or is_busy(source) or _indexed_tag(source) for source in e.sources)
            and found_on[id(e)] == set(members[page.name])
            and _identity_selector(e.selector, _proves(e, alone, held)) is not None
        ]
        # The screen's own root first (``portfolio.root``), then its title; an empty state's content
        # (a "Welcome" panel, "No saved updates") last: it is gone once the account holds data, and
        # the page is still that page.
        pool = sorted(distinctive, key=lambda e: _identity_rank(e, page))
        page.identity = pool[0].key if pool else None
        if pool:
            crawled, chosen = pool[0].selector, _identity_selector(pool[0].selector, _proves(pool[0], alone, held))
            assert chosen is not None  # it is in ``distinctive``
            pool[0].selector = chosen
            if _sel_key(crawled) != _sel_key(pool[0].selector):  # a crawl step on it still finds it
                page.aliases.setdefault(_sel_key(crawled), (pool[0].key, None))


def _recorded_sources(screen: CrawlScreen) -> List[CrawlElement]:
    """Everything a locator searches in one recorded page source: its elements and the nodes it
    carries off screen (the page a sheet is layered over, its navigation bar still in the tree)."""
    return [*screen.elements, *screen.hidden]


def _snapshots(result: CrawlResult) -> Dict[str, List[List[CrawlElement]]]:
    """Per screen, the elements of each scrolled or swiped snapshot the crawl recorded of it — but
    never one that is another recorded screen (its fingerprint is that screen's): a pop-up the
    crawl "scrolled" by dismissing it recorded the page beneath, which is not the pop-up's."""
    recorded = {fp: {fp, _fingerprint(s.elements, ios=s.platform == "ios")} for fp, s in result.screens.items()}
    out: Dict[str, List[List[CrawlElement]]] = {}
    for fp, screen in result.screens.items():
        others = set().union(*(keys for key, keys in recorded.items() if key != fp))
        out[fp] = [
            state.elements
            for state in screen.extra_states
            if _fingerprint(state.elements, ios=screen.platform == "ios") not in others
        ]
    return out


def _alone_on(
    page: PageDef,
    members: Dict[str, List[str]],
    result: CrawlResult,
    elsewhere: Set[str],
    snapshots: Dict[str, List[List[CrawlElement]]],
) -> Callable[[Selector], bool]:
    """Whether a locator proves ``page``: it is no other page's locator (``elsewhere``), and it
    finds exactly one element on each of the page's own states and nothing in any other page's
    recorded page sources (:func:`_recorded_sources`, and its scrolled and swiped ``snapshots``) —
    which a locator the matcher cannot evaluate (a Flutter finder) is not held to."""
    own = set(members[page.name])
    mine = [(_recorded_sources(s), s.platform) for fp, s in result.screens.items() if fp in own]
    # Another page's scrolled or swiped snapshots count too: the kit's wait scrolls to find an
    # element, so a heading below another page's fold is found on that page all the same.
    theirs = [
        (elements, s.platform)
        for fp, s in result.screens.items()
        if fp not in own
        for elements in [_recorded_sources(s), *snapshots[fp]]
    ]

    def alone(sel: Selector) -> bool:
        if sel.score < _ASSERTABLE_SCORE or sel.value in elsewhere:
            return False
        here = [resolve(sel, elements, platform) for elements, platform in mine]
        there = [resolve(sel, elements, platform) for elements, platform in theirs]
        if any(hits is None for hits in here + there):
            return True
        return all(hits is not None and len(hits) == 1 for hits in here) and not any(there)

    return alone


def _held(page: PageDef) -> Set[str]:
    """What the fields of ``page`` hold on its recorded states: a hint, or what the crawl typed
    (the "test" a search was made for)."""
    return {s.text.strip() for e in page.elements if e.role == "input" for s in e.sources if s.text.strip()}


def _proves(e: ElementDef, alone: Callable[[Selector], bool], held: AbstractSet[str]) -> Callable[[Selector], bool]:
    """Whether a tier of ``e``'s locator proves its page (``alone``) — never one built from what a
    field holds: not the field's own hint or typed value (a search field's "Search" hint, the
    query typed over it), nor another element that echoes what a field of the page holds
    (``held``) inside its own words — the navigation bar a search titles "Search: test" reads
    otherwise once the test types something else, or before it types at all."""
    own = {s.text.strip() for s in e.sources if s.text.strip()} if e.role == "input" else set()
    return lambda tier: (
        not any(value in tier.value for value in own)
        and not any(_echoes(tier.value, value) for value in held)
        and alone(tier)
    )


def _echoes(words: str, value: str) -> bool:
    """Whether ``words`` carry ``value`` as a whole word or phrase inside longer text ("Search:
    test" carries "test"; "Search" itself does not echo a field whose hint is "Search")."""
    return words != value and re.search(rf"(?<!\w){re.escape(value)}(?!\w)", words) is not None


def _identity_rank(e: ElementDef, page: PageDef) -> int:
    """How strongly ``e`` proves ``page`` (lower is stronger): its root id, its title, anything
    else, an empty state's content."""
    if page.root_id and any(s.resource_id == page.root_id for s in e.sources):
        return 0
    if e.transient:
        return 3
    return 1 if e.label == page.title else 2


def _identity_selector(sel: Selector, alone: Callable[[Selector], bool]) -> Optional[Selector]:
    """An identity's locator: the first of ``sel``'s tiers that proves its page alone (``alone``) —
    the text pinned to its id (``//*[@resource-id="emptyViewTitle" and @text="Type a query to
    search"]``) when the id is on another page too — with only the fallbacks that do as well, so
    self-healing never lands on another page; None when no tier does. When the tier is found by
    its text alone, the fallback that pins that text to its id leads (``//*[@resource-id=
    "titleLabel" and @text="Episodes"]``): the same words on a control of another page in another
    app state ("Episodes" on Home's button once a podcast is subscribed) must not prove this page,
    so the bare text is no tier of it."""
    every = [replace(sel, fallbacks=[]), *sel.fallbacks]
    tiers = [t for t in every if alone(t)]
    if not tiers:
        return None
    first, kept = tiers[0], tiers[1:]
    if first.strategy is SelectorStrategy.TEXT:
        pinned = next(
            (f for f in kept if f.strategy is SelectorStrategy.XPATH and "@resource-id=" in f.value),
            None,
        ) or _pinned_text(first, every, alone)
        if pinned is not None:
            rest = [f for f in kept if f is not pinned and f.strategy is not SelectorStrategy.TEXT]
            return replace(pinned, fallbacks=rest, description=sel.description)
    return replace(first, fallbacks=kept, description=sel.description)


def _pinned_text(text: Selector, tiers: List[Selector], alone: Callable[[Selector], bool]) -> Optional[Selector]:
    """The Android text tier ``text`` pinned to the resource id another of the element's tiers
    finds it by (``//*[@resource-id="…:id/emptyViewTitle" and @text="Type a query to search"]``),
    when that proves the page alone — the id alone is on another page too, and the bare text would
    prove this page on any screen that shows the same words; None when the element has no such id."""
    by_id = next((t for t in tiers if t.strategy is SelectorStrategy.ID and ":id/" in t.value), None)
    if by_id is None:
        return None
    value = f"//*[@resource-id={_xpath_literal(by_id.value)} and @text={_xpath_literal(text.value)}]"
    pinned = Selector(SelectorStrategy.XPATH, value, score=by_id.score, description=text.description)
    return pinned if alone(pinned) else None


# The name of an empty state — what a screen shows while it holds no data (``welcomeContainer``,
# ``bookmarks:empty``, ``emptyView``, ``no_results``), read as words of the id's own last part
# (:func:`_empty_state`): the ``welcome.`` of ``welcome.signIn`` names its screen, not a state of it.
_EMPTY_STATE_NAME = re.compile(r"(?:^|_)(?:empty|welcome|zero_state|no_(?:results?|items?|data|content))(?:_|$)")


# An id tagging an element with its item's index (``newsResourceCard:2``, ``topic_3``): the
# element is the list's Nth item, whichever record that is when the test runs.
_INDEXED_TAG = re.compile(r"[:_.\-]\d+$")


def _indexed_tag(e: CrawlElement) -> bool:
    """Whether ``e``'s id is an item's index (:data:`_INDEXED_TAG`) — never an Android framework
    id's own number (``android:id/text1``), which follows no separator."""
    return bool(_INDEXED_TAG.search(e.resource_id.strip().split("/")[-1]))


def _empty_state(o: CrawlElement) -> bool:
    """Whether ``o`` is an empty state's container by its id (``_EMPTY_STATE_NAME``) — never a
    control, whose id names what it does (``emptyCart``, ``empty_trash``)."""
    name = re.split(r"[./:]", o.resource_id.strip())[-1]
    return bool(name) and not o.clickable and bool(_EMPTY_STATE_NAME.search(snake(name)))


def _in_empty_state(e: CrawlElement, owned: Sequence[CrawlElement], elements: Sequence[CrawlElement]) -> bool:
    """Whether ``e`` is an empty state's container (:func:`_empty_state`) or inside one."""
    return any(_empty_state(o) and (o is e or _inside(o, e, elements)) for o in owned)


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


def _ios_tab_locators(pages: List[PageDef], result: CrawlResult) -> None:
    """Locate an iOS tab bar's items by their label inside the tab bar: a SwiftUI tab button is named
    by its label for the first moments after a launch ("Card") and by its identifier from then on
    (``tabBar.card``) while its label stays "Card" — so a locator on either name finds it only in the
    state the crawl happened to read it in. The label locator must find exactly that tab on every
    state of the page the crawl recorded; the locators the crawl read stay behind it, with every
    name the same tab was read by on another page, and still resolve a crawl step on it."""
    names: Dict[str, Set[str]] = {}  # tab -> every identifier the crawl read it by
    for page in pages:
        for el in page.elements:
            if el.tab:
                names.setdefault(_tab_name(el), set()).update(s.resource_id.strip() for s in el.sources)
    for page in pages:
        states = [result.screens[fp] for fp in page.states]
        if not states or any(screen.platform != "ios" for screen in states):
            continue
        for el in page.elements:
            label = next((s.content_desc.strip() for s in el.sources if s.content_desc.strip()), "")
            if not el.tab or el.key == page.identity or not label:
                continue
            kind = el.sources[0].class_name.removeprefix("XCUIElementType")
            xpath = (
                '//*[@type="XCUIElementTypeTabBar"]'
                f'//*[@label={_xpath_literal(label)} and @type="XCUIElementType{kind}"]'
            )
            by_label = Selector(SelectorStrategy.XPATH, xpath, score=0.9, description=el.selector.description)
            hits = [resolve(by_label, _recorded_sources(screen), "ios") for screen in states]
            if any(found is None or len(found) != 1 for found in hits):
                continue
            tiers = [replace(el.selector, fallbacks=[]), *el.selector.fallbacks]
            tiers += [
                Selector(SelectorStrategy.ACCESSIBILITY_ID, name, score=0.9, description=el.selector.description)
                for name in sorted(names[_tab_name(el)] - {t.value for t in tiers})
                if name
            ]
            page.aliases.setdefault(_sel_key(el.selector), (el.key, None))
            el.selector = replace(by_label, fallbacks=tiers)


def _wire_navigation(result: CrawlResult, app_package: str, by_fp: Dict[str, PageDef]) -> None:
    """Record, per tappable element, the page its tap opens — so ``tap_x()`` can return the
    next page object, the way a hand-written POM chains pages. Only real taps: a ``probe``
    (a form submitted invalid to reach its error state) and a ``gate`` (the synthetic auth
    crossing) are not what tapping the control does, and the tap that hit a defect's error
    screen is the bug (its ``defect`` test), not navigation.

    A tap on a list's item is recorded per item (``targets``): one feed's row opens that feed. A
    collection whose items all opened one page navigates there whichever item is tapped."""
    defect_edges = _defect_edges(result)
    for transition in result.transitions:
        if getattr(transition, "kind", "tap") != "tap":
            continue
        located = _tap_located(result, app_package, by_fp, transition)
        if located is not None:
            located[1].enters.add(transition[2])  # a test tapping it reaches that state, defect or not
        if tuple(transition) in defect_edges:
            continue
        tapped = _tapped(result, app_package, by_fp, transition)
        if tapped is None:
            continue
        _src, el, index, dst = tapped
        if index is not None and index not in el.targets:
            el.targets[index] = dst.name
            el.target_states[index] = transition[0]
        elif el.navigates_to is None:
            el.navigates_to = dst.name
    pages = list({id(p): p for p in by_fp.values()}.values())
    for page in pages:
        for el in page.elements:
            if el.collection and len(set(el.targets.values())) == 1:
                el.navigates_to = next(iter(el.targets.values()))
            # Every tap the crawl made on it kept the app on this page: a segment, a toggle, a
            # refused form. One it never made (or that left) is no evidence of staying.
            el.stays = el.navigates_to is None and not el.targets and bool(el.enters) and el.enters <= set(page.states)
    _wire_tabs(pages)


def _wire_tabs(pages: List[PageDef]) -> None:
    """A tab bar is the app's own navigation: its tab opens one page whichever page shows the bar.
    Where the crawl tapped a tab on other pages only, ``tap_x()`` still returns the page it opened
    there — never the page it is tapped on, whose methods a chained call would then run on another
    screen. A tab is the same tab by what it shows (:func:`_tab_name`), whatever locator tells it
    apart on each page. A tab the crawl never tapped opens the one page titled as the tab
    ("Home"). The tab of the very page it is on keeps that page (``stays``). With no such page, or
    several, where the tab leads is not known, and ``tap_x()`` returns no page."""
    opens: Dict[str, Set[str]] = {}
    for page in pages:
        for el in page.elements:
            if el.tab and el.navigates_to:
                opens.setdefault(_tab_name(el), set()).add(el.navigates_to)
    titled: Dict[str, Set[str]] = {}
    for page in pages:
        titled.setdefault(page.title.strip().lower(), set()).add(page.name)
    for page in pages:
        names = Counter(_tab_name(el) for el in page.elements if el.tab)
        for el in page.elements:
            if not el.tab or el.navigates_to is not None or names[_tab_name(el)] > 1:
                continue  # two tabs of one page named alike are not told apart: no guess
            known = opens.get(_tab_name(el)) or titled.get(_tab_name(el), set())
            if len(known) == 1 and page.name not in known:
                el.navigates_to = next(iter(known))
            elif known == {page.name}:
                el.stays = True  # this very page's tab: tapping it keeps the page
    _alias_tabs(pages)


def _alias_tabs(pages: List[PageDef]) -> None:
    """A crawl step on a tab finds that tab on whichever page shows it: the locator the crawl tapped
    it by on one page (``tabBar.markets``) is an alias of the same tab on every other page — the
    Markets tab Home located as "Markets" — so a step tapping it from Home is a step on Home, never
    on the Markets page it was recorded on elsewhere."""
    keys: Dict[str, Set[Tuple[str, str]]] = {}
    for page in pages:
        for el in page.elements:
            if el.tab:
                own = {k for k, (key, _index) in page.aliases.items() if key == el.key}
                keys.setdefault(_tab_name(el), set()).update({_sel_key(el.selector), *own})
    for page in pages:
        names = Counter(_tab_name(el) for el in page.elements if el.tab)
        for el in page.elements:
            if el.tab and names[_tab_name(el)] == 1:
                for key in sorted(keys[_tab_name(el)]):
                    if page.locate(key) is None:
                        page.aliases[key] = (el.key, None)


def _tapped(
    result: CrawlResult, app_package: str, by_fp: Dict[str, PageDef], transition: Any
) -> Optional[Tuple[PageDef, ElementDef, Optional[int], PageDef]]:
    """The page a tap happened on, its element the tap's locator finds (and the item's index, in a
    collection) and the page it opened — None for a tap that stays on its page, touches no element
    of it, or is on a list's item the crawl's record does not single out. In a list the tapped
    element itself says which item it was (:meth:`PageDef.item_at`): its locator may find every
    row ("Follow interest") or another row in another state."""
    src, dst = by_fp.get(transition[0]), by_fp.get(transition[2])
    if src is None or dst is None or src is dst:
        return None
    located = _tap_located(result, app_package, by_fp, transition)
    return (src, located[1], located[2], dst) if located is not None else None


def _tap_located(
    result: CrawlResult, app_package: str, by_fp: Dict[str, PageDef], transition: Any
) -> Optional[Tuple[PageDef, ElementDef, Optional[int]]]:
    """The page a recorded tap happened on and its element the tap's locator finds (and the item's
    index, in a collection) — wherever the tap led, its own page included. None when it touches no
    element of the page, or a list's item the crawl's record does not single out."""
    from_fp, element, _to_fp = transition
    src = by_fp.get(from_fp)
    if src is None:
        return None
    screen = result.screens[from_fp]
    found = src.item_at(element)
    if found is None:
        sel = selector_for(element, _owned(screen, app_package), screen.platform)
        found = src.locate(_sel_key(sel)) if sel is not None else None
    if found is None or (found[0].collection and found[1] is None):
        return None
    return src, found[0], found[1]


def _defect_taps(result: CrawlResult, app_package: str, by_fp: Dict[str, PageDef]) -> Dict[Tuple[str, str], str]:
    """(page, element) -> the defect's error page that tap opened. Not navigation (see
    :func:`_wire_navigation`), but a test taking it is on that error page, not still where it tapped."""
    out: Dict[Tuple[str, str], str] = {}
    for edge in _defect_edges(result):
        tapped = _tapped(result, app_package, by_fp, edge)
        if tapped is not None:
            out.setdefault((tapped[0].name, tapped[1].key), tapped[3].name)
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
    for el in entry.elements:
        if not any(id(s) in shown for s in el.sources):
            continue
        for index, target in _taps_to_pages(el, entry.fingerprint):
            dst = next(p for p in pages if p.name == target)
            label = readable_label(el) or el.key
            what = label if index is None else f"item {index + 1} of {label}"
            sc = Scenario(
                name=f"{el.key}_opens_{snake(dst.name)}",
                description=f"On {entry.title}, tapping {what} opens {dst.title}.",
                calls=[
                    Call(entry.name, "tap", el.key, None if index is None else str(index)),
                    Call(dst.name, "is_displayed"),
                ],
                group=dst.name,
                arrival=True,
            )
            if dst.identity is None:
                sc.calls, sc.skip = [], _unprovable(dst, entry)
                skipped.append(sc)
                continue
            out.append(sc)
    return out


# The way a finger moves to make each recorded gesture (Transition.kind): a pager's next page
# comes in from the right (the finger moves left); a scroll that opened a screen brought what is
# below up into view (the finger moves up).
_FINGER = {"swipe": "left", "scroll": "up"}


def _swipe_scenarios(
    result: CrawlResult,
    app_package: str,
    pages: List[PageDef],
    by_fp: Dict[str, PageDef],
    reached: AbstractSet[str],
    skipped: List[Scenario],
) -> List[Scenario]:
    """The pages behind a swipe: an onboarding pager the app opens on ("Swipe left to continue"),
    a scroll that opened another screen. The test cases walk taps only, so a page the crawl reached
    only through a gesture gets no test from them. Each page no other scenario reaches (``reached``)
    and that the crawl's record reaches from the launch screen through a swipe gets its shortest
    recorded way there — every swipe and tap of it, as the crawl made them — and then its identity
    check. A page with no identity goes to ``skipped`` with the reason."""
    if not pages:
        return []
    entry = pages[0]
    defects = _defect_edges(result)
    ways: Dict[str, Tuple[List[Call], bool]] = {entry.fingerprint: ([], False)}  # state -> (calls, swiped)
    queue = deque([entry.fingerprint])
    while queue:
        fp = queue.popleft()
        calls, swiped = ways[fp]
        for t in result.transitions:
            kind = getattr(t, "kind", "tap")
            if t[0] != fp or t[2] in ways or t[2] not in by_fp or tuple(t) in defects:
                continue
            if kind in GESTURE_KINDS:
                call = Call(by_fp[fp].name, "swipe", value=_FINGER[kind], reaches=t[2])
            elif kind == "tap" and (located := _tap_located(result, app_package, by_fp, t)) is not None:
                call = Call(located[0].name, "tap", located[1].key, None if located[2] is None else str(located[2]))
            else:
                continue
            ways[t[2]] = ([*calls, call], swiped or kind in GESTURE_KINDS)
            queue.append(t[2])
    out: List[Scenario] = []
    for page in pages:
        swiped_ways = [ways[fp][0] for fp in page.states if fp in ways and ways[fp][1]]
        if page.name in reached or not swiped_ways:
            continue
        sc = Scenario(
            name=f"swiping_reaches_{snake(page.name)}",
            description=f"Swiping as the crawl did from the start reaches {page.title}.",
            calls=[*min(swiped_ways, key=len), Call(page.name, "is_displayed")],
            group=page.name,
        )
        if page.identity is None:
            sc.calls, sc.skip = [], _unprovable(page, entry)
            skipped.append(sc)
            continue
        out.append(sc)
    return out


def _taps_to_pages(el: ElementDef, state: str) -> List[Tuple[Optional[int], str]]:
    """The taps on ``el`` that open another page, as (item index — None for no collection —, page):
    a list's first item that opened each page, tapped on the page's ``state`` the test starts on
    (item 2 of Stocks' list is another record on Watchlist)."""
    if not el.collection:
        return [(None, el.navigates_to)] if el.navigates_to else []
    first: Dict[str, int] = {}
    for index, target in sorted(el.targets.items()):
        if el.target_states.get(index) == state:
            first.setdefault(target, index)
    return [(index, target) for target, index in first.items()]


def _unprovable(page: PageDef, entry: PageDef) -> str:
    """Why a test cannot prove it reached ``page``, which has no identity. Advice to add an id
    only when the screen lacks one: with its own root id the app already has the hook, and the
    gap is Mobiscout's. A root it shares with the entry is the entry's, still in the tree
    beneath a sheet or overlay — not its own."""
    own_root = page.root_id if page.root_id != entry.root_id else ""
    if own_root:
        return (
            f"The {screen_name(page.title)} already has its own root id `{own_root}`, but Mobiscout found nothing "
            "on it that tells it apart from the other screens it mapped, so it cannot prove the tap arrived "
            "there. This is a Mobiscout limitation, not a missing id in the app."
        )
    return (
        f"Nothing on the {screen_name(page.title)} is distinctive enough to prove the tap arrived there; "
        "give the screen an accessibility id or a unique title."
    )


def _unbuilt(missing: str, unproven: Optional[PageDef], entry: PageDef, unsure: str = "") -> str:
    """Why a flow case was not built: a page it must check has no identity (``unproven``), a
    control it acts on has no locator (``missing``), it taps an item of a list (``unsure``) and the
    crawl's record does not say which, or nothing it reaches can be checked."""
    if unproven is not None:
        return _unprovable(unproven, entry)
    if unsure:
        return (
            f"It taps an item of the '{unsure}' list, but the crawl's record of that tap does not say which "
            "item it was, so the test cannot tap the same one."
        )
    if missing:
        return (
            f"'{missing}' has no stable locator on any screen the crawl mapped, so the steps after it "
            "cannot be driven; give it an accessibility id."
        )
    return "Nothing it reaches is stable enough to check, so it would pass without testing anything."


def _ends_unchecked(calls: List[Call], unchecked: str) -> bool:
    """Whether a case's last steps go unverified because a check it makes after them could not
    be made (``unchecked``): actions follow the last check made."""
    return bool(unchecked) and len(_through_last_check(calls)) < len(calls)


def _prove_end(calls: List[Call], unchecked: str, current: Optional[PageDef]) -> bool:
    """Prove where a case's last steps lead when the check it makes after them could not be made
    (:func:`_ends_unchecked`) but the page they lead to is known (``current``; None after a tap the
    crawl never saw lead anywhere — no check may claim it stayed) and has an identity: its identity
    check is appended to ``calls``. Whether it was."""
    if current is None or not _ends_unchecked(calls, unchecked) or current.identity is None:
        return False
    calls.append(Call(current.name, "is_displayed"))
    return True


def _back_elsewhere(backed: PageDef, checked: PageDef) -> str:
    """Why a case checking ``checked`` after Back was not built: on the way the test gets there,
    Back returns to ``backed`` — the screen it came from — so the check would fail on a working app."""
    return (
        f"After Back it checks the {screen_name(checked.title)}, but on the way this test gets there Back returns to "
        f"{backed.title}, the screen it came from; the crawl saw Back reach {checked.title} only from elsewhere."
    )


def _unchecked_end(check: str) -> str:
    """Why a flow case was not built though its first steps could be: the check it ends on
    (``check``) is on no page, or proves nothing there, so nothing proves where its last steps
    lead — cut to the steps before them, it would be another, shorter test under this one's name."""
    return (
        f"Its last check, '{check}', is nothing a page can check (it is on no screen the crawl mapped as a page, "
        "or it shows there only now and then), so nothing proves where its last steps lead."
    )


def _pages_by_locator(pages: List[PageDef]) -> Dict[Tuple[str, str], List[PageDef]]:
    """Per crawl locator (:func:`_sel_key`): the pages that locate it (:meth:`PageDef.locate`)."""
    on_pages: Dict[Tuple[str, str], List[PageDef]] = {}
    for p in pages:
        for key in [*(_sel_key(e.selector) for e in p.elements), *p.aliases]:
            if p not in on_pages.setdefault(key, []):
                on_pages[key].append(p)
    return on_pages


def _tap_call(
    page: PageDef,
    el: ElementDef,
    index: Optional[int],
    by_name: Dict[str, PageDef],
    defect_taps: Dict[Tuple[str, str], str],
) -> Tuple[Call, Optional[PageDef]]:
    """A crawled tap as a page call — on item ``index`` of a list, when it is one — and the page
    it leaves on screen: where the crawl saw that item, or the element, lead, a defect's error
    page (:func:`_defect_taps`), the same page where the crawl saw the tap keep it there
    (``ElementDef.stays``), else None: where it leads is not known."""
    target = el.targets.get(index, "") if index is not None else ""
    dest = target or el.navigates_to or defect_taps.get((page.name, el.key), "")
    after = by_name.get(dest, page) if dest else (page if el.stays else None)
    return Call(page.name, "tap", el.key, None if index is None else str(index)), after


@dataclass
class _Walk:
    """The screen states the crawl's taps lead through, to spot a detour (:func:`_flow_scenarios`):
    ``taps`` — (state, element key, item index) -> the state the tap led to; ``page_of`` — each
    state's page; ``controls`` — what each state offers to tap, as the crawl read it."""

    taps: Dict[Tuple[str, str, Optional[int]], str]
    page_of: Dict[str, str]
    controls: Dict[str, FrozenSet[Tuple[str, str, str, str]]]

    def start(self, calls: List[Call], marks: List[Tuple[Optional[str], int]], state: str) -> Optional[int]:
        """Where a detour that ended in ``state`` began: the earliest call after which only taps were
        made, from a state offering just what ``state`` offers — a filter turned on and off again
        leaves the screen as it was — or None when there is none."""
        for k in range(len(calls)):
            began = marks[k][0]
            if (
                began is not None
                and began != state
                and all(c.op == "tap" for c in calls[k:])
                and self.controls.get(began) == self.controls.get(state)
            ):
                return k
        return None

    def landing(self, state: str, page: PageDef, step: Step) -> Optional[str]:
        """The state the crawl saw ``step``'s tap lead to from ``state`` (a state of ``page``), or None."""
        found = page.locate(_sel_key(step.selector)) if step.selector is not None else None
        if found is None:
            return None
        el, index = found
        return self.taps.get((state, el.key, _item_index(page, el, index, step)))


@dataclass
class _Route:
    """The screen states a case's taps lead through, as the crawl's record has them (``walk``; None:
    a journey, whose every tap is what it is about), so a detour back to a state can be dropped."""

    walk: Optional[_Walk]
    state: Optional[str]  # the state on screen now; None once the record no longer says
    marks: List[Tuple[Optional[str], int]] = field(default_factory=list)  # per call: (state, history depth)
    before: Tuple[Optional[str], int] = (None, 0)
    landed: Optional[str] = None  # where the next tap leads, when a detour before it was dropped
    backed: Optional[PageDef] = None  # the page Back returned to, until the test acts again

    def mark(self, calls: List[Call], history: List[PageDef]) -> None:
        """Note, for the calls the last step made, where they began; then where the next one begins."""
        self.marks.extend([self.before] * (len(calls) - len(self.marks)))
        self.before = (self.state, len(history))

    def shortcut(
        self, calls: List[Call], history: List[PageDef], page: PageDef, step: Step, by_name: Dict[str, PageDef]
    ) -> Tuple[PageDef, bool]:
        """(the page ``step`` acts on, whether a detour was dropped): before a tap, the detour that led
        back to a screen as it was (:meth:`_Walk.start`) goes from ``calls`` and ``history``, and the
        tap is made on the page the detour began on; otherwise ``page``."""
        self.landed = None
        if step.action is not ActionType.TAP or self.walk is None or self.state is None or step.selector is None:
            return page, False
        k = self.walk.start(calls, self.marks, self.state)
        began = by_name.get(self.walk.page_of.get(self.marks[k][0] or "", "")) if k is not None else None
        if k is None or began is None or began.locate(_sel_key(step.selector)) is None:
            return page, False
        self.landed = self.walk.landing(self.state, page, step)
        self.state, depth = self.marks[k]
        del calls[k:], self.marks[k:], history[depth:]
        self.before = (self.state, depth)
        return began, True

    def misplaced(self, step: Step, page: PageDef) -> str:
        """Why ``step`` cannot be built (:func:`_back_elsewhere`): a check after Back on another page
        than the one Back returns to on this way — else ''. An action ends what Back said."""
        if step.action in (ActionType.TAP, ActionType.TYPE):
            self.backed = None
        if step.action is ActionType.ASSERT and self.backed is not None and page is not self.backed:
            return _back_elsewhere(self.backed, page)
        return ""

    def tapped(self, el: ElementDef, index: Optional[int], after: PageDef, by_name: Dict[str, PageDef]) -> PageDef:
        """Follow a tap on ``el``: the state it leads to, and the page on screen after it — ``after``,
        unless the tap is the one a dropped detour led to, which leads where the crawl saw it lead."""
        if self.walk is None:
            return after
        self.state = self.landed or self.walk.taps.get((self.state or "", el.key, index))
        return by_name.get(self.walk.page_of.get(self.landed or "", ""), after)


def _walk(result: CrawlResult, app_package: str, by_fp: Dict[str, PageDef]) -> _Walk:
    """The crawl's taps between screen states, and what each state offers (see :class:`_Walk`)."""
    taps: Dict[Tuple[str, str, Optional[int]], str] = {}
    for transition in result.transitions:
        if getattr(transition, "kind", "tap") != "tap":
            continue
        located = _tap_located(result, app_package, by_fp, transition)
        if located is not None:
            taps.setdefault((transition[0], located[1].key, located[2]), transition[2])
    controls = {
        fp: frozenset((e.class_name, e.resource_id, e.text, e.content_desc) for e in screen.elements if e.clickable)
        for fp, screen in result.screens.items()
    }
    return _Walk(taps, {fp: page.name for fp, page in by_fp.items()}, controls)


def _flow_scenarios(
    cases: List[TestCase],
    pages: List[PageDef],
    skipped: Optional[List[Scenario]] = None,
    defect_taps: Optional[Dict[Tuple[str, str], str]] = None,
    walk: Optional["_Walk"] = None,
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
    :func:`_defect_taps`) moves the test to the defect's error page.

    Nor does a case take a detour (``walk``: the screen states its taps lead through): taps that
    lead away and back to a screen state already showing the control the case taps next — a filter
    turned on and off again — are dropped. A journey keeps its every tap: they are what it is about."""
    if not pages:
        return []
    entry = pages[0]
    by_name = {p.name: p for p in pages}
    on_pages = _pages_by_locator(pages)

    out: List[Scenario] = []
    for case in cases:
        current = entry
        history: List[PageDef] = []  # pages a navigating tap left, for Back to return to
        last_asserted: Optional[PageDef] = None
        acted = entry  # the page the last tap/entry happened on
        proven: Optional[PageDef] = entry  # the page a check proved on screen since the last move
        produced: Optional[PageDef] = None  # the page the last tap or entry acted on and stayed on
        calls: List[Call] = []
        ok, asserted = True, False
        missing, unproven, unsure = "", None, ""
        unchecked = ""  # a check of the case no page call could make since the last one made
        misplaced = ""  # why a check after Back is about another page than the one Back returns to
        route = _Route(None if case.name.startswith("journey") else walk, entry.fingerprint)
        lost = False  # the last action was a tap the crawl never saw lead anywhere: where it is, is not known
        for step in case.steps:
            route.mark(calls, history)
            if step.action is ActionType.LAUNCH:
                current, history, proven, produced, lost = entry, [], entry, None, False
                route.state, route.backed = entry.fingerprint, None
                continue
            if step.action is ActionType.BACK:
                calls.append(Call(current.name, "back"))
                current, proven, produced, lost = (history.pop() if history else entry), None, None, False
                route.state, route.backed = None, current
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
                unchecked = step.selector.description or step.selector.value
                continue
            page, cut = route.shortcut(
                calls, history, current if current in candidates else candidates[0], step, by_name
            )
            proven, produced = (None, None) if cut else (proven, produced)  # tapped where a dropped detour began
            misplaced = route.misplaced(step, page)
            found = page.locate(_sel_key(step.selector))
            assert found is not None  # every candidate page locates it
            el, index = found
            index = _item_index(page, el, index, step)
            missing, unsure = _no_item_call(el, index, step)
            if missing or unsure or misplaced:
                ok = False
                break
            if step.action in (ActionType.TAP, ActionType.TYPE):
                acted = page
            if step.action is ActionType.TAP:
                tap, after = _tap_call(page, el, index, by_name, defect_taps or {})
                current = route.tapped(el, index, after or page, by_name)
                lost = after is None and current is page  # neither the element nor the walk says where
                calls.append(tap)
                produced = page if current is page else None
                if current is not page:
                    history.append(page)
                    proven = None
            elif step.action is ActionType.TYPE:
                calls.append(Call(page.name, "enter", el.key, step.text or ""))
                current = produced = page
                lost = False
                route.state = None  # typed into: no longer a state the crawl's record walks from
            elif step.action is ActionType.ASSERT:
                call = _assert_call(page, el, step, produced is page)
                if call is None:
                    unchecked = step.selector.description or step.selector.value
                    continue
                checks = _on_proven_page(page, proven, call)
                if checks is None:
                    ok, unproven = False, page
                    break
                asserted, unchecked, lost = True, "", False
                current = last_asserted = proven = page
                calls.extend(checks)
        if ok and not asserted and current.identity is None:
            unproven = current  # its one check was data (no locator): what could prove the page
        proved_end = ok and _prove_end(calls, unchecked, None if lost else current)
        asserted, last_asserted = asserted or proved_end, current if proved_end else last_asserted
        ends_unchecked = ok and asserted and _ends_unchecked(calls, unchecked)
        if not ok or not asserted or ends_unchecked:
            if skipped is not None:
                reason = misplaced or (
                    _unchecked_end(unchecked) if ends_unchecked else _unbuilt(missing, unproven, entry, unsure)
                )
                group = (unproven or current).name
                skipped.append(
                    Scenario(snake(case.name) or "scenario", _sentence(case.description or case.name), [], group)
                )
                skipped[-1].skip = reason
            continue
        calls = _still_here(_checks_once(_through_last_check(calls)), by_name)
        name, description = _named_for_page(
            snake(case.name) or "scenario", _sentence(case.description or case.name), last_asserted or current
        )
        description = _state_described(name, description, calls, last_asserted or current)
        out.append(
            Scenario(
                name=name,
                description=description,
                calls=calls,
                group=(last_asserted or current).name,
                arrival=case.name.startswith(_ARRIVAL_CASES),
            )
        )
    return out


_STATE_CASE = "_screen_shows_expected_controls"  # to_codegen's per-screen case: "<title>_screen_shows_..."


def _named_for_page(name: str, description: str, page: PageDef) -> Tuple[str, str]:
    """A screen's state case named after the page it checks — ``asset_screen_shows_expected_controls``
    on the Asset page, not after the record the crawl saw it show (``aapl_...``, the IR's name from
    the screen's heading). A page with no title of its own ("Screen 3") keeps the IR's name."""
    slug = _slug(page.title).removesuffix("_screen")  # "Configure home screen": one "screen", not two
    if not name.endswith(_STATE_CASE) or re.fullmatch(r"Screen \d+", page.title) or not slug:
        return name, description
    if name == f"{slug}{_STATE_CASE}":
        return name, description
    return f"{slug}{_STATE_CASE}", _sentence(f"The {slug.replace('_', ' ')} screen shows its expected controls")


def _state_described(name: str, description: str, calls: List[Call], page: PageDef) -> str:
    """A screen's state case that first taps a control of that very page (a segment, a toggle)
    checks the state the tap shows, and says so — "The markets screen shows its expected controls
    after tapping stocks segment" — so the cases of two states of one page do not read the same."""
    taps = [c for c in calls if c.op == "tap" and c.page == page.name and c.element is not None]
    if not re.search(rf"{_STATE_CASE}(?:_\d+)?$", name) or not taps:
        return description
    tapped = page.element(taps[-1].element or "")
    return _sentence(f"{description.rstrip('.')} after tapping {readable_label(tapped)}")


def _item_index(page: PageDef, el: ElementDef, index: Optional[int], step: Step) -> Optional[int]:
    """The item of collection ``el`` a step acts on: the row of the element the crawl tapped
    (``Step.element``), whatever else its locator finds — else ``index``, what its locator says."""
    item = page.item_at(step.element) if el.collection else None
    return item[1] if item is not None and item[0] is el else index


def _no_item_call(el: ElementDef, index: Optional[int], step: Step) -> Tuple[str, str]:
    """Why a step on a list's item makes no page call, as (``missing``, ``unsure``) for
    :func:`_unbuilt`: a field inside a row (no page method types into one item), or a tap the
    crawl's record does not say the item of. ("", "") when it does make one."""
    if not el.collection:
        return "", ""
    if step.action is ActionType.TYPE:
        return (step.selector.description or step.selector.value) if step.selector else el.key, ""
    if step.action is ActionType.TAP and index is None:
        return "", el.label or el.key
    return "", ""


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


def _assert_call(page: PageDef, el: ElementDef, step: Step, produced: bool = False) -> Optional[Call]:
    """An ASSERT step as the page call that checks it — None when it cannot be checked soundly.

    An element only some of the page's states show (``el.states``) is checked only when the test
    put the page in its state itself (``produced``: its last tap was on this page and stayed on
    it — a segment picked, a form submitted). Otherwise the state is whatever the app holds when
    the test arrives (an onboarding passed, a search made before), and the page's identity is what
    proves it.

    A step whose locator the graph stripped of fallbacks (the non-advance / back anchor: unique
    to its screen) claims "THIS screen is on display". The page element's self-healing chain
    would weaken that into "something like it is on display", which the next screen can
    satisfy — so it is proven by the page's identity (unique by locator, see _build_pages),
    or not at all."""
    if not el.assertable:
        return None  # another screen shows it just the same: it proves nothing here
    state_bound = bool(el.states) and not produced and not set(page.states) <= el.states
    if (el.transient or state_bound) and step.assertion in (None, AssertionType.VISIBLE):
        # An empty state proves the page only while it holds no data, a state's own element only in
        # that state: the page's identity proves it always.
        return Call(page.name, "is_displayed") if page.identity is not None else None
    if state_bound:
        return None  # its value, or its absence, holds in some of the page's states only
    if el.collection:
        # A list's item proves the list shows items; its value, or its absence, is data.
        return Call(page.name, "has", el.key) if step.assertion in (None, AssertionType.VISIBLE) else None
    if step.assertion is AssertionType.NOT_VISIBLE:
        return Call(page.name, "lacks", el.key)
    if step.assertion is AssertionType.TEXT_EQUALS and step.expected is not None:
        return Call(page.name, "text_is", el.key, step.expected)
    if step.assertion is AssertionType.ENABLED:
        return Call(page.name, "is_enabled", el.key)
    exact = step.selector is not None and not step.selector.fallbacks and bool(el.selector.fallbacks)
    if el.key == page.identity or (exact and page.identity is not None):
        return Call(page.name, "is_displayed")
    if exact or el.everywhere:
        return None  # an element every page shows (a bottom bar's label) proves nothing about this one
    return Call(page.name, "has", el.key)


_ACTIONS = {"tap", "enter", "back", "swipe"}


def _through_last_check(calls: List[Call]) -> List[Call]:
    """``calls`` up to the last check: an action after it is never verified (nor is any, with none)."""
    last = max((i for i, c in enumerate(calls) if c.op not in _ACTIONS), default=-1)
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
    _ios_tab_locators(pages, result)
    _wire_navigation(result, app_package, by_fp)
    defect_taps = _defect_taps(result, app_package, by_fp)

    unique: List[Tuple[Scenario, tuple]] = []
    seen_sigs: Set[tuple] = set()
    from framework.crawler.graph import defect_cases, robustness_form_cases  # lazy: graph imports the crawler

    # The app must survive too-long input and special characters (whatever it does with them).
    skipped: List[Scenario] = []
    walk = _walk(result, app_package, by_fp)
    robustness = [
        _no_record_after_input(sc, pages)
        for sc in _flow_scenarios(robustness_form_cases(result, app_package), pages, skipped, defect_taps, walk)
    ]
    defects: List[Scenario] = []
    for case, evidence in defect_cases(result, app_package):
        for sc in _flow_scenarios([case], pages, skipped, defect_taps):
            sc.defect = evidence
            defects.append(sc)
    launch = result.screens[pages[0].fingerprint].elements if pages else []
    navigation = _navigation_scenarios(pages, skipped, launch)
    # Only a defect test may visit a defect's error screen: any other test there asserts the bug.
    defect_pages = {by_fp[fp].name for fp in _defect_screens(result) if fp in by_fp}
    flows = navigation + _flow_scenarios(model.cases, pages, skipped, defect_taps, walk) + robustness + defects
    reached = {c.page for sc in flows for c in sc.calls}
    flows += _swipe_scenarios(result, app_package, pages, by_fp, reached, skipped)
    for sc in flows:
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
        busy={model.platform.value: busy_xpath(result, model.platform.value)},
    )


def _no_record_after_input(sc: Scenario, pages: List[PageDef]) -> Scenario:
    """A robustness scenario without its taps on a record after it typed: the input filters the
    records the crawl saw (300 x's into a search leave no "Manton Reece" row to tap), so such a tap
    would fail the test on an app that survived. What it checks is that the app is still running."""
    by_name = {p.name: p for p in pages}
    typed: Set[str] = set()
    kept: List[Call] = []
    for call in sc.calls:
        el = by_name[call.page].element(call.element) if call.op == "tap" and call.element else None
        if el is not None and call.page in typed and (el.collection or _looks_verbose(el.label)):
            continue
        if call.op == "enter":
            typed.add(call.page)
        kept.append(call)
    sc.calls = kept
    return sc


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
