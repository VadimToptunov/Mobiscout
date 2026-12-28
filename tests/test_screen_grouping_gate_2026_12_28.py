"""One logical screen per page: state variants, the screen beneath and volatile text fold in.

Regressions from the 2026-12-28 live gates, each rebuilt as a minimal synthetic dump:

* the fingerprint (``parse.parse_screen``) leaves out what is the moment the screen was read in:
  the currency an amount is in, the iOS keyboard and its window, a scroll indicator's page count,
  XCUITest host nodes it reports one dump and not the next, a list row's read/unread prefix, a
  loading indicator, and the Compose screen beneath still in the tree (chaosbank-ios
  EXCHANGE-STATE-SPLIT, netnewswire NNW-11, chaosbank-android SAME-SCREEN-SPLIT-BY-BACKSTACK,
  nowinandroid NIA-11);
* grouping (``screen_union.analyze``) joins states the crawl shows to be one screen: a tap on its
  own control that showed more of it under one root (chaosbank-android
  STATE-VARIANTS-SPLIT-INTO-NUMBERED-SCREENS), a toggle flipped both ways that shows a card,
  the search opened by one control whatever tab it highlights (NIA-11), and a state the crawl
  already recorded on another fingerprint (antennapod AP-8).
"""

import pytest

from framework.codegen.framework_model import screen_names
from framework.crawler.models import CrawlElement, CrawlResult, CrawlScreen, ExtraState, Transition
from framework.crawler.parse import parse_screen
from framework.crawler.screen_union import analyze

PKG = "com.x"
FULL = (0, 0, 1080, 2220)


@pytest.fixture(autouse=True)
def _heuristic_only(monkeypatch):
    monkeypatch.setenv("MOBISCOUT_ML_AUTOTRAIN", "0")
    monkeypatch.setenv("MOBISCOUT_ML_MODEL", "/nonexistent.pkl")


# --- iOS dumps -----------------------------------------------------------------------------------


def _x(kind, name="", label="", value="", frame=(0, 0, 402, 874), visible="true", children=""):
    x, y, w, h = frame
    return (
        f'<XCUIElementType{kind} type="XCUIElementType{kind}" name="{name}" label="{label}" value="{value}" '
        f'x="{x}" y="{y}" width="{w}" height="{h}" enabled="true" visible="{visible}">{children}'
        f"</XCUIElementType{kind}>"
    )


def _app(*children, app_visible="true"):
    return _x("Application", "ChaosBank", "ChaosBank", visible=app_visible, children="".join(children))


def _exchange(symbol="€", pages="1 page", nav_bar=True, keyboard=False):
    """The Exchange sheet: selling ``symbol``'s currency, its scroll indicator reading ``pages``,
    the navigation bar reported or not, the keyboard up or not."""
    title = _x("Button", "Cancel", "Cancel", frame=(20, 92, 77, 36)) + _x(
        "StaticText", "Exchange", "Exchange", "Exchange", (162, 99, 78, 22)
    )
    head = _x("NavigationBar", "Exchange", frame=(0, 88, 402, 54), children=title) if nav_bar else title
    form = "".join(
        [
            _x("StaticText", "Sell", "Sell", "Sell", (36, 179, 22, 16)),
            _x("Button", "exchange.sellCurrency", "EUR" if symbol == "€" else "USD", frame=(319, 178, 47, 18)),
            _x("StaticText", symbol, symbol, symbol, (36, 210, 15, 29)),
            _x("TextField", "exchange.amountField", "", "0.00", (59, 210, 307, 29)),
            _x("StaticText", f"Balance {symbol}4,820.55", f"Balance {symbol}4,820.55", "", (36, 253, 107, 15)),
            _x("Button", "exchange.executeButton", "Exchange", frame=(20, 540, 362, 50)),
            _x("Other", f"Vertical scroll bar, {pages}", f"Vertical scroll bar, {pages}", "0%", (369, 142, 30, 670)),
        ]
    )
    windows = _x("Window", children=head + _x("ScrollView", frame=(0, 142, 402, 732), children=form))
    if keyboard:
        keys = "".join(_x("Key", k, k, frame=(10 + 40 * i, 640, 36, 42)) for i, k in enumerate("qwerty"))
        windows += _x("Window", children=_x("Keyboard", frame=(0, 600, 402, 274), children=keys))
    return _app(windows)


