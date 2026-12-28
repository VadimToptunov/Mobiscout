"""Pre-crawl environment checks — catch the failures that give cryptic errors.

The most common dead-end when crawling Android over Appium/UiAutomator2 is a
running Appium **server** that has no ``ANDROID_HOME``/``ANDROID_SDK_ROOT`` in its
environment. adb still works (it's on ``PATH``) so the session gets far enough to
fail deep inside UiAutomator2 with an opaque message. We can't change a running
server's env, but we *can* detect the SDK on this machine and turn the dead-end
into an actionable diagnosis.

Everything here is pure and side-effect-free except :func:`ensure_android_home`,
which self-heals *this* process's env (so the adb subprocesses Mobiscout spawns
inherit ``ANDROID_HOME``). The HTTP and subprocess seams are the module-level
``requests`` and ``subprocess`` so tests can stub them without a real Appium/adb.
"""

from __future__ import annotations

import json
import os
import platform
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests

# Appium's status endpoint returns a short read; keep the timeout tight so a
# preflight never stalls the CLI when the server is unreachable.
_STATUS_TIMEOUT = 3.0
_DRIVER_LIST_TIMEOUT = 20.0
_VERSION_TIMEOUT = 5.0

# name@version, e.g. "uiautomator2@2.34.1" in the text form of `driver list`.
_DRIVER_LINE = re.compile(r"([A-Za-z0-9_-]+)@(\d+\.\d+(?:\.\d+)?)")

# First dotted-number group in a `node`/`npm --version` line (e.g. "v20.11.0").
_VERSION_NUM = re.compile(r"(\d+)(?:\.\d+)*")

# npm bundled with Node >= 23 is >= 11. There Appium's in-place `driver update`
# fails: it runs `npm install --global-style` over the *existing* extension tree,
# which current npm mishandles ("Cannot read properties of null (reading
# 'package')"). A fresh install is unaffected, so the fix is to reinstall the
# driver (uninstall + install), NOT to downgrade Node/npm — verified on Appium
# 3.6 + npm 11. Installed drivers keep working either way.
_NPM_BREAKING_MAJOR = 11
_NODE_BREAKING_MAJOR = 23

# Injectable getter of ``(node_version, npm_version)`` so the health check is
# testable without a real node/npm on the machine.
VersionGetter = Callable[[], Tuple[Optional[str], Optional[str]]]


@dataclass
class PreflightResult:
    """One environment check outcome, phrased for a human.

    Attributes:
        name: Short label for the check (e.g. ``"ANDROID_HOME"``).
        ok: True if the check is not a hard failure (pass or warn).
        level: ``"pass"``, ``"warn"``, or ``"fail"``.
        detail: Human-readable description of what was found.
        fix: A copy-pasteable remedy, empty when nothing to fix.
    """

    name: str
    ok: bool
    level: str
    detail: str
    fix: str = ""


def _has_adb(sdk: Path) -> bool:
    """Return True if ``sdk`` looks like a real SDK (has ``platform-tools/adb``)."""
    tools = sdk / "platform-tools"
    return (tools / "adb").exists() or (tools / "adb.exe").exists()


def _candidate_sdk_dirs() -> List[Path]:
    """Common per-OS install locations for the Android SDK, most-likely first."""
    home = Path.home()
    system = platform.system()
    if system == "Darwin":
        return [home / "Library" / "Android" / "sdk"]
    if system == "Windows":
        local = os.environ.get("LOCALAPPDATA")
        base = Path(local) if local else home / "AppData" / "Local"
        return [base / "Android" / "Sdk"]
    return [home / "Android" / "Sdk"]


