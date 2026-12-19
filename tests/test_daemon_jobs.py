"""Crawl jobs on the daemon: a kit/generate runs on a worker thread, so the reader keeps
answering (and can cancel it) while a minutes-long crawl is in flight.

Each test fails if dispatch goes back to the serial loop: a synchronous kit/generate
would block ``_dispatch`` until the fake job times out, so the "answered while running"
and "refused while running" assertions below would see the job's answer first, or none.
"""

import io
import json
import threading

import pytest

from framework.cli.daemon_commands import JSONRPCServer
from framework.crawler.app_crawler import AppCrawler
from tests.test_crawler import APP, FakeDriver
from tests.test_crawler_negative_form import _ERROR_SOURCE, FormDriver

_JOB_WAIT = 5.0  # generous; a passing test never waits this long


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setattr("framework.devices.android_sdk.ensure_tooling_on_path", lambda: None)
    return JSONRPCServer()


class _Sink:
    """A thread-safe ``write`` that records answers in arrival order."""

    def __init__(self) -> None:
        self.lines: list = []
        self._lock = threading.Lock()
        self.arrived = threading.Condition(self._lock)

    def __call__(self, line: str) -> None:
        with self.arrived:
            self.lines.append(json.loads(line))
            self.arrived.notify_all()

    def wait_for(self, request_id, timeout: float = _JOB_WAIT) -> dict:
        with self.arrived:
            ok = self.arrived.wait_for(lambda: any(r.get("id") == request_id for r in self.lines), timeout)
        assert ok, f"no answer for request {request_id}"
        return next(r for r in self.lines if r.get("id") == request_id)


def _req(request_id, method, params=None) -> str:
    return json.dumps({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}})


def _blocking_kit(server, started: threading.Event):
    """A kit/generate stand-in that crawls until cancelled, then reports partial."""

    def handler(params):
        started.set()
        cancelled = server._job_cancel.wait(_JOB_WAIT)
        return {"screens": 3, **({"ended_early": "cancelled by the user after 3 screen(s)"} if cancelled else {})}

    return handler


def test_reader_answers_while_a_crawl_runs_and_cancel_ends_it(server):
    started = threading.Event()
    server.handlers["kit/generate"] = _blocking_kit(server, started)
    sink = _Sink()

    server._dispatch(_req(1, "kit/generate", {"package": "com.x"}), sink)
    assert started.wait(_JOB_WAIT), "the job never started"

    # Answered at once, before the crawl finishes — the reader isn't blocked behind it.
    server._dispatch(_req(2, "health/check"), sink)
    assert [r["id"] for r in sink.lines] == [2]

    # A device-driving method and a second crawl are refused immediately, not queued.
    server._dispatch(_req(3, "action/tap", {"session_id": "s", "x": 1, "y": 1}), sink)
    server._dispatch(_req(4, "kit/generate", {"package": "com.y"}), sink)
    assert sink.wait_for(3)["error"]["code"] == server._BUSY_CODE
    assert "already running" in sink.wait_for(4)["error"]["message"]

    server._dispatch(_req(5, "kit/cancel"), sink)
    assert sink.wait_for(5)["result"] == {"cancelled": True}

    # The cancelled job still answers its own request, with the partial kit flagged.
    result = sink.wait_for(1)["result"]
    assert result["ended_early"].startswith("cancelled")
    server._wait_for_job()


@pytest.mark.parametrize("method", ["ui/getTree", "session/stop"])
def test_methods_that_drive_the_device_through_a_session_are_refused_during_a_crawl(server, method):
    """ui/getTree dumps the UI through a second driver, session/stop quits one — either on
    the crawled device breaks the crawl, so both wait for it like the other device calls."""
    started = threading.Event()
    server.handlers["kit/generate"] = _blocking_kit(server, started)
    sink = _Sink()
    server._dispatch(_req(1, "kit/generate", {"package": "com.x"}), sink)
    assert started.wait(_JOB_WAIT), "the job never started"
    server._dispatch(_req(2, method, {"session_id": "s"}), sink)
    assert sink.wait_for(2)["error"]["code"] == server._BUSY_CODE
    server.handle_kit_cancel({})
    sink.wait_for(1)
    server._wait_for_job()


def test_busy_messages_read_cleanly(server):
    assert server._busy_error(1, "kit/generate")["error"]["message"] == (
        "A crawl is already running — wait for it to finish, or cancel it."
    )
    assert server._busy_error(1, "app/uninstall")["error"]["message"] == (
        "'app/uninstall' is unavailable while a crawl is running — wait for it to finish, or cancel it."
    )


def test_non_string_method_is_answered_and_the_daemon_keeps_serving(server):
    # An unhashable method (a list) used to raise out of _dispatch and kill the stdio loop.
    sink = _Sink()
    server._dispatch(json.dumps({"jsonrpc": "2.0", "id": 1, "method": ["x"]}), sink)
    assert sink.lines and "error" in sink.lines[0]  # _process_line's error answer, as before jobs
    server._dispatch(_req(2, "health/check"), sink)
    assert "result" in sink.wait_for(2)