def test_one_exchange_sheet_is_one_fingerprint_whatever_currency_field_or_snapshot():
    # EXCHANGE-STATE-SPLIT: Exchange, Exchange 8, 9 and 11 were one sheet told apart by the
    # currency picked (€ / $ in its texts), the amount field focused (the keyboard's window, the
    # scroll indicator's page count) and a dump that left the navigation bar out.
    base = parse_screen(_exchange()).fingerprint
    assert base
    assert parse_screen(_exchange(symbol="$")).fingerprint == base
    assert parse_screen(_exchange(pages="2 pages", keyboard=True)).fingerprint == base
    assert parse_screen(_exchange(pages="2 pages", keyboard=True, nav_bar=False)).fingerprint == base


def test_another_sheet_keeps_its_own_fingerprint():
    # What the fingerprint leaves out is the moment, not the screen: a sheet with other controls
    # is still another screen.
    other = _app(_x("Window", children=_x("Button", "transfer.sendButton", "Send", frame=(20, 540, 362, 50))))
    assert parse_screen(other).fingerprint != parse_screen(_exchange()).fingerprint


def _timeline(unread=True, app_visible="true"):
    state = "Unread, " if unread else ""
    row = _x(
        "Cell",
        "",
        f"{state}Manton Reece, For a minor update, 27 Dec 2026",
        frame=(0, 370, 402, 89),
        children=_x("StaticText", "Manton Reece", "Manton Reece", "", (20, 380, 200, 20)),
    )
    return _app(
        _x("Window", children=_x("Table", frame=(0, 142, 402, 700), children=row)),
        app_visible=app_visible,
    )


def test_a_row_read_or_unread_and_the_app_node_reported_or_not_are_one_fingerprint():
    # NNW-11: a timeline row's label leads with its state ("Unread, …"), and XCUITest reported the
    # Application node in one dump and not in the next.
    base = parse_screen(_timeline()).fingerprint
    assert parse_screen(_timeline(unread=False)).fingerprint == base
    assert parse_screen(_timeline(app_visible="false")).fingerprint == base


# --- Android dumps -------------------------------------------------------------------------------


def _node(cls="android.view.View", rid="", text="", desc="", bounds=FULL, clickable=False, children=""):
    x1, y1, x2, y2 = bounds
    return (
        f'<node class="{cls}" resource-id="{rid}" text="{text}" content-desc="{desc}" package="{PKG}" '
        f'clickable="{str(clickable).lower()}" enabled="true" bounds="[{x1},{y1}][{x2},{y2}]">{children}</node>'
    )


def _compose(*children):
    return (
        "<hierarchy>" + _node("androidx.compose.ui.platform.ComposeView", children="".join(children)) + "</hierarchy>"
    )


def _beneath(screen):
    """The top bar of ``screen`` left in the tree, clipped, under the screen pushed over it."""
    title = _node("android.widget.TextView", text=screen.title(), bounds=(143, 121, 561, 132))
    return _node(
        children=_node("android.widget.ScrollView", f"{screen}.root", bounds=(0, 66, 1080, 132), children=title)
    )


def _asset(*beneath):
    asset = _node(
        "android.widget.ScrollView",
        "asset.root",
        bounds=(0, 132, 1080, 2220),
        children=_node("android.widget.TextView", text="BTC", bounds=(55, 187, 1025, 285))
        + _node("android.widget.TextView", "asset.price", "$60,759.68", bounds=(55, 423, 730, 553))
        + _node(rid="asset.sellButton", clickable=True, bounds=(55, 1830, 523, 1978)),
    )
    back = _node(rid="nav.back", clickable=True, bounds=(11, 0, 143, 132))
    return _compose(*beneath, _node(children=back + asset))