def resolve_android_home() -> Optional[str]:
    """Find a usable Android SDK path, or ``None``.

    Prefers a valid ``ANDROID_HOME``/``ANDROID_SDK_ROOT`` (set *and* containing a
    ``platform-tools/adb``); otherwise probes the common per-OS SDK locations and
    returns the first that actually holds an adb. Pure — reads env and filesystem
    only, mutates nothing.
    """
    for var in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        val = os.environ.get(var)
        if val and _has_adb(Path(val)):
            return val
    for candidate in _candidate_sdk_dirs():
        if _has_adb(candidate):
            return str(candidate)
    return None


def _env_android_home() -> Optional[str]:
    """The SDK path exported in this process's env (``ANDROID_HOME`` first), or ``None``."""
    return os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT")


def ensure_android_home() -> Optional[str]:
    """Self-heal this process's env with a detected SDK when it's unset or broken.

    A *valid* ``ANDROID_HOME``/``ANDROID_SDK_ROOT`` (set and holding a
    ``platform-tools/adb``) is returned untouched. A set-but-broken one — a moved
    or deleted SDK — is not trusted: passing it on reproduces the exact opaque
    UiAutomator2 failure this module exists to catch. In both the unset and the
    broken case, if :func:`resolve_android_home` finds a real SDK, set *both*
    variables in ``os.environ`` (so the adb subprocesses Mobiscout spawns inherit
    them) and return that path. Returns ``None`` when nothing usable is found.
    """
    detected = resolve_android_home()
    if detected and detected != _env_android_home():
        os.environ["ANDROID_HOME"] = detected
        os.environ["ANDROID_SDK_ROOT"] = detected
    return detected


def appium_status(server: str) -> Tuple[bool, Optional[str]]:
    """Probe ``<server>/status`` and report ``(reachable, version)``.

    Uses a short timeout and never raises: any connection, HTTP, or parse problem
    is reported as ``(False, None)`` (unreachable) or ``(True, None)`` (reachable
    but version unknown). The version is read from ``value.build.version`` in the
    W3C-style status payload when present.
    """
    url = server.rstrip("/") + "/status"
    try:
        resp = requests.get(url, timeout=_STATUS_TIMEOUT)
    except Exception:
        return False, None
    if resp.status_code != 200:
        return False, None
    try:
        data: Any = resp.json()
    except Exception:
        return True, None
    version: Optional[str] = None
    value = data.get("value") if isinstance(data, dict) else None
    if isinstance(value, dict):
        build = value.get("build")
        if isinstance(build, dict) and isinstance(build.get("version"), str):
            version = build["version"]
    return True, version


def _parse_driver_list(out: str) -> Dict[str, str]:
    """Parse ``appium driver list --installed`` output (JSON or text) to name->version."""
    out = out.strip()
    if not out:
        return {}

    # JSON form: {"uiautomator2": {"version": "2.34.1", "installed": true}, ...}
    start = out.find("{")
    if start != -1:
        try:
            data: Any = json.loads(out[start:])
        except (json.JSONDecodeError, ValueError):
            data = None
        if isinstance(data, dict):
            parsed: Dict[str, str] = {}
            for name, info in data.items():
                if isinstance(info, dict):
                    if info.get("installed") is False:
                        continue
                    ver = info.get("version") or info.get("appiumVersion") or ""
                    parsed[str(name)] = str(ver)
                else:
                    parsed[str(name)] = ""
            if parsed:
                return parsed

    # Text form: "- uiautomator2@2.34.1 [installed (npm)]".
    text_parsed: Dict[str, str] = {}
    for line in out.splitlines():
        match = _DRIVER_LINE.search(line)
        if match and "installed" in line.lower():
            text_parsed[match.group(1)] = match.group(2)
    return text_parsed


