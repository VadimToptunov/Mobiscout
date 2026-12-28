"""Parent links and extra screen states: crawl data recorded for later grouping, never
part of a screen's identity.

* ``CrawlElement.parent`` is the index of the nearest kept ancestor in the same snapshot.
* ``CrawlScreen.extra_states`` keeps what a scroll revealed and the form after an inline
  rejection, capped per screen.
* Neither changes a fingerprint: the pinned values below were computed by the parser
  before either field existed.
"""

from collections import deque

from framework.crawler import classify as C
from framework.crawler.app_crawler import AppCrawler, _Frame, parse_screen
from framework.crawler.flutter_mode import build_flutter_screen
from framework.crawler.models import MAX_EXTRA_STATES, CrawlResult, ExtraState
from framework.crawler.report import inventory_json
from framework.crawler.webview import build_web_screen

APP = "com.example.app"

# A foreign (system UI) subtree first, then the app's: a bounds-less LinearLayout sits
# between the app's root and its children and must be skipped over.
ANDROID_NESTED = (
    '<hierarchy rotation="0">'
    '<node class="android.widget.FrameLayout" package="com.android.systemui" bounds="[0,0][1080,80]">'
    '<node class="android.widget.TextView" package="com.android.systemui" text="12:00" bounds="[0,0][100,80]"/>'
    "</node>"
    '<node class="android.widget.FrameLayout" package="com.example.app" bounds="[0,80][1080,2000]">'
    '<node class="android.widget.LinearLayout" package="com.example.app">'
    '<node class="android.widget.TextView" package="com.example.app" resource-id="com.example.app:id/title" '
    'text="Accounts" bounds="[0,80][1080,180]"/>'
    '<node class="androidx.recyclerview.widget.RecyclerView" package="com.example.app" '
    'resource-id="com.example.app:id/list" scrollable="true" bounds="[0,180][1080,1800]">'
    '<node class="android.widget.TextView" package="com.example.app" resource-id="com.example.app:id/row" '
    'text="EUR" clickable="true" bounds="[0,180][1080,300]"/>'
    '<node class="android.widget.TextView" package="com.example.app" resource-id="com.example.app:id/row" '
    'text="USD" clickable="true" enabled="false" bounds="[0,300][1080,420]"/>'
    "</node>"
    "</node>"
    "</node>"
    "</hierarchy>"
)

# The bounds-less AppiumAUT root and an invisible container are dropped; the button
# inside the invisible container takes the Application as its parent.
IOS_NESTED = (
    "<AppiumAUT>"
    '<XCUIElementTypeApplication type="XCUIElementTypeApplication" name="Bank" '
    'x="0" y="0" width="390" height="844" visible="true">'
    '<XCUIElementTypeOther type="XCUIElementTypeOther" x="0" y="0" width="390" height="844" visible="false">'
    '<XCUIElementTypeButton type="XCUIElementTypeButton" name="home.send" label="Send" '
    'x="10" y="100" width="100" height="44" visible="true"/>'
    "</XCUIElementTypeOther>"
    '<XCUIElementTypeTable type="XCUIElementTypeTable" name="home.list" '
    'x="0" y="200" width="390" height="600" visible="true">'
    '<XCUIElementTypeCell type="XCUIElementTypeCell" name="home.row" label="EUR" '
    'x="0" y="200" width="390" height="60" visible="true"/>'
    "</XCUIElementTypeTable>"
    "</XCUIElementTypeApplication>"
    "</AppiumAUT>"
)

# Recorded with the parser as it was before ``parent`` / ``extra_states`` existed. The iOS one was
# re-recorded when the fingerprint stopped keying the Application node, which XCUITest reports in
# one dump and not the next (parse._IOS_HOSTS); parent links and extra states still leave it alone.
PINNED_FINGERPRINTS = {
    ANDROID_NESTED: "27bfe9e37d010a6ed15703f32dd8bee7",
    IOS_NESTED: "df268bce5d3b3bc74f6d5c7ebcc8d33b",
}


