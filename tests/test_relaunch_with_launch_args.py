"""A crawl started with the app already open still applies the configured launch args (G5).

Launch args (intent extras that skip a gate, a test mode) only reach a fresh start. The
crawler used to launch the app only when it was NOT in the foreground, so a crawl begun on
an already-open app explored it without them — the Android counterpart of iOS #277."""

import pytest

import framework.crawler.adb_driver as adb
import framework.crawler.pipeline as pipeline
from framework.crawler.adb_driver import AdbCrawlerDriver
from framework.crawler.app_crawler import AppCrawler
from framework.crawler.pipeline import run_kit
from tests.test_crawler import APP, FakeDriver

_EXTRAS = ["--es", "APP_START_UNLOCKED", "true"]


class _OpenAppDriver(FakeDriver):
    """The app is already in the foreground; every device call is logged in order."""

    def __init__(self):
        super().__init__()
        self.events = []

    def page_source(self):
        self.events.append("dump")
        return super().page_source()

    def relaunch(self, package):
        self.events.append(("relaunch", package))
        return True


def test_open_app_is_relaunched_once_before_the_first_dump():
    driver = _OpenAppDriver()
    assert driver.current_package() == APP  # already open: the old path never launched it
    AppCrawler(driver, APP, max_steps=5, max_depth=2, relaunch_on_start=True).crawl()
    assert driver.events.count(("relaunch", APP)) == 1
    assert driver.events[0] == ("relaunch", APP)  # before the crawler read any screen


def test_without_launch_args_the_open_app_is_not_relaunched():
    driver = _OpenAppDriver()
    AppCrawler(driver, APP, max_steps=5, max_depth=2).crawl()
    assert ("relaunch", APP) not in driver.events


def test_run_kit_always_starts_from_a_cold_launch(tmp_path):
    # With launch args or without: a crawl begun on whatever screen the app was left on has
    # another entry and other results each run (gate AP-11).
    with_args = _OpenAppDriver()
    run_kit(
        {"package": APP, "targets": ["python_pytest"], "output": str(tmp_path / "a"), "process_args": _EXTRAS},
        driver=with_args,
    )
    assert with_args.events.count(("relaunch", APP)) == 1

    without = _OpenAppDriver()
    run_kit({"package": APP, "targets": ["python_pytest"], "output": str(tmp_path / "b")}, driver=without)
    assert without.events.count(("relaunch", APP)) == 1
    assert without.events[0] == ("relaunch", APP)


def test_deeplink_seed_crawls_do_not_relaunch(tmp_path, monkeypatch):
    # A seed crawl starts on the screen its deeplink opened; a restart would throw it away.
    driver = _OpenAppDriver()
    driver.open_url = lambda uri, package=None: driver.events.append(("open_url", uri)) or True
    monkeypatch.setattr("framework.crawler.deeplinks.extract_deeplinks", lambda config: ["bank://cards"])
    result = pipeline._crawl({"package": APP, "process_args": _EXTRAS}, driver)
    assert result.screens
    assert ("open_url", "bank://cards") in driver.events  # the seed crawl ran
    assert driver.events.count(("relaunch", APP)) == 1  # the main crawl's, not the seed's


def test_adb_relaunch_force_stops_then_starts_with_the_launch_args(monkeypatch):
    # `am start` on a running app only brings its task forward and drops the extras.
    calls = []

    def run(*args):
        calls.append(args)
        if "resolve-activity" in args:
            return "priority=0\ncom.x/com.x.MainActivity\n"
        return ""

    d = AdbCrawlerDriver(launch_args=_EXTRAS)
    monkeypatch.setattr(d, "_run", run)
    monkeypatch.setattr(d, "current_package", lambda: "com.x")
    monkeypatch.setattr(adb.time, "sleep", lambda s: None)

    assert d.relaunch("com.x") is True
    stop = calls.index(("shell", "am", "force-stop", "com.x"))
    start = calls.index(("shell", "am", "start", "-n", "com.x/com.x.MainActivity", *_EXTRAS))
    assert stop < start


def test_adb_relaunch_leaves_the_open_app_alone_when_the_args_are_ios_ones(monkeypatch):
    # A cross-platform kit copies the IDE's "iOS launch args" into the Android config too;
    # `am start` rejects "-MyAppStartUnlocked" as an unknown option, so a force-stop would
    # leave the app closed and the Android side of the kit empty.
    calls = []
    d = AdbCrawlerDriver(launch_args=["-MyAppStartUnlocked", "1"])
    monkeypatch.setattr(d, "_run", lambda *args: calls.append(args) or "")
    monkeypatch.setattr(d, "current_package", lambda: "com.x")

    assert d.relaunch("com.x") is True
    assert not [c for c in calls if c[:2] == ("shell", "am")]  # neither force-stop nor start


@pytest.mark.parametrize(
    "args, am",
    [
        (_EXTRAS, True),
        (["--ez", "APP_START_UNLOCKED", "true"], True),
        (["-a", "android.intent.action.VIEW", "-d", "bank://home"], True),
        (["--activity-clear-task"], True),
        (["-MyAppStartUnlocked", "1"], False),
        (["--uitesting"], False),
        (["-AppleLanguages", "(en)"], False),
    ],
)
def test_am_start_options_are_told_from_ios_launch_args(args, am):
    assert adb._are_am_start_options(args) is am
