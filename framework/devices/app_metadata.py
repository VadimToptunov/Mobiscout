"""
App-metadata resolution — read an installed/source app's manifest or Info.plist
for a crawl config. Shared by the deeplink discovery and the pre-crawl permission
preset, which both need "the app's declared X" from the same two sources.

Best-effort: a missing tool / file yields an empty result, never an exception.
"""

from __future__ import annotations

import re
import subprocess
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

ANDROID_NS = "http://schemas.android.com/apk/res/android"


def ios_app_plist(config: Dict[str, Any]) -> bytes:
    """The iOS app's Info.plist bytes. An explicit ``ios_plist`` path in the config
    wins; otherwise the installed app's plist via ``simctl get_app_container``.
    Returns ``b''`` when it can't be read. ``simctl`` returns the raw (often binary)
    plist — ``plistlib`` reads both formats."""
    explicit = config.get("ios_plist")
    if explicit:
        try:
            return Path(explicit).read_bytes()
        except OSError:
            return b""
    udid, package = config.get("udid"), config.get("package")
    if not udid or not package:
        return b""
    try:
        r = subprocess.run(
            ["xcrun", "simctl", "get_app_container", udid, package, "app"],
            capture_output=True,
            text=True,
            # text=True alone decodes with the locale codepage on Windows, where a
            # non-ASCII path raises UnicodeDecodeError; pin UTF-8 with replacement.
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
        app_dir = r.stdout.strip()
        if r.returncode != 0 or not app_dir:
            return b""
        plist = Path(app_dir) / "Info.plist"
        return plist.read_bytes() if plist.is_file() else b""
    except (subprocess.SubprocessError, OSError):
        return b""


def android_manifest(config: Dict[str, Any]) -> str:
    """The app's ``AndroidManifest.xml`` text. An explicit ``android_manifest`` path
    in the config wins; otherwise the one under the config's source dir that declares
    intent-filters / permissions. Returns ``''`` if not found. A binary apk manifest
    needs aapt to decode and is a separate path we don't take here."""
    explicit = config.get("android_manifest")
    if explicit:
        try:
            return Path(explicit).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
    source = config.get("source") or config.get("source_dir")
    if not source:
        return ""
    for candidate in Path(source).rglob("AndroidManifest.xml"):
        try:
            text = candidate.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if "<manifest" in text and ("intent-filter" in text or "uses-permission" in text):
            return text
    return ""


def android_manifests(config: Dict[str, Any]) -> List[str]:
    """Every ``AndroidManifest.xml`` text the app's source declares — an explicit
    ``android_manifest`` path alone, else each manifest under the source dir. A project
    has several (a Flutter app's ``src/debug`` one holding only INTERNET, a library
    module's), and what the app declares is their union, not the first one found.
    Empty if none was read."""
    explicit = config.get("android_manifest")
    paths = [Path(explicit)] if explicit else []
    source = config.get("source") or config.get("source_dir")
    if not explicit and source:
        paths = sorted(Path(source).rglob("AndroidManifest.xml"))
    texts = []
    for path in paths:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if explicit or "<manifest" in text:
            texts.append(text)
    return texts


def android_namespace(config: Dict[str, Any]) -> Optional[str]:
    """The package the app's ``R`` class is generated in, which differs from the installed package
    when the build adds an ``applicationIdSuffix`` (``de.danoeh.antennapod.debug`` installed, R in
    ``de.danoeh.antennapod``). The first that tells, of:

    * the config's ``namespace`` (set by :func:`~framework.crawler.pipeline.run_kit` from the
      installed app, :func:`r_package_on_device`);
    * the source folder (the project or the app module): its app module's Gradle ``namespace``
      (:func:`namespace_in_source`);
    * the build at ``build_path``: the R class its code holds (:func:`r_package_in_apk`).

    None when none tells."""
    explicit = config.get("namespace")
    if explicit:
        return str(explicit)
    package = config.get("package") or ""
    source = config.get("source") or config.get("source_dir")
    from_source = namespace_in_source(Path(source), package, config.get("app_activity")) if source else None
    return from_source or r_package_in_apk(config.get("build_path"), package)


def namespace_in_source(root: Path, package: str, activity: Optional[str] = None) -> Optional[str]:
    """The Gradle ``namespace`` of the application module under ``root`` that installs as
    ``package``. A library module's is never taken. Two application modules can install as the
    same package (AntennaPod's phone app and its Wear OS app both build
    ``de.danoeh.antennapod.debug``): the one whose manifest declares the crawl's launch
    ``activity`` is the app. None when the source cannot tell them apart."""
    from framework.devices.project_scan import android_modules

    apps = [m for m in android_modules(root) if m.packages]
    exact = [m for m in apps if package in m.packages]
    prefixed = [m for m in apps if any(package.startswith(p + ".") for p in m.packages)]
    for matches in (exact, prefixed):
        if len({m.namespace for m in matches}) > 1 and activity:
            matches = [m for m in matches if _declares_activity(m.directory, m.namespace, activity)]
        namespaces = {m.namespace for m in matches}
        if len(namespaces) == 1:
            return namespaces.pop()
        if namespaces:
            return None  # several application modules build this package, and nothing says which
    return apps[0].namespace if len(apps) == 1 else None


# An ``<activity>`` / ``<activity-alias>`` element's ``android:name``.
_ACTIVITY_NAME = re.compile(r"""<activity(?:-alias)?\b[^>]*?\bandroid:name\s*=\s*["']([^"']+)["']""", re.S)


def _declares_activity(module_dir: Path, namespace: str, activity: str) -> bool:
    """Whether a manifest of the module (any source set) declares ``activity``: fully qualified,
    or relative (``.activity.SplashActivity``) as Appium takes it."""
    for manifest in sorted(module_dir.glob("src/*/AndroidManifest.xml")):
        try:
            text = manifest.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for name in _ACTIVITY_NAME.findall(text):
            full = namespace + name if name.startswith(".") else name if "." in name else f"{namespace}.{name}"
            if full == activity or (activity.startswith(".") and full.endswith(activity)):
                return True
    return False


# An R class (or one of its nested classes) as a dex type descriptor: ``Lde/danoeh/antennapod/R;``,
# ``Lde/danoeh/antennapod/R$id;``. Dex files store type names as plain strings.
_DEX_R_CLASS = re.compile(rb"L((?:[A-Za-z_$][\w$]*/)+)R(?:\$[\w$]+)?;")
_DEX_FILE = re.compile(r"classes\d*\.dex")


def r_package_in_apk(apk: Optional[str], package: str) -> Optional[str]:
    """The package of the app's own R class in the APK at ``apk``: of the R classes its dex files
    hold (the app's and every library's), the most specific one whose package ``package`` is or
    starts with. None for no APK, an unreadable one, or no such R (a minified build may drop it)."""
    if not apk:
        return None
    found: Set[str] = set()
    try:
        with zipfile.ZipFile(apk) as z:
            for name in z.namelist():
                if _DEX_FILE.fullmatch(name):
                    found.update(m.group(1)[:-1].decode("ascii") for m in _DEX_R_CLASS.finditer(z.read(name)))
    except (OSError, zipfile.BadZipFile, UnicodeDecodeError):
        return None
    owners = [p.replace("/", ".") for p in found]
    owners = [p for p in owners if package == p or package.startswith(p + ".")]
    return max(owners, key=len) if owners else None


def r_package_on_device(serial: Optional[str], package: str) -> Optional[str]:
    """:func:`r_package_in_apk` of the app installed on the device: its base APK, pulled with
    ``adb``. For a crawl given neither source nor build, as the IDE and the CLI run it. None when
    the device does not answer."""
    adb = ["adb", *(["-s", serial] if serial else [])]
    try:
        listed = subprocess.run(
            [*adb, "shell", "pm", "path", package], capture_output=True, text=True, errors="replace", timeout=15
        )
        paths = [
            line.split(":", 1)[1].strip() for line in (listed.stdout or "").splitlines() if line.startswith("package:")
        ]
        base = next((p for p in paths if p.endswith("/base.apk")), paths[0] if paths else None)
        if not base:
            return None
        with tempfile.TemporaryDirectory() as tmp:
            local = str(Path(tmp) / "base.apk")
            pulled = subprocess.run([*adb, "pull", base, local], capture_output=True, text=True, timeout=120)
            return r_package_in_apk(local, package) if pulled.returncode == 0 else None
    except (subprocess.SubprocessError, OSError):
        return None
