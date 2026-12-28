"""The protocol-level fake Appium server the JVM/.NET kits execute against: it must behave like
the app model says — elements per screen, taps that navigate, app state, a crash, a dead
session — and fail loudly on anything it does not implement."""

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent / "support"))
from fake_appium_server import ELEMENT_KEY, FakeAppiumServer  # noqa: E402

MODEL = {
    "start": 0,
    "screens": [[["id", "go"], ["id", "boom"], ["id", "kill"]], [["id", "arrived"]]],
    "transitions": [[0, "id", "go", 1]],
    "crashes": [[0, "id", "boom"]],
    "session_killers": [[0, "id", "kill"]],
}


def _call(server, method, path, body=None):
    data = json.dumps(body or {}).encode("utf-8") if method == "POST" else None
    req = urllib.request.Request(server.url + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read())["value"]
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())["value"]


def _session(server):
    return _call(server, "POST", "/session", {"capabilities": {}})[1]["sessionId"]


def _tap(server, sid, rid):
    _, ref = _call(server, "POST", f"/session/{sid}/element", {"using": "id", "value": rid})
    return _call(server, "POST", f"/session/{sid}/element/{ref[ELEMENT_KEY]}/click")


def test_a_tap_navigates_and_the_old_screen_is_gone():
    with FakeAppiumServer(MODEL) as server:
        sid = _session(server)
        _tap(server, sid, "go")
        assert _call(server, "POST", f"/session/{sid}/elements", {"using": "id", "value": "arrived"})[1]
        status, err = _call(server, "POST", f"/session/{sid}/element", {"using": "id", "value": "go"})
        assert status == 404 and err["error"] == "no such element"


@pytest.mark.parametrize("script", ["mobile: queryAppState", "mobile:queryAppState"])
def test_a_crash_shows_in_the_app_state_until_the_app_is_activated(script):
    with FakeAppiumServer(MODEL) as server:
        sid = _session(server)
        _tap(server, sid, "boom")
        assert _call(server, "POST", f"/session/{sid}/execute/sync", {"script": script, "args": []})[1] == 1
        _call(server, "POST", f"/session/{sid}/appium/device/activate_app", {"appId": "x"})
        assert _call(server, "POST", f"/session/{sid}/appium/device/app_state", {"appId": "x"})[1] == 4


def test_a_killed_session_answers_invalid_session_and_a_new_one_works():
    with FakeAppiumServer(MODEL) as server:
        sid = _session(server)
        _tap(server, sid, "kill")
        status, err = _call(server, "POST", f"/session/{sid}/elements", {"using": "id", "value": "go"})
        assert status == 404 and err["error"] == "invalid session id"
        fresh = _session(server)
        assert _call(server, "POST", f"/session/{fresh}/elements", {"using": "id", "value": "go"})[1]


def test_an_unknown_command_fails_loudly_and_is_recorded():
    with FakeAppiumServer(MODEL) as server:
        sid = _session(server)
        status, err = _call(server, "POST", f"/session/{sid}/appium/device/shake")
        assert status == 404 and err["error"] == "unknown command"
        assert server.unknown == ["POST /session/:id/appium/device/shake"]


def test_each_session_request_is_recorded_with_its_capabilities():
    # So a kit's test can check which device it asked for (appium:udid and friends).
    caps = {"alwaysMatch": {"platformName": "iOS", "appium:udid": "SIM-1"}, "firstMatch": [{}]}
    with FakeAppiumServer(MODEL) as server:
        _call(server, "POST", "/session", {"capabilities": caps})
        assert server.session_requests == [caps]


def test_a_re_rendered_element_goes_stale_once_and_a_re_find_works():
    with FakeAppiumServer({**MODEL, "stale_once": [["id", "go"]]}) as server:
        sid = _session(server)
        status, err = _tap(server, sid, "go")
        assert status == 404 and err["error"] == "stale element reference"
        assert _tap(server, sid, "go")[0] == 200
        assert _call(server, "POST", f"/session/{sid}/elements", {"using": "id", "value": "arrived"})[1]


def _finds(server, sid, rid):
    return _call(server, "POST", f"/session/{sid}/elements", {"using": "id", "value": rid})[1]


def _execute(server, sid, script, params=None):
    return _call(server, "POST", f"/session/{sid}/execute/sync", {"script": script, "args": [params or {}]})


def _start_app(server, sid):
    _call(server, "POST", f"/session/{sid}/appium/device/terminate_app", {"appId": "x"})
    _call(server, "POST", f"/session/{sid}/appium/device/activate_app", {"appId": "x"})


def test_a_permission_granted_before_the_app_starts_keeps_its_dialog_off():
    asks = {**MODEL, "asks_permission": True}
    with FakeAppiumServer(asks) as server:
        caps = {"capabilities": {"alwaysMatch": {"appium:noReset": True, "appium:autoLaunch": False}}}
        sid = _call(server, "POST", "/session", caps)[1]["sessionId"]
        _execute(server, sid, "mobile: changePermissions", {"permissions": "all", "action": "grant"})
        _start_app(server, sid)
        assert _finds(server, sid, "go")


def test_a_grant_after_the_app_asked_leaves_its_dialog_over_it():
    # The pessimistic case the kits must not rely on: the session started the app, the dialog came
    # up, and neither the grant nor a restart of the app (another package's dialog) takes it down.
    asks = {**MODEL, "asks_permission": True}
    with FakeAppiumServer(asks) as server:
        sid = _call(server, "POST", "/session", {"capabilities": {"alwaysMatch": {"appium:noReset": True}}})[1][
            "sessionId"
        ]
        _execute(server, sid, "mobile: changePermissions", {"permissions": "all", "action": "grant"})
        _start_app(server, sid)
        assert _finds(server, sid, "go") == []


def test_a_uiselector_text_lookup_finds_and_taps_what_the_text_xpath_names():
    # The app model holds Android text as //*[@text=...] (the Python kits' spelling); the JVM and
    # .NET kits ask for the same element as new UiSelector().text(...), as a device resolves it.
    shown = ["xpath", "//*[@text='Say \"hi\"']"]
    model = {"screens": [[shown], [["id", "arrived"]]], "transitions": [[0, *shown, 1]]}
    with FakeAppiumServer(model) as server:
        sid = _session(server)
        partial = {"using": "-android uiautomator", "value": 'new UiSelector().text("Say")'}
        assert _call(server, "POST", f"/session/{sid}/elements", partial)[1] == []
        exact = {"using": "-android uiautomator", "value": 'new UiSelector().text("Say \\"hi\\"")'}
        _, ref = _call(server, "POST", f"/session/{sid}/element", exact)
        _call(server, "POST", f"/session/{sid}/element/{ref[ELEMENT_KEY]}/click")
        assert _call(server, "POST", f"/session/{sid}/elements", {"using": "id", "value": "arrived"})[1]