def test_a_compose_screen_is_one_fingerprint_whatever_screen_is_left_beneath_it():
    # SAME-SCREEN-SPLIT-BY-BACKSTACK: the asset detail's dump still held markets.root (opened from
    # Markets) or home.root (restored after a re-lock): Asset and BTC, one screen.
    assert parse_screen(_asset(_beneath("markets"))).fingerprint == parse_screen(_asset(_beneath("home"))).fingerprint


def test_a_shell_root_holding_the_screen_still_tells_screens_apart():
    # The top root's ancestors are not beneath it: a shell tagged app.root holds every screen.
    def shell(screen, control):
        inner = _node(
            "android.widget.ScrollView",
            f"{screen}.root",
            children=_node(rid=control, clickable=True, bounds=(0, 500, 1080, 600)),
        )
        return _compose(_node(rid="app.root", children=inner))

    assert (
        parse_screen(shell("home", "home.send")).fingerprint != parse_screen(shell("card", "card.freeze")).fingerprint
    )


def _home_with(*over):
    """Home (``home.root``) and what is drawn over it, in the order drawn."""
    home = _node(
        "android.widget.ScrollView",
        "home.root",
        bounds=(0, 66, 1080, 1934),
        children=_node("android.widget.TextView", text="Home", bounds=(55, 100, 500, 180))
        + _node(rid="home.sendButton", clickable=True, bounds=(55, 500, 1025, 640)),
    )
    return _compose(home, *over)


def _sheet(tag, *buttons):
    rows = "".join(
        _node(rid=f"{tag}.{b}", text=b, clickable=True, bounds=(55, 1450 + 150 * i, 1025, 1580 + 150 * i))
        for i, b in enumerate(buttons)
    )
    return _node(rid=tag, bounds=(0, 1400, 1080, 2220), children=rows)


def test_a_sheet_tagged_like_a_root_drawn_over_the_screen_is_not_the_screen_beneath():
    # A sheet tagged send.root, drawn over Home (after it in the tree) and covering less than half
    # of it, is what the tap opened: a fingerprint of its own, one per sheet.
    home = parse_screen(_home_with()).fingerprint
    send = parse_screen(_home_with(_sheet("send.root", "To contact", "To IBAN"))).fingerprint
    sort = parse_screen(_home_with(_sheet("sort.root", "By date", "By amount"))).fingerprint
    assert len({home, send, sort}) == 3


def test_the_pane_beside_the_screen_is_not_the_screen_beneath():
    # Two panes side by side, the list pane drawn first: it is beside the message pane, not under it.
    def two_pane(folder, *rows):
        items = "".join(
            _node("android.widget.TextView", text=r, bounds=(10, 200 + 120 * i, 530, 300 + 120 * i))
            for i, r in enumerate(rows)
        )
        message = _node("android.widget.TextView", text="Subject", bounds=(550, 200, 1070, 300))
        return _compose(
            _node(rid=f"{folder}.root", bounds=(0, 0, 540, 2220), children=items),
            _node(rid="message.root", bounds=(540, 0, 1080, 2220), children=message),
        )

    inbox = parse_screen(two_pane("inbox", "Inbox", "Alice")).fingerprint
    assert inbox != parse_screen(two_pane("archive", "Archive", "Bob", "Carol")).fingerprint


def test_a_screen_still_loading_is_one_fingerprint_with_the_screen_loaded():
    # NIA-11: the launch dump of For you still showed its loading wheel; the For you tab read later
    # did not. Now in Android and Now in Android 6, one screen.
    feed = _node(rid="forYou:feed", bounds=(0, 242, 1080, 1478)) + _node(
        "android.widget.TextView", text="Done", clickable=True, bounds=(495, 1255, 586, 1305)
    )
    wheel = _node(rid="loadingWheel", desc="Loading for you…", bounds=(480, 286, 601, 407))
    assert parse_screen(_compose(feed, wheel)).fingerprint == parse_screen(_compose(feed)).fingerprint


