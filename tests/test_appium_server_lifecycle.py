"""Stopping an auto-started Appium must also stop what that server started.

Live gates (chaosbank-ios AUTO-APPIUM-WDA-LEAK, netnewswire NNW-16): after run_kit
returned, WebDriverAgent's ``xcodebuild build-for-testing test-without-building`` kept
running re-parented to launchd. The xcuitest driver spawns it *detached* (its own
session), so killing the server's process group never reached it.

The end-to-end tests use fake processes: a tiny Python "appium" that spawns a detached
child, as the xcuitest driver does with xcodebuild. No Appium, Node or Xcode involved."""

import functools
import os
import subprocess
import sys
import time

import pytest

import framework.crawler.pipeline as pipeline
from framework.crawler import appium_server
from framework.crawler.appium_server import ManagedAppiumServer

# Captured at import, before conftest's _forbid_real_appium swaps it out per test.
_REAL_START = ManagedAppiumServer.start

posix_only = pytest.mark.skipif(os.name == "nt", reason="process groups / ps are POSIX")

# A detached child that just waits — stands in for WDA's xcodebuild.
_SLEEPER = [sys.executable, "-c", "import time; time.sleep(120)"]


def _alive(pid: int) -> bool:
    """Whether ``pid`` is a running (not zombie) process."""
    out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(out) and not out.startswith("Z")


