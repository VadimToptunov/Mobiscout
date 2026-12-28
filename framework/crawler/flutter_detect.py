"""
Is the app under test a Flutter app? Read off the app itself, not only its UI dump.

``parse_screen`` tags a screen ``flutter`` when its dump names a Flutter class. On current
Flutter / Android 14 the uiautomator tree names none: the ``FlutterView`` is reported as an
``android.widget.FrameLayout`` and every semantics node as an ``android.view.View``, so a Flutter
app read as a native one, and a kit meant for native Views (Espresso) was written for it. So the
app is also checked where Flutter cannot hide:

* its source: a ``pubspec.yaml`` that depends on the Flutter SDK (the Android module the IDE
  detects is ``<project>/android/app``, so the folders above it are looked at too);
* its build: ``lib/<abi>/libflutter.so`` in the APK;
* the running app: an ``io.flutter.`` view in its activity's view hierarchy
  (``adb shell dumpsys activity top``), for an installed app given with neither.

Best-effort and silent: anything unreadable is "no evidence", never an error.
"""

from __future__ import annotations

import re
import subprocess
import zipfile
from dataclasses import replace
from pathlib import Path
from typing import Any, Dict, Optional

from framework.crawler.models import CrawlResult

# A pubspec dependency on the Flutter SDK (``flutter:\n    sdk: flutter``) — a plain Dart package has none.
_FLUTTER_SDK = re.compile(r"^\s+sdk:\s*flutter\s*$", re.M)
_LIBFLUTTER = re.compile(r"^lib/[^/]+/libflutter\.so$")
# How far above the given source folder a pubspec.yaml is looked for: android/app -> the project.
_PUBSPEC_LEVELS = 3


def flutter_in_source(source: Optional[str]) -> bool:
    """Whether the source folder, or a folder up to two levels above it, holds a ``pubspec.yaml``
    that depends on the Flutter SDK."""
    if not source:
        return False
    folder = Path(source)
    for candidate in [folder, *folder.parents][:_PUBSPEC_LEVELS]:
        try:
            if _FLUTTER_SDK.search((candidate / "pubspec.yaml").read_text(encoding="utf-8", errors="replace")):
                return True
        except OSError:
            continue
    return False


def flutter_in_apk(apk: Optional[str]) -> bool:
    """Whether the APK carries the Flutter engine (``lib/<abi>/libflutter.so``)."""
    if not apk:
        return False
    try:
        with zipfile.ZipFile(apk) as z:
            return any(_LIBFLUTTER.match(name) for name in z.namelist())
    except (OSError, zipfile.BadZipFile):
        return False


def flutter_on_device(serial: Optional[str], package: str) -> bool:
    """Whether the app's activity on screen hosts a Flutter view (``io.flutter.``), read from
    ``dumpsys activity top`` — only the app's own ``ACTIVITY`` sections count."""
    cmd = ["adb", *(["-s", serial] if serial else []), "shell", "dumpsys", "activity", "top"]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
    except (subprocess.SubprocessError, OSError):
        return False
    sections = re.split(r"^\s*ACTIVITY ", out.stdout or "", flags=re.M)[1:]
    return any(s.startswith(f"{package}/") and "io.flutter." in s for s in sections)


def flutter_app(config: Dict[str, Any]) -> bool:
    """Whether the config's source folder or build says the app is a Flutter app (no device)."""
    source = config.get("source") or config.get("source_dir")
    return flutter_in_source(source) or flutter_in_apk(config.get("build_path"))


def with_project_toolkit(result: CrawlResult, config: Dict[str, Any]) -> CrawlResult:
    """``result`` read as a Flutter app's (:func:`as_flutter`) when the config's source folder or
    build says the app is one; else ``result`` itself."""
    return as_flutter(result) if flutter_app(config) else result


def as_flutter(result: CrawlResult) -> CrawlResult:
    """``result`` with each screen read as native retagged ``flutter`` (a WebView page or a
    screen already tagged keeps its toolkit). A copy; the caller's result is unchanged."""
    screens = {fp: replace(s, toolkit="flutter") if s.toolkit == "native" else s for fp, s in result.screens.items()}
    return replace(result, screens=screens)