# --- grouping ------------------------------------------------------------------------------------


def _el(text="", rid="", clk=False, bounds=(0, 200, 1080, 300), cls="android.widget.TextView", desc=""):
    return CrawlElement(
        resource_id=rid, text=text, content_desc=desc, class_name=cls, clickable=clk, bounds=bounds, package=PKG
    )


def _view(rid, clk=True, bounds=(0, 1000, 1080, 1100)):
    return _el(rid=rid, clk=clk, bounds=bounds, cls="android.view.View")


def _result(*screens, edges=()):
    result = CrawlResult()
    for fp, elements, *kwargs in screens:
        result.screens[fp] = CrawlScreen(fp, elements, **(kwargs[0] if kwargs else {}))
    for src, element, dst in edges:
        result.transitions.append(Transition(src, element, dst))
    return result


def _order(limit):
    """The order ticket: Market picked, or Limit picked showing its limit price field."""
    elements = [
        _el(rid="order.root", bounds=(0, 132, 1080, 2220), cls="android.widget.ScrollView"),
        _el("Order · BTC", bounds=(55, 187, 1025, 285)),
        _view("order.side.buy", bounds=(66, 343, 534, 475)),
        _view("order.side.sell", bounds=(545, 343, 1014, 475)),
        _view("order.type.market", bounds=(66, 536, 534, 668)),
        _view("order.type.limit", bounds=(545, 536, 1014, 668)),
        _el("Quantity", bounds=(99, 787, 547, 853)),
    ]
    if limit:
        elements += [
            _el("Limit price", bounds=(99, 938, 678, 1004)),
            _el(
                "61,863.86",
                rid="order.limitPriceField",
                clk=True,
                bounds=(706, 905, 981, 1037),
                cls="android.widget.EditText",
            ),
        ]
    shift = 132 if limit else 0
    return elements + [_view("order.reviewButton", bounds=(55, 1315 + shift, 1025, 1463 + shift))]


def _passcode(error):
    """The passcode gate, and after a wrong passcode: the error pushes the submit button down."""
    shift = 33 if error else 0
    elements = [
        _el(rid="auth.gate", bounds=FULL, cls="android.view.View"),
        _el("Enter passcode", bounds=(302, 793 - shift, 779, 871 - shift)),
        _el(
            rid="auth.passcodeField",
            clk=True,
            bounds=(66, 915 - shift, 1014, 1093 - shift),
            cls="android.widget.EditText",
        ),
    ]
    if error:
        elements.append(_el("Wrong passcode", rid="auth.passcodeError", bounds=(399, 1060, 682, 1126)))
    return elements + [
        _view("auth.passcodeSubmit", bounds=(66, 1126 + shift, 1014, 1274 + shift)),
        _view("auth.biometricButton", bounds=(312, 1296 + shift, 769, 1428 + shift)),
    ]


@pytest.mark.parametrize(
    "first,second,control",
    [(_order(False), _order(True), "order.type.limit"), (_passcode(False), _passcode(True), "auth.passcodeSubmit")],
    ids=["order-limit-shows-its-price", "passcode-shows-its-error"],
)
def test_a_control_of_its_own_that_shows_more_of_a_rooted_screen_makes_a_state_of_it(first, second, control):
    # STATE-VARIANTS-SPLIT-INTO-NUMBERED-SCREENS: Limit showed the limit price field (Order · BTC 12),
    # a wrong passcode showed its error (Enter passcode 9). Each tap was on a control of the
    # screen's own that is still there, and nothing it showed was replaced: one page, two states.
    tapped = next(e for e in first if e.resource_id == control)
    result = _result(("a", first), ("b", second), edges=[("a", tapped, "b")])
    analysis = analyze(result, PKG)
    assert [g.members for g in analysis.groups] == [["a", "b"]]
    assert analysis.report == [
        "joined [a] and [b]: changed in place one way by a control of its own under one root, nothing of it replaced"
    ]
    assert list(screen_names(result, PKG).values()) == [
        screen_names(result, PKG)["a"],
        f"{screen_names(result, PKG)['a']} (state 2)",
    ]


