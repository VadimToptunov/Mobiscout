"""Active API scanning (#314): opt-in, authorized, rate-limited probing.

The headline tests run the real ``urllib`` transport against two local mock servers — one
deliberately vulnerable, one clean — on 127.0.0.1, so "the scanner flags the seeded issues and
raises no false positives" is checked by execution, not by mocking the detectors. The gate and
the rate limiter are unit-tested with an injected transport (no sockets)."""

import html
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, List
from urllib.parse import parse_qs, urlsplit

import pytest

from framework.security.dast.active import (
    ActiveAPIScanner,
    ActiveScanConfig,
    ActiveScanNotAuthorizedError,
    Response,
)
from framework.security.dast.base import DASTSeverity
from framework.security.dast_analyzer import DASTAnalyzer

_VALID_TOKEN = "Bearer validtoken"
_RATE_LIMIT_AFTER = 3  # the clean server starts answering 429 once a path passes this many hits


class _BaseHandler(BaseHTTPRequestHandler):
    hits: Dict[str, int] = {}

    def log_message(self, *_args):  # keep the test output quiet
        pass

    def _params(self) -> Dict[str, str]:
        query = parse_qs(urlsplit(self.path).query)
        return {k: v[0] for k, v in query.items()}

    def _send(self, status: int, body: str, content_type: str = "text/plain", extra: Dict[str, str] = None) -> None:
        payload = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(payload)

    # Both verbs route through the same handler so GET/POST probes land the same way.
    def do_GET(self) -> None:  # noqa: N802 — http.server's required name
        self.route()

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)
        self.route()

    def _count(self) -> int:
        path = urlsplit(self.path).path
        type(self).hits[path] = type(self).hits.get(path, 0) + 1
        return type(self).hits[path]


class _VulnerableHandler(_BaseHandler):
    """Seeds one issue per path: /item is an injection sink, /me never enforces auth, /data has a
    permissive CORS policy. None of them rate-limit."""

    def route(self) -> None:
        self._count()
        path = urlsplit(self.path).path
        if path == "/item":
            self._item()
        elif path == "/me":
            self._send(200, "account data")  # 200 regardless of Authorization -> auth bypass
        elif path == "/data":
            origin = self.headers.get("Origin", "")
            self._send(
                200,
                "{}",
                "application/json",
                {
                    "Access-Control-Allow-Origin": origin,  # reflects any origin
                    "Access-Control-Allow-Credentials": "true",
                },
            )
        else:
            self._send(404, "not found")

    def _item(self) -> None:
        value = self._params().get("id", "")
        if "'" in value:
            self._send(500, "You have an error in your SQL syntax near ''")
        elif "etc/passwd" in value:
            self._send(200, "root:x:0:0:root:/root:/bin/bash\n")
        elif "<" in value:
            self._send(200, f"<html><body>results for {value}</body></html>", "text/html")  # reflected unescaped
        else:
            self._send(200, "ok")


class _CleanHandler(_BaseHandler):
    """The same surface done right: input escaped, auth enforced, rate limiting after a few
    requests, and CORS that only trusts a fixed origin."""

    def route(self) -> None:
        if self._count() > _RATE_LIMIT_AFTER:
            self._send(429, "slow down", extra=self._cors())
            return
        path = urlsplit(self.path).path
        if path == "/item":
            value = self._params().get("id", "")
            if "etc/passwd" in value:
                self._send(404, "no such item", extra=self._cors())
            else:
                self._send(
                    200, f"<html><body>results for {html.escape(value)}</body></html>", "text/html", self._cors()
                )
        elif path == "/me":
            status = 200 if self.headers.get("Authorization") == _VALID_TOKEN else 401
            self._send(status, "account data" if status == 200 else "unauthorized", extra=self._cors())
        else:
            self._send(404, "not found", extra=self._cors())

    def _cors(self) -> Dict[str, str]:
        # A fixed trusted origin, never the caller's Origin and never "*".
        return {"Access-Control-Allow-Origin": "https://trusted.example"}


