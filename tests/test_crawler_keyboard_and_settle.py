"""Two ways a tab-based iOS crawl lost every section after the first pass, both seen live on
ChaosBank (iPhone 17 simulator):

* a number pad typed into on the Card tab stayed up — hiding it "succeeded" without effect —
  and covered the tab bar, so every re-anchor tap landed on its keys;
* right after a tab switch the tree sometimes came back without the tab bar, a beat before the
  settled one. That passing frame was recorded as the section root, and no re-anchor ever
  matched it again.

These pin both with the fake four-tab app from test_crawler_tabs."""

from framework.crawler.app_crawler import AppCrawler
from tests.test_crawler_tabs import _BUNDLE, FakeTabDriver, _el

# The Card tab's monthly-limit field: typing into it raises a number pad.
_LIMIT = _el("TextField", "limitField", 0, 300)
# The number pad covers the bottom of the screen, tab bar (y≈820) included.
_KEYBOARD_TOP = 500


class NumberPadDriver(FakeTabDriver):
    """The four-tab app, with a number field on Card. ``dismissable`` says whether
    hide_keyboard gets rid of the pad; a tap under the pad lands on its keys."""

    def __init__(self, dismissable):
        super().__init__()
        self.dismissable = dismissable
        self.keyboard = False
        self.taps_on_keyboard = 0

    def _sources(self):
        srcs = super()._sources()
        return srcs + [_LIMIT] if self.current == "card" else srcs

    def tap(self, x, y):
        if self.keyboard and y >= _KEYBOARD_TOP:
            self.taps_on_keyboard += 1
            return
        if self._hit(x, y) == "limitField":
            self.keyboard = True
            return
        super().tap(x, y)

    def type_text(self, text):
        pass

    def is_keyboard_shown(self):
        return self.keyboard

    def hide_keyboard(self):
        if self.dismissable:
            self.keyboard = False
        return not self.keyboard


def _gaps(result, reason):
    return {g.what for g in result.not_explored if g.reason == reason}


def test_a_keyboard_that_will_not_go_is_never_tapped_through():
    driver = NumberPadDriver(dismissable=False)
    result = AppCrawler(driver, _BUNDLE, max_steps=60, max_depth=8).crawl()
    assert driver.keyboard  # the form on Card did raise the pad
    assert driver.taps_on_keyboard == 0
    # The sections it could not get back to are reported, not silently left out — as the
    # keyboard's doing, not as a way back the app lacks.
    assert {"Home", "Markets"} <= _gaps(result, "keyboard_over_tabs")
    assert not _gaps(result, "lost_navigation")


def test_a_keyboard_that_hides_leaves_the_crawl_unchanged():
    driver = NumberPadDriver(dismissable=True)
    result = AppCrawler(driver, _BUNDLE, max_steps=80, max_depth=8).crawl()
    assert driver.taps_on_keyboard == 0
    assert "eur_detail" in driver.visited  # pass 2 still reached inside Markets
    assert not _gaps(result, "lost_navigation")


class _Keyboard:
    """Only what _keyboard_stuck asks of a driver."""

    def __init__(self, hides):
        self.up, self.hides, self.hide_calls = True, hides, 0

    def is_keyboard_shown(self):
        return self.up

    def hide_keyboard(self):
        self.hide_calls += 1
        self.up = not self.hides
        return not self.up


def test_keyboard_stuck_tries_to_hide_it_first():
    assert AppCrawler(_Keyboard(hides=True), _BUNDLE)._keyboard_stuck() is False
    stuck = _Keyboard(hides=False)
    assert AppCrawler(stuck, _BUNDLE)._keyboard_stuck() is True
    assert stuck.hide_calls == 1


def test_a_driver_that_cannot_tell_reads_as_no_keyboard():
    assert AppCrawler(object(), _BUNDLE)._keyboard_stuck() is False


class PassingFrameDriver(FakeTabDriver):
    """The first switch to Markets serves one passing read — the section without its tab
    bar — before the settled tree (the live iOS fingerprints 2e7a81092c7a then 7ae1b517cede)."""

    def __init__(self):
        super().__init__()
        self._passing = 0
        self._markets_switches = 0

    def tap(self, x, y):
        if self._hit(x, y) == "Markets":
            self._markets_switches += 1
            self._passing = 1 if self._markets_switches == 1 else 0
        super().tap(x, y)

    def page_source(self):
        if self._passing and self.current == "markets":
            self._passing -= 1
            body = "".join(self._sources())  # no tab bar yet
            return f'<XCUIElementTypeApplication type="XCUIElementTypeApplication" name="TabApp">{body}</XCUIElementTypeApplication>'
        return super().page_source()


def test_a_section_root_is_recorded_once_settled(monkeypatch):
    monkeypatch.setattr(AppCrawler, "_SETTLE_POLL", 0)
    driver = PassingFrameDriver()
    result = AppCrawler(driver, _BUNDLE, max_steps=60, max_depth=8).crawl()
    assert "Markets" not in _gaps(result, "lost_navigation")
    assert "eur_detail" in driver.visited  # re-anchored on Markets and explored inside it


class RestartingPadDriver(NumberPadDriver):
    """The stuck number pad, on a driver that can restart the app: the app comes back on
    Home with no keyboard, as a fresh launch does."""

    def __init__(self):
        super().__init__(dismissable=False)
        self.restarts = 0

    def restart_app(self):
        assert self.keyboard, "restarted with no keyboard stuck"  # so: at most once per stuck pad
        self.restarts += 1
        self.keyboard, self.current = False, "home"
        self._pushed = self._modal = self._scrolled = False
        return True


def test_a_stuck_keyboard_is_cleared_by_restarting_the_app():
    driver = RestartingPadDriver()
    result = AppCrawler(driver, _BUNDLE, max_steps=80, max_depth=8).crawl()
    assert driver.restarts >= 1
    assert driver.taps_on_keyboard == 0
    # Every section is explored after the restart, so none is reported lost.
    assert {"home", "markets", "portfolio", "card", "eur_detail"} <= driver.visited
    assert not _gaps(result, "lost_navigation")
    # ...and the kit says the app was restarted, and why.
    assert len(result.restarts) == driver.restarts
    assert "keyboard" in result.restarts[0]


def test_without_a_restart_the_stuck_keyboard_still_loses_the_sections():
    driver = NumberPadDriver(dismissable=False)
    assert not hasattr(driver, "restart_app")
    result = AppCrawler(driver, _BUNDLE, max_steps=60, max_depth=8).crawl()
    assert not result.restarts
    assert {"Home", "Markets"} <= _gaps(result, "keyboard_over_tabs")


def test_the_kit_readme_says_the_app_was_restarted(tmp_path, monkeypatch):
    from framework.cli.crawl_service import write_kit

    monkeypatch.setenv("MOBISCOUT_ML_AUTOTRAIN", "0")
    monkeypatch.setenv("MOBISCOUT_ML_MODEL", "/nonexistent.pkl")
    result = AppCrawler(RestartingPadDriver(), _BUNDLE, max_steps=80, max_depth=8).crawl()
    write_kit(
        result=result,
        output=str(tmp_path),
        package=_BUNDLE,
        targets="python_pytest",
        style="pom",
        scaffold=False,
        server="http://localhost:4723",
        app_activity=None,
        launch_args=(),
    )
    readme = (tmp_path / "README.md").read_text(encoding="utf-8")
    assert "restarted the app before tapping Home: a keyboard over the tab bar could not be dismissed" in readme