def test_a_tap_that_swaps_what_a_rooted_screen_names_is_no_state_of_it():
    # The guard: one tap from an order ticket to another under order.root that names other things
    # (a confirmation replacing the quantity) is no proof the screen stayed.
    ticket = _order(False)
    confirm = [e for e in ticket if e.text != "Quantity"] + [_el("Order placed", bounds=(99, 787, 547, 853))]
    review = next(e for e in ticket if e.resource_id == "order.reviewButton")
    result = _result(("ticket", ticket), ("confirm", confirm), edges=[("ticket", review, "confirm")])
    assert [g.members for g in analyze(result, PKG).groups] == [["ticket"], ["confirm"]]


def _for_you(card):
    """The For you feed (no root tag), and after a topic is picked: a news card shows."""
    elements = [
        _el("Now in Android", bounds=(334, 115, 747, 192)),
        _el("Headlines", clk=True, bounds=(276, 653, 737, 698)),
        _el(desc="Headlines", clk=True, bounds=(803, 642, 869, 708), cls="android.view.View"),
        _el("Done", clk=True, bounds=(495, 1255, 586, 1305)),
    ]
    if card:
        elements.append(_view("newsResourceCard:2", bounds=(66, 1412, 1014, 1934)))
    return elements


def test_a_topic_toggled_both_ways_that_shows_a_card_is_one_screen():
    # NIA-11: Headlines picked showed a news card (Now in Android 7), picked again hid it. Both
    # taps left the toggle in place; the card is the only control one state adds.
    plain, picked = _for_you(False), _for_you(True)
    result = _result(
        ("plain", plain), ("picked", picked), edges=[("plain", plain[1], "picked"), ("picked", picked[1], "plain")]
    )
    analysis = analyze(result, PKG)
    assert [g.members for g in analysis.groups] == [["plain", "picked"]]
    assert analysis.report == [
        "joined [picked] and [plain]: flipped in place both ways, the controls of one all on the other"
    ]


def _tabs(selected):
    labels = [("For you", 112, 233), ("Saved", 491, 590), ("Interests", 835, 980)]
    return [_el(name, clk=name != selected, bounds=(left, 2068, right, 2109)) for name, left, right in labels]


def _search(selected, recent):
    elements = [
        _el(desc="Back", clk=True, bounds=(33, 154, 99, 220), cls="android.view.View"),
        _el(rid="searchTextField", clk=True, bounds=(176, 110, 1036, 264), cls="android.widget.EditText"),
    ]
    if recent:
        elements.append(_el("Recent searches", bounds=(44, 330, 398, 396)))
    return elements + _tabs(selected)


def test_the_search_opened_from_two_tabs_is_one_screen_whatever_heading_it_shows():
    # NIA-11: Search opened from Saved (titled "Saved" by the selected tab: "Saved 4") and from For
    # you, showing its recent searches ("Recent searches"): one control opened both, one shows all
    # the other does, and both have the one id searchTextField.
    search_icon = _el(desc="Search", clk=True, bounds=(44, 121, 110, 187), cls="android.view.View")
    saved = [_el("Saved", bounds=(458, 115, 623, 192)), search_icon, *_tabs("Saved")]
    for_you = [_el("Now in Android", bounds=(334, 115, 747, 192)), search_icon, *_tabs("For you")]
    result = _result(
        ("saved", saved),
        ("from_saved", _search("Saved", recent=False)),
        ("for_you", for_you),
        ("from_for_you", _search("For you", recent=True)),
        edges=[("saved", search_icon, "from_saved"), ("for_you", search_icon, "from_for_you")],
    )
    analysis = analyze(result, PKG)
    assert analysis.group_of["from_saved"] == analysis.group_of["from_for_you"]
    assert len(analysis.groups) == 3