def installed_appium_drivers() -> Dict[str, str]:
    """Return installed Appium drivers as ``{name: version}``; ``{}`` on any failure.

    Shells out to ``appium driver list --installed --json`` and parses the JSON
    (falling back to the human-readable text form). Any missing binary, non-zero
    exit, timeout, or unparseable output yields an empty dict rather than raising.
    """
    try:
        proc = subprocess.run(
            ["appium", "driver", "list", "--installed", "--json"],
            capture_output=True,
            text=True,
            # text=True alone decodes with the locale codepage on Windows, where
            # Appium's ✔/✖ glyphs raise UnicodeDecodeError; pin UTF-8 instead.
            encoding="utf-8",
            errors="replace",
            timeout=_DRIVER_LIST_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    # Appium prints the list to stderr; merge both streams before parsing.
    return _parse_driver_list((proc.stdout or "") + (proc.stderr or ""))


def _tool_version(cmd: List[str]) -> Optional[str]:
    """Run a ``--version``-style command and return the version string, or ``None``.

    Never raises: a missing binary, non-zero exit, timeout, or empty output all
    yield ``None``. Both stdout and stderr are considered (``node``/``npm`` print
    to stdout, but be liberal). The leading ``v`` on ``node --version`` is kept as
    the tool prints it — callers compare majors via :func:`_major`.
    """
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_VERSION_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    out = ((proc.stdout or "") + (proc.stderr or "")).strip()
    return out or None


def node_npm_versions() -> Tuple[Optional[str], Optional[str]]:
    """Return ``(node_version, npm_version)`` as printed by the tools, or ``None``.

    Shells out to ``node --version`` and ``npm --version`` independently — either
    may be ``None`` when that binary is absent or fails. Never raises.
    """
    return _tool_version(["node", "--version"]), _tool_version(["npm", "--version"])


def _major(version: Optional[str]) -> Optional[int]:
    """Extract the leading major-version integer from a version string, or ``None``."""
    if not version:
        return None
    match = _VERSION_NUM.search(version)
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


def driver_manager_remediation(node: Optional[str], npm: Optional[str]) -> str:
    """The actionable fix for the npm >= 11 in-place ``driver update`` breakage.

    Names the detected versions so the message is concrete, then gives the
    *verified* non-destructive fix: update by reinstalling the driver. Appium's
    in-place update shells out to ``npm install --global-style`` over the existing
    extension tree (which current npm mishandles), but a fresh install does not —
    so ``uninstall`` + ``install`` updates cleanly with no Node/npm change.
    """
    ver = f"Node {node or '?'} / npm {npm or '?'}"
    return (
        f"Appium's in-place `driver update` fails on {ver}: it runs "
        "`npm install --global-style` over the existing driver tree, which current "
        "npm mishandles (`Cannot read properties of null (reading 'package')`). "
        "A fresh install is unaffected, so update by reinstalling the driver: "
        "`appium driver uninstall <name> && appium driver install <name>` "
        "(uiautomator2 for Android, xcuitest for iOS). No Node/npm downgrade is "
        "needed and installed drivers keep working."
    )


def driver_manager_healthy(
    get_versions: VersionGetter = node_npm_versions,
) -> Tuple[bool, Optional[str]]:
    """Report whether Appium's in-place ``driver update`` works here.

    UNHEALTHY (``ok=False``) when npm major >= 11 (equivalently Node major >= 23):
    Appium's in-place update shells out to ``npm install --global-style`` over the
    existing driver tree, which current npm mishandles — ``appium driver update``
    then dies with ``Cannot read properties of null (reading 'package')``. A fresh
    install is unaffected, so this only blocks in-place updates (reinstall works);
    installed drivers keep running. The reason names the versions.

    HEALTHY (``ok=True``, reason ``None``) when npm/node are below the breaking
    majors, or when neither version is known — with no versions we can't diagnose,
    so we don't cry wolf. ``get_versions`` is injectable for tests.
    """
    node, npm = get_versions()
    npm_major = _major(npm)
    node_major = _major(node)

    unhealthy = (npm_major is not None and npm_major >= _NPM_BREAKING_MAJOR) or (
        node_major is not None and node_major >= _NODE_BREAKING_MAJOR
    )
    if unhealthy:
        reason = (
            f"npm {npm or '?'} (Node {node or '?'}) breaks Appium's in-place "
            "`driver update` (--global-style over an existing tree); update by "
            "reinstalling the driver instead"
        )
        return False, reason
    return True, None


def required_driver(platform: str) -> str:
    """The Appium driver a platform needs: ``xcuitest`` for iOS, else ``uiautomator2``."""
    return "xcuitest" if platform.lower() == "ios" else "uiautomator2"


# Flutter Route B is served by the appium-flutter-integration-driver, whose
# driverName is "flutter-integration" (automationName "FlutterIntegration"). The
# legacy, deprecated appium-flutter-driver registers as "flutter" — a DIFFERENT
# name that does not serve Route B. Both can appear in `appium driver list`, so
# they are matched exactly, never as a "flutter" substring.
FLUTTER_INTEGRATION_DRIVER = "flutter-integration"
_LEGACY_FLUTTER_DRIVER = "flutter"
FLUTTER_INTEGRATION_INSTALL = "appium driver install --source npm appium-flutter-integration-driver"
# The driver alone reads no app's widget tree: the app must run the integration server, which only
# a build made for it does (appium-flutter-integration-driver README, "Install the Flutter
# Integration Driver"). A stock APK/IPA cannot be driven over Route B; it gets Route A.
FLUTTER_ROUTE_B_APP_BUILD = (
    "Route B also needs the app built for it: add the appium_flutter_server dev dependency to its "
    "pubspec.yaml and an integration_test/appium_test.dart entry point that calls initializeTest(app: ...), "
    "then build that target (Android: ./gradlew app:assembleDebug "
    "-Ptarget=`pwd`/../integration_test/appium_test.dart; iOS: flutter build ios "
    "integration_test/appium_test.dart --simulator). A stock APK/IPA cannot be driven over Route B: "
    "its crawl uses Route A (the semantics Flutter exposes to accessibility) with the regular driver."
)


def flutter_route_b_status(drivers: Optional[Dict[str, str]] = None) -> PreflightResult:
    """Whether this machine can drive a Flutter app over Route B (the real widget tree).

    Route B needs the appium-flutter-integration-driver (driverName
    ``flutter-integration``). The legacy appium-flutter-driver (``flutter``) is
    deprecated and does NOT serve it; the two names are matched exactly (both can
    co-occur in ``appium driver list``). ``drivers`` (``{name: version}``) is
    injectable for tests; by default it reads :func:`installed_appium_drivers`.

    Never a hard failure (``ok=True``): Flutter support is optional, like Appium
    itself — ``pass`` when the integration driver is present, else ``warn`` with the
    install command as the fix (only the command: ``doctor --fix`` runs it) and what Route B
    needs of the app in the detail.
    """
    if drivers is None:
        drivers = installed_appium_drivers()
    if FLUTTER_INTEGRATION_DRIVER in drivers:
        ver = drivers[FLUTTER_INTEGRATION_DRIVER]
        detail = f"{FLUTTER_INTEGRATION_DRIVER} installed" + (f" (v{ver})" if ver else "")
        detail += (
            "; Route B also needs the app built with the appium_flutter_server dev dependency and an "
            "integration_test/appium_test.dart entry point (a stock APK/IPA gets Route A)"
        )
        return PreflightResult("Flutter driver", True, "pass", detail)
    if _LEGACY_FLUTTER_DRIVER in drivers:
        return PreflightResult(
            "Flutter driver",
            True,
            "warn",
            "only the legacy appium-flutter-driver ('flutter') is installed — it is "
            f"deprecated and does not serve Route B (the real widget tree). {FLUTTER_ROUTE_B_APP_BUILD}",
            fix=FLUTTER_INTEGRATION_INSTALL,
        )
    return PreflightResult(
        "Flutter driver",
        True,
        "warn",
        "the Flutter integration driver is not installed (Route B needs it to read the widget tree). "
        + FLUTTER_ROUTE_B_APP_BUILD,
        # A command alone: `doctor --fix` runs it, reading the driver name off its last word.
        fix=FLUTTER_INTEGRATION_INSTALL,
    )


def _check_android_home(results: List[PreflightResult]) -> None:
    """Append the ANDROID_HOME check, self-healing this process's env when possible."""
    pre_set = _env_android_home()
    # A set-but-broken path is worse than an unset one: it looks configured while
    # UiAutomator2 dies on it, so it is reported rather than passed.
    pre_valid = _has_adb(Path(pre_set)) if pre_set else False
    detected = ensure_android_home()
    if detected and pre_valid:
        results.append(PreflightResult("ANDROID_HOME", True, "pass", f"Android SDK at {detected}"))
    elif detected and pre_set:
        results.append(
            PreflightResult(
                "ANDROID_HOME",
                True,
                "warn",
                f"ANDROID_HOME={pre_set} has no platform-tools/adb; using the SDK detected at {detected}",
                fix=f"export ANDROID_HOME={detected}",
            )
        )
    elif detected:
        # Healed our own env, but a *separately launched* Appium server won't have it.
        results.append(
            PreflightResult(
                "ANDROID_HOME",
                True,
                "warn",
                f"ANDROID_HOME was unset; detected an Android SDK at {detected}",
                fix=f"export ANDROID_HOME={detected}",
            )
        )
    elif pre_set:
        results.append(
            PreflightResult(
                "ANDROID_HOME",
                False,
                "fail",
                f"ANDROID_HOME={pre_set} has no platform-tools/adb, and no Android SDK was found elsewhere",
                fix="Point ANDROID_HOME at a real Android SDK (the directory holding platform-tools/adb)",
            )
        )
    else:
        results.append(
            PreflightResult(
                "ANDROID_HOME",
                False,
                "fail",
                "No Android SDK found (ANDROID_HOME/ANDROID_SDK_ROOT unset)",
                fix="Install the Android SDK and set ANDROID_HOME to its path",
            )
        )


def preflight(platform: str, driver: str, server: str) -> List[PreflightResult]:
    """Run the environment checks that matter for a given crawl configuration.

    Fast and side-effect-free except that it calls :func:`ensure_android_home` to
    self-heal this process's env. Checks, in order:

    * ANDROID_HOME — only when it matters (Android; iOS never needs it).
    * Appium server reachability — only when a server is needed (iOS, or the
      Android ``appium`` driver).
    * The required Appium driver being installed — same server condition.

    Args:
        platform: ``"android"`` or ``"ios"``.
        driver: Android UI backend — ``"adb"`` (no server) or ``"appium"``.
        server: Appium server URL to probe.

    Returns:
        The checks that applied, as a list of :class:`PreflightResult`.
    """
    results: List[PreflightResult] = []
    plat = platform.lower()
    needs_server = plat == "ios" or driver == "appium"

    if plat == "android":
        _check_android_home(results)

    if needs_server:
        reachable, version = appium_status(server)
        if reachable:
            detail = f"Reachable at {server}" + (f" (v{version})" if version else "")
            results.append(PreflightResult("Appium server", True, "pass", detail))
        else:
            results.append(
                PreflightResult(
                    "Appium server",
                    False,
                    "fail",
                    f"No Appium server reachable at {server}",
                    fix="Start Appium (e.g. `appium`) and retry",
                )
            )

        req = required_driver(plat)
        drivers = installed_appium_drivers()
        if req in drivers:
            ver = drivers[req]
            detail = f"{req} installed" + (f" (v{ver})" if ver else "")
            results.append(PreflightResult(f"Appium driver: {req}", True, "pass", detail))
        else:
            results.append(
                PreflightResult(
                    f"Appium driver: {req}",
                    False,
                    "warn",
                    f"Required Appium driver '{req}' is not installed",
                    fix=f"appium driver install {req}",
                )
            )

    return results