def test_fingerprints_unchanged():
    for xml, fingerprint in PINNED_FINGERPRINTS.items():
        assert parse_screen(xml).fingerprint == fingerprint


def test_android_parent_is_nearest_kept_ancestor():
    screen = parse_screen(ANDROID_NESTED)
    labels = [e.text or e.resource_id or e.class_name for e in screen.elements]
    assert labels == [
        "android.widget.FrameLayout",
        "12:00",
        "android.widget.FrameLayout",
        "Accounts",
        "com.example.app:id/list",
        "EUR",
        "USD",
    ]
    # The bounds-less LinearLayout is not an element; its children hang off the app root.
    assert [e.parent for e in screen.elements] == [-1, 0, -1, 2, 2, 4, 4]


def test_ios_parent_skips_dropped_nodes():
    screen = parse_screen(IOS_NESTED)
    assert [e.resource_id for e in screen.elements] == ["Bank", "home.send", "home.list", "home.row"]
    assert [e.parent for e in screen.elements] == [-1, 0, 0, 2]


def test_route_b_and_webview_screens_are_flat():
    nodes = [{"i": i, "x": 0, "y": 60 * i, "w": 200, "h": 50, "type": "Text", "text": f"t{i}"} for i in range(3)]
    for xml, _ in (build_web_screen(nodes), build_flutter_screen(nodes)):
        assert [e.parent for e in parse_screen(xml).elements] == [-1, -1, -1]


# --- extra states ------------------------------------------------------------------------


def _list_source(rows):
    return (
        '<hierarchy rotation="0">'
        + "".join(
            f'<node class="android.widget.TextView" resource-id="id/row" text="{r}" clickable="true" '
            f'bounds="[0,{100 * i}][200,{100 * i + 90}]"/>'
            for i, r in enumerate(rows)
        )
        + "</hierarchy>"
    )


class ScrollDriver:
    """A list that shows the next window of rows on every scroll."""

    def __init__(self, windows):
        self.windows = windows
        self.at = 0

    def current_package(self):
        return APP

    def page_source(self):
        return _list_source(self.windows[self.at])

    def scroll(self, direction="down"):
        self.at = min(self.at + 1, len(self.windows) - 1)


def test_scroll_snapshot_is_kept_as_extra_state():
    driver = ScrollDriver([["a", "b"], ["c", "d"]])
    crawler = AppCrawler(driver, APP, max_steps=50)
    base = parse_screen(driver.page_source())
    result = CrawlResult(screens={base.fingerprint: base})

    fresh = crawler._reveal_more(_Frame(base.fingerprint, deque(), set()), False, result)

    assert [e.text for e in fresh] == ["c", "d"]
    assert [(s.kind, [e.text for e in s.elements]) for s in base.extra_states] == [("scroll", ["c", "d"])]
    assert base.fingerprint == parse_screen(driver.page_source()).fingerprint  # same screen, other rows


def test_extra_states_are_capped_and_deduplicated():
    windows = [[f"r{i}", f"r{i}x"] for i in range(MAX_EXTRA_STATES + 3)]
    driver = ScrollDriver(windows)
    crawler = AppCrawler(driver, APP, max_steps=50)
    base = parse_screen(driver.page_source())
    result = CrawlResult(screens={base.fingerprint: base})
    frame = _Frame(base.fingerprint, deque(), set())

    crawler._reveal_more(frame, False, result)
    driver.at -= 1  # the same window again: not stored twice
    crawler._reveal_more(frame, False, result)
    assert len(base.extra_states) == 1
    for _ in range(len(windows)):
        crawler._reveal_more(frame, False, result)

    assert len(base.extra_states) == MAX_EXTRA_STATES
    assert [s.elements[0].text for s in base.extra_states] == [f"r{i}" for i in range(1, MAX_EXTRA_STATES + 1)]