def _podcast_search(query, results):
    elements = [
        _el(desc="Collapse", clk=True, bounds=(0, 77, 154, 231), cls="android.widget.ImageButton"),
        _el(query or "Search", rid="com.x:id/search_src_text", clk=True, bounds=(286, 104, 948, 203)),
        _el(rid="com.x:id/emptyViewIcon", bounds=(496, 889, 584, 977), cls="android.widget.ImageView"),
    ]
    if not results:
        return elements + [_el("Type a query to search", rid="com.x:id/emptyViewTitle", bounds=(319, 977, 760, 1036))]
    return elements + [
        _el(desc="Clear query", rid="com.x:id/search_close_btn", clk=True, bounds=(948, 88, 1058, 220)),
        _el(
            "Search online",
            rid="com.x:id/actionButton",
            clk=True,
            bounds=(44, 253, 419, 385),
            cls="android.widget.Button",
        ),
        _el(f'No results were found for "{query}"', rid="com.x:id/emptyViewTitle", bounds=(250, 977, 830, 1036)),
    ]


def test_a_state_the_crawl_recorded_on_a_screen_met_again_elsewhere_is_that_screen():
    # AP-8: the crawl typed "by" into Search and recorded its "No results" state on it; back from
    # the online search it offers, that very state was read again as a fingerprint of its own
    # ("by 8"). Its content is the recorded state's, text and place alike: Search, state 2.
    search, again = _podcast_search("", False), _podcast_search("by", True)
    online = [_el("Results by Apple, Podcast Index", rid="com.x:id/search_powered_by", bounds=(587, 1912, 1080, 1978))]
    result = _result(
        ("search", search),
        ("online", online),
        ("again", again),
        edges=[("search", again[4], "online"), ("online", _el(desc="Collapse", clk=True), "again")],
    )
    result.screens["search"].extra_states.append(ExtraState("scroll", _podcast_search("by", True)))
    analysis = analyze(result, PKG)
    assert [g.members for g in analysis.groups] == [["search", "again"], ["online"]]
    assert analysis.report == [
        "joined [again] and [search]: its own content is a state the crawl recorded on the other"
    ]


def test_what_a_gesture_left_behind_on_a_popup_is_no_state_of_it():
    # A scroll on an overflow menu closed it, and the crawl recorded Home beneath as the menu's
    # extra state: it keeps none of the menu's ids, so Home stays Home and the menu its own.
    home = [_el("Home", bounds=(44, 113, 209, 195)), _el(desc="More options", clk=True, bounds=(969, 88, 1080, 220))]
    menu = [_el("Refresh", rid="com.x:id/title", clk=True, bounds=(541, 147, 1025, 206))]
    result = _result(("home", home), ("menu", menu), edges=[("home", home[1], "menu")])
    result.screens["menu"].extra_states.append(ExtraState("scroll", list(home)))
    assert [g.members for g in analyze(result, PKG).groups] == [["home"], ["menu"]]


def test_a_popup_whose_rows_share_ids_with_the_screen_beneath_keeps_apart_from_it():
    # An AppCompat overflow menu's rows are com.x:id/title in com.x:id/content, and so are Home's
    # list rows here. A scroll closed the menu and the crawl recorded Home as its state: its ids
    # are all there, but not where the menu had them. Home stays Home and the menu its own.
    def row(text, top, clk):
        return [
            _el(rid="com.x:id/content", bounds=(497, top, 1069, top + 132), cls="android.widget.LinearLayout"),
            _el(text, rid="com.x:id/title", clk=clk, bounds=(541, top + 36, 1025, top + 95)),
        ]

    more = _el(desc="More options", clk=True, bounds=(969, 88, 1080, 220), cls="android.widget.ImageView")
    home = [_el("Home", bounds=(44, 113, 209, 195)), more, *row("Queue", 400, False), *row("Inbox", 600, False)]
    options = _el(bounds=(497, 111, 1069, 375), cls="android.widget.ListView")
    menu = [options, *row("Refresh", 111, True), *row("Settings", 243, True)]
    result = _result(("home", home), ("menu", menu), edges=[("home", more, "menu")])
    result.screens["menu"].extra_states.append(ExtraState("scroll", list(home)))
    analysis = analyze(result, PKG)
    assert [g.members for g in analysis.groups] == [["home"], ["menu"]]
    # The pop-up is Home's menu, never its first row (AP-16).
    assert screen_names(result, PKG) == {"home": "Home", "menu": "Home menu"}