def _serve(handler_cls):
    handler_cls.hits = {}
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    return server, f"http://{host}:{port}"


@pytest.fixture()
def vulnerable_url():
    server, url = _serve(_VulnerableHandler)
    yield url
    server.shutdown()


@pytest.fixture()
def clean_url():
    server, url = _serve(_CleanHandler)
    yield url
    server.shutdown()


def _scan(base_url, path, method="GET", headers=None, params=None):
    scanner = ActiveAPIScanner(authorized=True, rate_limit_rps=0)  # no pacing in tests
    return scanner.scan_endpoint(f"{base_url}{path}", method, headers, params)


def _types(findings) -> set:
    return {f.vulnerability_type for f in findings}


# --------------------------------------------------------------------------- #
# Against the vulnerable server: the seeded issues are flagged
# --------------------------------------------------------------------------- #
def test_injection_is_flagged(vulnerable_url):
    findings = _scan(vulnerable_url, "/item", params={"id": "1"})
    assert {"sql_injection", "reflected_xss", "path_traversal"} <= _types(findings)
    sqli = next(f for f in findings if f.vulnerability_type == "sql_injection")
    assert sqli.severity is DASTSeverity.CRITICAL and sqli.cwe_id == "CWE-89"


def test_auth_bypass_is_flagged(vulnerable_url):
    findings = _scan(vulnerable_url, "/me", headers={"Authorization": _VALID_TOKEN})
    assert "auth_bypass" in _types(findings)


def test_missing_rate_limit_is_flagged(vulnerable_url):
    findings = _scan(vulnerable_url, "/me", headers={"Authorization": _VALID_TOKEN})
    assert "missing_rate_limit" in _types(findings)


def test_permissive_cors_is_flagged(vulnerable_url):
    findings = _scan(vulnerable_url, "/data")
    cors = next(f for f in findings if f.vulnerability_type == "cors_misconfiguration")
    assert cors.severity is DASTSeverity.HIGH  # reflected origin + credentials


# --------------------------------------------------------------------------- #
# Against the clean server: no false positives
# --------------------------------------------------------------------------- #
def test_clean_injection_endpoint_is_quiet(clean_url):
    assert _scan(clean_url, "/item", params={"id": "1"}) == []


def test_clean_protected_endpoint_is_quiet(clean_url):
    assert _scan(clean_url, "/me", headers={"Authorization": _VALID_TOKEN}) == []


# --------------------------------------------------------------------------- #
# The gate and the rate limiter (no sockets)
# --------------------------------------------------------------------------- #
def test_active_scan_requires_authorization():
    with pytest.raises(ActiveScanNotAuthorizedError):
        ActiveAPIScanner(authorized=False)


def test_disabled_by_default_reports_not_tested():
    # No active config -> passive: one honest INFO finding, no traffic sent.
    result = DASTAnalyzer().test_api("http://example.invalid", endpoints=[{"path": "/x", "method": "GET"}])
    assert [f.severity for f in result.findings] == [DASTSeverity.INFO]
    assert "not performed" in result.findings[0].title.lower()


def test_active_but_unauthorized_config_is_refused():
    with pytest.raises(ActiveScanNotAuthorizedError):
        DASTAnalyzer(ActiveScanConfig(active=True, authorized=False))


def test_rate_limiter_paces_requests():
    calls: List[float] = []
    slept: List[float] = []
    responses = iter([Response(200, "ok", {})] * 10)

    def transport(method, url, headers, data):
        calls.append(0.0)
        return next(responses)

    scanner = ActiveAPIScanner(
        authorized=True,
        rate_limit_rps=4.0,  # -> a 0.25s minimum interval between requests
        transport=transport,
        sleep=slept.append,
    )
    scanner._request("GET", "http://x")
    scanner._request("GET", "http://x")
    scanner._request("GET", "http://x")
    # The first request doesn't wait; each subsequent one is asked to sleep up to the interval.
    assert len(calls) == 3
    assert len(slept) >= 1 and all(0 < s <= 0.25 for s in slept)