class InlineErrorDriver:
    """A login form whose submit leaves it in place, showing an error in its helper text."""

    def __init__(self, error_text):
        self.error_text = error_text
        self.submitted = False

    def current_package(self):
        return APP

    def page_source(self):
        helper = self.error_text if self.submitted else ""
        return (
            '<hierarchy rotation="0">'
            '<node class="android.widget.EditText" resource-id="id/email" text="" '
            'content-desc="Email" clickable="true" bounds="[0,0][200,60]"/>'
            f'<node class="android.widget.TextView" resource-id="id/helper" text="{helper}" '
            'clickable="false" bounds="[0,60][200,90]"/>'
            '<node class="android.widget.Button" resource-id="id/login" text="Log In" '
            'content-desc="" clickable="true" bounds="[0,100][200,160]"/>'
            "</hierarchy>"
        )

    def tap(self, x, y):
        if 100 <= y <= 160:
            self.submitted = True

    def type_text(self, value):
        pass

    def back(self):
        pass

    def refresh(self):
        return self.page_source()


def test_inline_form_rejection_is_kept_as_probe_state():
    driver = InlineErrorDriver("Invalid email")
    form = parse_screen(driver.page_source())
    result = CrawlResult(screens={form.fingerprint: form})

    assert AppCrawler(driver, APP, max_steps=50)._probe_negative_form(result, form)

    assert list(result.screens) == [form.fingerprint]  # no new screen: the fp did not change
    assert [s.kind for s in form.extra_states] == ["probe"]
    assert "Invalid email" in [e.text for e in form.extra_states[0].elements]


def test_inline_rejection_with_no_visible_change_adds_nothing():
    driver = InlineErrorDriver("")
    form = parse_screen(driver.page_source())
    result = CrawlResult(screens={form.fingerprint: form})

    AppCrawler(driver, APP, max_steps=50)._probe_negative_form(result, form)

    assert form.extra_states == []


# --- report ------------------------------------------------------------------------------


def test_inventory_persists_parent_flags_and_extra_states():
    screen = parse_screen(ANDROID_NESTED)
    screen.extra_states.append(ExtraState("scroll", parse_screen(ANDROID_NESTED).elements))
    result = CrawlResult(screens={screen.fingerprint: screen})

    data = inventory_json(result, APP)["screens"][0]

    # System UI is not in the inventory, so parent indexes point into the app's own rows.
    rows = data["elements"]
    assert [r["text"] or r["resource_id"] or r["class"] for r in rows] == [
        "android.widget.FrameLayout",
        "Accounts",
        "com.example.app:id/list",
        "EUR",
        "USD",
    ]
    assert [r["parent"] for r in rows] == [-1, 0, 0, 2, 2]
    assert [r["scrollable"] for r in rows] == [False, False, True, False, False]
    assert [r["enabled"] for r in rows] == [True, True, True, True, False]
    assert [s["kind"] for s in data["extra_states"]] == ["scroll"]
    assert data["extra_states"][0]["elements"] == rows


def test_inventory_without_extra_states_lists_none():
    screen = parse_screen(IOS_NESTED)
    data = inventory_json(CrawlResult(screens={screen.fingerprint: screen}))["screens"][0]
    assert data["extra_states"] == []
    assert [r["parent"] for r in data["elements"]] == [-1, 0, 0, 2]


def test_inventory_classifies_extra_state_rows_in_one_batch(monkeypatch):
    # Scroll states hold the data rows (unique text), so each would be a cache miss and a
    # slow one-row model call; the inventory must batch them with the screen's elements.
    calls = {"batch": 0, "single": 0}

    class _FakeModel:
        def predict_batch(self, feats):
            calls["batch"] += 1
            return [("text", 0.99) for _ in feats]

        def predict(self, feat):
            calls["single"] += 1
            return ("text", 0.99)

    monkeypatch.setattr(C, "_load_model", lambda: _FakeModel())
    C.reset_cache()
    screen = parse_screen(ANDROID_NESTED)
    for i in range(3):
        state = parse_screen(ANDROID_NESTED.replace('text="EUR"', f'text="Card payment {i}"')).elements
        screen.extra_states.append(ExtraState("scroll", state))

    data = inventory_json(CrawlResult(screens={screen.fingerprint: screen}), APP)["screens"][0]

    assert len(data["extra_states"]) == 3
    assert calls == {"batch": 1, "single": 0}