def test_a_spinner_dropdown_over_its_spinner_keeps_apart_from_the_form():
    # A Spinner and its dropdown rows are all android:id/text1; the first row opens over the
    # Spinner itself. The form recorded as the dropdown's state has one text1, not the rows'.
    spinner = _el("EUR", rid="android:id/text1", clk=True, bounds=(55, 400, 1025, 500))
    form = [_el("Currency", bounds=(55, 300, 500, 380)), spinner]
    dropdown = [
        _el("EUR", rid="android:id/text1", clk=True, bounds=(55, 400, 1025, 500)),
        _el("USD", rid="android:id/text1", clk=True, bounds=(55, 500, 1025, 600)),
    ]
    result = _result(("form", form), ("dropdown", dropdown), edges=[("form", spinner, "dropdown")])
    result.screens["dropdown"].extra_states.append(ExtraState("scroll", list(form)))
    assert [g.members for g in analyze(result, PKG).groups] == [["form"], ["dropdown"]]


def _ios(cls, name="", label="", value="", bounds=(0, 0, 402, 44), parent=-1):
    clickable = cls in ("Button", "SearchField", "Cell")
    return CrawlElement(name, value, label, cls, clickable, bounds, parent=parent)


def _article_search(results):
    """A timeline search (no root tag): the scope bar's segments, the field, and the results."""
    elements = [
        _ios("NavigationBar", "Search: test", bounds=(0, 62, 402, 106)),
        _ios("SegmentedControl", "scopeBar", bounds=(32, 64, 370, 96)),
        _ios("Button", "Here", "Here", bounds=(32, 64, 201, 96)),
        _ios("Button", "All Articles", "All Articles", bounds=(201, 64, 370, 96)),
        _ios("SearchField", "Search Articles", "Search Articles", "test", (16, 511, 325, 549)),
    ]
    if results:
        elements.append(_ios("Table", bounds=(0, 106, 402, 496)))
        for i, (feed, title) in enumerate(
            [("Manton Reece", "A minor update"), ("Six Colors", "SlideTag"), ("Kottke", "Eras")]
        ):
            top = 110 + 88 * i
            day = f"{27 - i} Dec 2026"
            elements.append(_ios("Cell", "", f"{feed}, {title}, {day}", bounds=(0, top, 402, top + 88), parent=5))
            cell = len(elements) - 1
            elements.append(_ios("StaticText", feed, feed, feed, (72, top + 8, 160, top + 26), parent=cell))
            elements.append(_ios("StaticText", day, day, day, (303, top + 8, 382, top + 26), parent=cell))
            elements.append(_ios("StaticText", title, title, title, (72, top + 30, 382, top + 50), parent=cell))
    return elements


def test_a_search_scoped_both_ways_is_one_page_whatever_its_first_result_reads():
    # NNW-11: "All Articles" showed results and "Here" hid them, both taps in place on the scope
    # bar. The results' first row read as the screen's heading ("Manton Reece"), so the states had
    # two titles and stayed apart (scopeBar / scopeBar 5). Pages are titled past their lists' data,
    # and grouping reads titles the same way: one page, two states.
    none, found = _article_search(False), _article_search(True)
    result = CrawlResult(
        screens={"none": CrawlScreen("none", none, "ios"), "found": CrawlScreen("found", found, "ios")}
    )
    result.transitions += [Transition("none", none[3], "found"), Transition("found", found[2], "none")]
    # Named by its bar's title, the query its field holds left out (NNW-12), never "scopeBar".
    assert screen_names(result, "") == {"none": "Search", "found": "Search (state 2)"}