# --------------------------------------------------------------------------- #
# Scope and safety: probes stay on the authorized host and off state-changing methods
# --------------------------------------------------------------------------- #
class _RedirectHandler(_BaseHandler):
    """Answers every request with a 302 to another server (``target`` is set per test)."""

    target = ""

    def route(self) -> None:
        self._count()
        self.send_response(302)
        self.send_header("Location", f"{type(self).target}{self.path}")
        self.send_header("Content-Length", "0")
        self.end_headers()


class _RecordingHandler(_BaseHandler):
    """Records every request (by method) and answers 200 — including DELETE and MERGE."""

    def do_DELETE(self) -> None:  # noqa: N802
        self.route()

    def do_MERGE(self) -> None:  # noqa: N802
        self.route()

    def route(self) -> None:
        type(self).hits[self.command] = type(self).hits.get(self.command, 0) + 1
        self._send(200, "ok")


class _DeadPathHandler(_VulnerableHandler):
    """The vulnerable server, plus /dead which drops the connection without answering."""

    def route(self) -> None:
        if urlsplit(self.path).path == "/dead":
            self.close_connection = True
            return
        super().route()


@pytest.fixture()
def other_server():
    server, url = _serve(_RecordingHandler)
    yield url
    server.shutdown()


def _active_analyzer(**config) -> DASTAnalyzer:
    return DASTAnalyzer(ActiveScanConfig(active=True, authorized=True, rate_limit_rps=0, **config))


def test_cross_host_redirect_is_not_followed(other_server):
    _RedirectHandler.target = other_server
    server, base = _serve(_RedirectHandler)
    try:
        _active_analyzer().test_api(
            base, {"Authorization": _VALID_TOKEN}, [{"path": "/items", "method": "GET", "params": {"q": "x"}}]
        )
    finally:
        server.shutdown()
    assert sum(_RedirectHandler.hits.values()) > 0  # the authorized target was probed...
    assert _RecordingHandler.hits == {}  # ...but nothing (and no token) was forwarded to the redirect host


def test_state_changing_method_is_not_probed_by_default(other_server):
    result = _active_analyzer().test_api(other_server, None, [{"path": "/accounts/42", "method": "DELETE"}])
    assert _RecordingHandler.hits.get("DELETE", 0) == 0
    assert [f.severity for f in result.findings] == [DASTSeverity.INFO]
    assert "state-changing" in result.findings[0].title


def test_state_changing_method_is_probed_when_allowed(other_server):
    result = _active_analyzer(allow_unsafe_methods=True).test_api(
        other_server, None, [{"path": "/accounts/42", "method": "DELETE"}]
    )
    assert _RecordingHandler.hits.get("DELETE", 0) > 0
    assert "missing_rate_limit" not in _types(result.findings)  # never burst a DELETE


def test_out_of_scope_endpoint_is_never_requested(vulnerable_url, other_server):
    from framework.security.dast.active import urllib_transport

    sent: List[str] = []
    real = urllib_transport(timeout=5)

    def recording(method, url, headers, data):
        sent.append(urlsplit(url).netloc)
        return real(method, url, headers, data)

    escape = f"@{urlsplit(other_server).netloc}/x"  # base_url + this path names another host
    result = _active_analyzer(transport=recording).test_api(
        vulnerable_url, None, [{"path": escape, "method": "GET"}, {"path": "/data", "method": "GET"}]
    )
    assert sent and set(sent) == {urlsplit(vulnerable_url).netloc}
    assert _RecordingHandler.hits == {}
    assert any("outside the authorized host" in f.title for f in result.findings)
    assert "cors_misconfiguration" in _types(result.findings)  # the in-scope endpoint was still scanned