def _wait_gone(pid: int, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _alive(pid):
            return True
        time.sleep(0.05)
    return False


def _fake_appium(tmp_path) -> "tuple[str, str]":
    """An executable "appium" that, like the xcuitest driver with xcodebuild, spawns a
    detached child (new session) and writes its pid; then serves forever."""
    pid_file = tmp_path / "wda.pid"
    script = tmp_path / "appium"
    lines = [
        f"#!{sys.executable}",
        "import subprocess, time",
        f"child = subprocess.Popen({_SLEEPER!r}, start_new_session=True)",
        f"open({str(pid_file)!r}, 'w').write(str(child.pid))",
        "time.sleep(120)",
    ]
    script.write_text("\n".join(lines) + "\n")
    script.chmod(0o755)
    return str(script), str(pid_file)


def _read_pid(pid_file: str, timeout: float = 10.0) -> int:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            text = open(pid_file).read().strip()
        except FileNotFoundError:
            text = ""
        if text:
            return int(text)
        time.sleep(0.05)
    raise AssertionError("fake appium never started its detached child")


@pytest.fixture
def real_start(monkeypatch):
    """Let ManagedAppiumServer.start run (on a fake executable) and answer /status."""
    monkeypatch.setattr(ManagedAppiumServer, "start", _REAL_START)
    monkeypatch.setattr(appium_server, "appium_status", lambda url: (True, "fake"))


@posix_only
def test_stop_terminates_the_detached_wda_child_the_server_started(tmp_path, real_start):
    executable, pid_file = _fake_appium(tmp_path)
    # A same-command detached process the server did NOT start: must be left alone.
    bystander = subprocess.Popen(_SLEEPER, start_new_session=True)
    server = ManagedAppiumServer(executable).start(ready_timeout=10)
    wda = _read_pid(pid_file)
    try:
        assert _alive(wda)
        server.stop()
        assert _wait_gone(wda), f"detached child {wda} of the auto-started Appium outlived stop()"
        assert _alive(bystander.pid), "stop() killed a process the server did not start"
    finally:
        for pid in (wda, bystander.pid):
            try:
                os.kill(pid, 9)
            except ProcessLookupError:
                pass
        bystander.wait(timeout=5)


@posix_only
def test_run_kit_teardown_leaves_no_wda_child_behind(tmp_path, real_start, monkeypatch):
    """The run_kit path: the crawl ends (here: a bad waypoint config, an error before the
    crawl even begins), the session is quit, and the auto-started server goes with its
    detached child."""
    executable, pid_file = _fake_appium(tmp_path)
    # Nothing at the default address -> auto-start our fake "appium" (whose /status the
    # real_start fixture answers).
    real_ensure = appium_server.ensure_appium
    monkeypatch.setattr(
        appium_server,
        "ensure_appium",
        functools.partial(real_ensure, status=lambda url: (False, None), finder=lambda: executable),
    )
    import framework.crawler.appium_driver as appium_driver

    quits, wdas = [], []

    class _FakeIOSDriver:
        def __init__(self, **kwargs):
            self.server = kwargs["server"]
            wdas.append(_read_pid(pid_file))  # a real session start returns once WDA is up

        def quit(self):
            quits.append(self.server)

    monkeypatch.setattr(appium_driver, "IOSCrawlerDriver", _FakeIOSDriver)
    config = {"package": "com.x", "platform": "ios", "waypoints": [{"not_a_field": 1}]}
    try:
        with pytest.raises(TypeError):
            pipeline._crawl(config)
        (wda,) = wdas
        assert len(quits) == 1 and quits[0].startswith("http://127.0.0.1:")  # session ended on our server
        assert _wait_gone(wda), f"detached child {wda} of the auto-started Appium outlived run_kit"
    finally:
        for pid in wdas:
            try:
                os.kill(pid, 9)
            except ProcessLookupError:
                pass


def test_descendants_walks_the_server_tree_only():
    table = {
        10: (1, "node appium"),
        11: (10, "node child"),
        12: (11, "xcodebuild test-without-building"),  # detached, still parented while alive
        20: (1, "xcodebuild test-without-building"),  # another user's WDA: not ours
    }
    assert appium_server._descendants(10, table) == {11: "node child", 12: "xcodebuild test-without-building"}


def test_leftovers_are_signalled_only_if_the_pid_still_runs_the_same_command(monkeypatch):
    """A pid the OS reused for an unrelated process between snapshot and kill is spared."""
    sent = []
    monkeypatch.setattr(appium_server, "_process_table", lambda: {12: (1, "xcodebuild"), 13: (1, "vim notes.txt")})
    monkeypatch.setattr(appium_server.os, "kill", lambda pid, sig: sent.append((pid, sig)))
    monkeypatch.setattr(appium_server.time, "sleep", lambda s: None)
    appium_server._terminate_leftovers({12: "xcodebuild", 13: "xcodebuild"}, grace=0)
    assert sent == [(12, 15), (12, 9)]


def test_start_registers_an_atexit_stop_and_stop_unregisters_it(monkeypatch):
    """Ctrl-C mid-start or an error before the caller's teardown: atexit still stops it."""
    registered, unregistered = [], []
    monkeypatch.setattr(ManagedAppiumServer, "start", _REAL_START)
    monkeypatch.setattr(appium_server.atexit, "register", registered.append)
    monkeypatch.setattr(appium_server.atexit, "unregister", unregistered.append)
    monkeypatch.setattr(appium_server, "appium_status", lambda url: (True, "fake"))

    class _Proc:
        pid = -1
        returncode = None

        def poll(self):
            return self.returncode

    proc = _Proc()
    monkeypatch.setattr(appium_server.subprocess, "Popen", lambda cmd, **kw: proc)
    server = ManagedAppiumServer("/fake/appium").start()
    assert registered == [server.stop]
    proc.returncode = 0  # it has exited: nothing real to kill
    server.stop()
    assert unregistered == [server.stop]


@posix_only
def test_an_interrupted_stop_keeps_its_safety_nets_so_a_retry_finishes_the_job(tmp_path, real_start, monkeypatch):
    """A second Ctrl-C while stop() waits for the server to exit must not orphan WDA for
    good: the atexit hook stays registered and a retry still stops the detached child —
    even though the server itself is dead by then and its tree can't be re-read."""
    executable, pid_file = _fake_appium(tmp_path)
    server = ManagedAppiumServer(executable).start(ready_timeout=10)
    wda = _read_pid(pid_file)
    proc = server._proc
    real_wait = proc.wait

    def _second_ctrl_c(timeout=None):
        real_wait(timeout=timeout)  # the group SIGTERM lands: the server dies, WDA does not
        raise KeyboardInterrupt

    unregistered = []
    monkeypatch.setattr(appium_server.atexit, "unregister", unregistered.append)
    try:
        proc.wait = _second_ctrl_c
        with pytest.raises(KeyboardInterrupt):
            server.stop()
        assert proc.poll() is not None, "precondition: the server is gone, only WDA is left"
        assert _alive(wda), "precondition: the interrupt landed before WDA was stopped"
        assert unregistered == [], "an interrupted stop() dropped its atexit safety net"

        proc.wait = real_wait
        server.stop()  # what the atexit hook (or a caller's retry) does
        assert _wait_gone(wda), f"detached child {wda} survived an interrupted stop() and its retry"
        assert unregistered == [server.stop]
    finally:
        try:
            os.kill(wda, 9)
        except ProcessLookupError:
            pass


def test_ctrl_c_during_ios_session_start_stops_the_auto_started_server(monkeypatch):
    """KeyboardInterrupt while the WDA session is being created (tens of seconds on a
    first build) must not leak the server we just started."""

    class _Managed:
        url = "http://127.0.0.1:5555"
        stopped = False

        def stop(self):
            self.stopped = True

    managed = _Managed()
    monkeypatch.setattr(appium_server, "ensure_appium", lambda server: (managed.url, managed))
    import framework.crawler.appium_driver as appium_driver

    def _interrupted(**kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(appium_driver, "IOSCrawlerDriver", _interrupted)
    with pytest.raises(KeyboardInterrupt):
        pipeline._make_driver({"package": "com.x", "platform": "ios"})
    assert managed.stopped