def test_job_slot_is_free_as_soon_as_its_answer_is_written(server):
    """A client that sends its next device call the moment the crawl's answer arrives (the
    plugin's uninstall-after-crawl) must not be refused as busy while the job thread exits."""
    server.handlers["kit/generate"] = lambda params: {"screens": 1}
    server.handlers["app/uninstall"] = lambda params: {"ok": True}
    answers: dict = {}

    def write(line: str) -> None:
        answer = json.loads(line)
        answers[answer["id"]] = answer
        if answer["id"] == 1:  # still on the job thread, which hasn't exited yet
            server._dispatch(_req(2, "app/uninstall", {"package": "com.x"}), write)

    server._dispatch(_req(1, "kit/generate", {"package": "com.x"}), write)
    server._wait_for_job()
    assert answers[2].get("result") == {"ok": True}, answers[2]


def test_cancel_before_the_crawl_starts_skips_the_entry_gates_and_form():
    """A cancel sent while the driver was starting must not log in or submit the entry
    form: those run before the first budget check, so they check for a cancel themselves."""
    driver = FormDriver(_ERROR_SOURCE)
    result = AppCrawler(driver, APP, max_steps=50, should_stop=lambda: True).crawl()
    assert driver.taps == [] and driver.typed == []
    assert result.ended_early and result.ended_early.startswith("cancelled by the user")


def test_cancel_without_a_job_is_a_no_op(server):
    assert server.handle_kit_cancel({}) == {"cancelled": False}


def test_device_methods_run_normally_when_no_job(server):
    # Not refused when idle: the busy guard only applies while a crawl holds the device.
    sink = _Sink()
    server._dispatch(_req(1, "action/tap", {"session_id": "nope", "x": 1, "y": 1}), sink)
    error = sink.wait_for(1)["error"]
    assert error["code"] != server._BUSY_CODE  # unknown session, answered by the handler itself


def test_a_new_job_can_start_after_the_previous_one_finished(server):
    server.handlers["kit/generate"] = lambda params: {"screens": 1}
    sink = _Sink()
    server._dispatch(_req(1, "kit/generate", {"package": "com.x"}), sink)
    sink.wait_for(1)
    server._wait_for_job()
    server._dispatch(_req(2, "kit/generate", {"package": "com.x"}), sink)
    assert sink.wait_for(2)["result"] == {"screens": 1}  # not refused as busy
    server._wait_for_job()


def test_each_job_gets_a_fresh_cancel_signal(server):
    """A cancel aimed at one crawl must not pre-cancel the next one."""
    started = threading.Event()
    server.handlers["kit/generate"] = _blocking_kit(server, started)
    sink = _Sink()
    server._dispatch(_req(1, "kit/generate", {"package": "com.x"}), sink)
    started.wait(_JOB_WAIT)
    server.handle_kit_cancel({})
    sink.wait_for(1)
    server._wait_for_job()

    seen = {}
    server.handlers["kit/generate"] = lambda params: seen.setdefault("set", server._job_cancel.is_set()) or {}
    server._dispatch(_req(2, "kit/generate", {"package": "com.x"}), sink)
    sink.wait_for(2)
    server._wait_for_job()
    assert seen["set"] is False


def test_piped_request_still_completes_before_exit(server, monkeypatch, capsys):
    """``echo '{kit/generate}' | mobiscout daemon --stdio``: stdin ends right after the
    request, and the result must still be printed — the job is waited for, not dropped."""
    gate = threading.Event()

    def slow_kit(params):
        gate.wait(0.2)  # still running when stdin reports EOF
        return {"screens": 7}

    server.handlers["kit/generate"] = slow_kit
    monkeypatch.setattr("sys.stdin", io.StringIO(_req(9, "kit/generate", {"package": "com.x"}) + "\n"))
    monkeypatch.setattr("framework.cli.daemon_commands._force_utf8_stdio", lambda: None)
    server.run_stdio()
    answers = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert any(a.get("id") == 9 and a.get("result") == {"screens": 7} for a in answers)


def test_oversized_line_is_still_rejected_through_dispatch(server):
    sink = _Sink()
    huge = '{"jsonrpc":"2.0","id":1,"method":"kit/generate","params":{"x":"' + "a" * server._MAX_MESSAGE_BYTES + '"}}'
    server._dispatch(huge, sink)
    assert sink.lines and sink.lines[0]["error"]["message"] == "Request too large"
    assert server._job is None  # never parsed into a job


def test_should_stop_ends_the_crawl_with_a_partial_flagged_map():
    calls = {"n": 0}

    def stop_after_a_few_checks() -> bool:
        calls["n"] += 1
        return calls["n"] > 3

    result = AppCrawler(FakeDriver(), APP, max_steps=1000, should_stop=stop_after_a_few_checks).crawl()
    assert result.ended_early and result.ended_early.startswith("cancelled by the user")
    assert result.steps < 1000


def test_no_stop_signal_means_no_ended_early():
    result = AppCrawler(FakeDriver(), APP, max_steps=50).crawl()
    assert result.ended_early is None
