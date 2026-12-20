"""
The sign-in a crawl used: in the kit's ``.env``, and nowhere else in the kit it builds.

The values are a test account's, and the kit should run as generated, so they are written to
one file at the kit's root, ``.env`` (:func:`kit_env`), which the tests read when the variable
is not set in the environment. Everywhere else a crawl that signed in met them is kept clean:
typed into the sign-in form (the tests name the variable instead, see
:func:`framework.crawler.to_codegen.waypoints_to_steps`), shown back on screen ("Signed in as
qa-user", a remembered username), and in the captured network traffic (the sign-in request's
body). This module removes the last two before anything is written.

A value is matched as a whole token — not inside a longer word or number — so a short username
does not wipe every label that happens to contain it.
"""

from __future__ import annotations

import copy
import json
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple
from urllib.parse import quote, quote_plus

from framework.crawler.models import CrawlElement, CrawlResult
from framework.crawler.to_codegen import OTP_SECRET_ENV, credential_env


def _credentials(waypoints: Optional[List[Any]]) -> Iterator[Tuple[str, str]]:
    """Each secret the crawl's gate waypoints carry (a filled field's value, an authenticator
    secret) with the variable a kit reads it from, as ``(value, variable)``. Waypoint dicts or
    objects."""
    for wp in waypoints or []:
        action = wp.get("action") if isinstance(wp, dict) else getattr(wp, "action", None)
        data = (wp.get("data") if isinstance(wp, dict) else getattr(wp, "data", None)) or {}
        if action == "fill":
            for hint, value in (data.get("fields") or {}).items():
                if value:
                    yield str(value), credential_env(str(hint))
        elif action == "totp" and data.get("secret"):
            yield str(data["secret"]), OTP_SECRET_ENV


def credential_values(waypoints: Optional[List[Any]]) -> Dict[str, str]:
    """Each secret the crawl's gate waypoints carry, mapped to the variable a kit reads it from
    (for redaction: two variables with the same value share one entry)."""
    return dict(_credentials(waypoints))


# The file at a kit's root that holds the sign-in values its tests read (see kit_env).
ENV_FILE = ".env"


def _env_value(value: str) -> str:
    """``value`` quoted for a ``.env`` line that the kits' readers and a POSIX shell (``. ./.env``)
    both read back as ``value``: literal in single quotes, or — when it holds a single quote — in
    double quotes with ``\\ " $ ` `` escaped. (A line break, absurd in a credential, is written
    ``\\n``, which only the kits' readers turn back into one.)"""
    if "'" not in value and "\n" not in value and "\r" not in value:
        return f"'{value}'"
    escaped = "".join("\\" + c if c in '\\"$`' else c for c in value).replace("\n", "\\n").replace("\r", "")
    return f'"{escaped}"'


def kit_env(names: Sequence[str], waypoints: Optional[List[Any]]) -> Optional[str]:
    """The kit's ``.env``: each of ``names`` — the variables its tests read — with the value the
    crawl signed in with (from its gate ``waypoints``), in that order. None when no name has a
    value (no sign-in, or tests that do not reproduce it): the kit then gets no ``.env``."""
    values = {name: value for value, name in _credentials(waypoints)}  # by variable: demo/demo keeps both
    lines = [f"{name}={_env_value(values[name])}" for name in names if name in values]
    if not lines:
        return None
    header = [
        "# The sign-in the crawl used, for the kit's tests (a test account). A variable set in the",
        "# environment wins over the value here. Edit a value here to sign in as another account.",
    ]
    return "\n".join([*header, *lines]) + "\n"


def _pattern(forms: List[str]) -> "re.Pattern[str]":
    """Any of ``forms`` as a whole token, longest first (so a value is replaced whole even when
    another value is part of it)."""
    alternatives = "|".join(re.escape(f) for f in sorted(set(forms), key=len, reverse=True))
    return re.compile(rf"(?<![A-Za-z0-9])(?:{alternatives})(?![A-Za-z0-9])")


def _elements(result: CrawlResult) -> Iterator[CrawlElement]:
    """Every element the result holds: on its screens, their extra snapshots, its transitions
    and its findings."""
    for screen in result.screens.values():
        yield from screen.elements
        for extra in screen.extra_states:
            yield from extra.elements
    for transition in result.transitions:
        yield transition[1]
    for finding in result.findings:
        yield finding.element


def without_credentials(result: CrawlResult, waypoints: Optional[List[Any]]) -> CrawlResult:
    """``result`` with every screen text that shows one of the crawl's credentials blanked, so
    no report, graph or test built from it holds the value (nor asserts on it). A copy: the
    caller's result is unchanged. ``result`` itself when no screen shows one."""
    values = credential_values(waypoints)
    if not values:
        return result
    shown = _pattern(list(values))

    def _shows(element: CrawlElement) -> bool:
        return bool(shown.search(element.text or "") or shown.search(element.content_desc or ""))

    if not any(_shows(e) for e in _elements(result)) and not any(shown.search(f.evidence) for f in result.findings):
        return result
    result = copy.deepcopy(result)
    for element in _elements(result):
        if shown.search(element.text or ""):
            element.text = ""
        if shown.search(element.content_desc or ""):
            element.content_desc = ""
    for finding in result.findings:
        finding.evidence = shown.sub(lambda m: f"<{values[m.group()]}>", finding.evidence)
    return result


def _encodings(value: str) -> List[str]:
    """How ``value`` can appear in a HAR file: as is, JSON-escaped (once in a field, twice in a
    JSON request body held in a field), and URL-encoded (a form body, a query string)."""
    once = [json.dumps(value)[1:-1], json.dumps(value, ensure_ascii=False)[1:-1]]
    return [value, *once, *(json.dumps(v)[1:-1] for v in once), quote(value, safe=""), quote_plus(value)]


def _redact(text: str, values: Dict[str, str]) -> str:
    """``text`` with every encoding of each value replaced by ``<VARIABLE>``."""
    names = {form: name for value, name in values.items() for form in _encodings(value)}
    return _pattern(list(names)).sub(lambda m: f"<{names[m.group()]}>", text)


@contextmanager
def credential_free_har(har: Optional[str], out: Path, waypoints: Optional[List[Any]]) -> Iterator[Optional[str]]:
    """The HAR to derive the kit's API tests and mocks from, with every credential the crawl used
    replaced by ``<VARIABLE>`` (a sign-in request's body holds the password). The capture the
    crawl wrote into the kit is rewritten in place, since it ships with the kit; a HAR passed in
    from elsewhere is left as it is, and a redacted copy is read instead."""
    values = credential_values(waypoints)
    if not har or not values or not Path(har).is_file():
        yield har
        return
    raw = Path(har).read_bytes().decode("utf-8", errors="surrogateescape")
    redacted = _redact(raw, values).encode("utf-8", errors="surrogateescape")
    if Path(har).resolve().is_relative_to(out.resolve()):
        Path(har).write_bytes(redacted)
        yield har
        return
    with tempfile.TemporaryDirectory() as tmp:
        copy_path = Path(tmp) / Path(har).name
        copy_path.write_bytes(redacted)
        yield str(copy_path)