def test_request_outside_scope_is_refused(vulnerable_url, other_server):
    scanner = ActiveAPIScanner(authorized=True, rate_limit_rps=0)
    with pytest.raises(ActiveScanNotAuthorizedError):
        scanner.scan_endpoint(f"{other_server}/x", scope=vulnerable_url)
    assert _RecordingHandler.hits == {}


def test_unreachable_endpoint_does_not_abort_the_scan():
    server, base = _serve(_DeadPathHandler)
    try:
        result = _active_analyzer().test_api(
            base, None, [{"path": "/dead", "method": "GET"}, {"path": "/data", "method": "GET"}]
        )
    finally:
        server.shutdown()
    dead = [f for f in result.findings if f.endpoint == "/dead"]
    assert [f.title for f in dead] == ["Not tested: endpoint unreachable"]
    assert "cors_misconfiguration" in _types(f for f in result.findings if f.endpoint == "/data")


class _WafHandler(_BaseHandler):
    """/search leaks a SQL error for a quote but drops the connection on the traversal payload (as a
    WAF resetting on attack strings does); otherwise answers 200 with a reflected CORS origin.
    /trunc promises 100 bytes, sends 5 and closes (a truncated response)."""

    def route(self) -> None:
        self._count()
        if urlsplit(self.path).path == "/trunc":
            self.send_response(200)
            self.send_header("Content-Length", "100")
            self.end_headers()
            self.wfile.write(b"short")
            self.close_connection = True
            return
        value = self._params().get("q", "")
        if "etc/passwd" in value:
            self.close_connection = True
            return
        if "'" in value:
            self._send(500, "You have an error in your SQL syntax near ''")
            return
        self._send(200, "ok", extra={"Access-Control-Allow-Origin": self.headers.get("Origin", "")})


@pytest.fixture()
def waf_url():
    server, url = _serve(_WafHandler)
    yield url
    server.shutdown()


def test_failed_probe_keeps_confirmed_findings_and_runs_the_other_checks(waf_url):
    result = _active_analyzer().test_api(waf_url, None, [{"path": "/search", "method": "GET", "params": {"q": "x"}}])
    types = _types(result.findings)
    assert "sql_injection" in types  # confirmed before the traversal probe was dropped
    assert {"missing_rate_limit", "cors_misconfiguration"} <= types  # the later checks still ran
    assert [f.title for f in result.findings].count("Not tested: endpoint unreachable") == 1


def test_truncated_response_does_not_abort_the_scan(waf_url):
    result = _active_analyzer().test_api(
        waf_url, None, [{"path": "/trunc", "method": "GET"}, {"path": "/search", "method": "GET"}]
    )
    assert "Not tested: endpoint unreachable" in [f.title for f in result.findings if f.endpoint == "/trunc"]
    assert "cors_misconfiguration" in _types(f for f in result.findings if f.endpoint == "/search")


def test_post_and_unknown_methods_are_not_probed_by_default(other_server):
    result = _active_analyzer().test_api(
        other_server,
        {"Authorization": _VALID_TOKEN},
        [
            {"path": "/transfers", "method": "POST", "params": {"amount": "1"}},
            {"path": "/m", "method": "MERGE", "params": {"q": "x"}},
        ],
    )
    assert _RecordingHandler.hits == {}
    assert [f.severity for f in result.findings] == [DASTSeverity.INFO, DASTSeverity.INFO]
    assert all("state-changing" in f.title for f in result.findings)


def test_analyze_api_keeps_probes_on_the_authorized_host(other_server):
    # "http://127.0.0.1" + ":<port>/x" is a different origin (another port): it must never be requested.
    escape = f":{urlsplit(other_server).port}/x"
    findings = _active_analyzer().analyze_api(
        "http://127.0.0.1", [{"path": escape, "method": "GET", "params": {"q": "1"}}], _VALID_TOKEN
    )
    assert _RecordingHandler.hits == {}
    assert [f.title for f in findings] == ["Not tested: endpoint outside the authorized host"]
