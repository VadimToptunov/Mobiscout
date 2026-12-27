"""
Deeplink discovery — the URIs an app declares it can be opened with.

A crawler that only taps reaches only what's reachable by tapping; deeplinks are
the app's own shortcuts into deep screens (a trip, a payment, a settings page)
that a tap-walk may never reach. This module *extracts* the declared deeplinks so
they can be listed in the kit and opened as extra crawl seeds.

    Android — AndroidManifest.xml ``<intent-filter>`` with action VIEW + category
              BROWSABLE, over its ``<data>`` scheme/host/path.
    iOS     — Info.plist ``CFBundleURLTypes`` custom schemes.

Pure parsers (bytes/str in, list out) so they're testable without a device; the
``extract_deeplinks`` resolver best-effort finds the manifest/plist for a config
(and always includes any deeplinks listed explicitly in the config).
"""

from __future__ import annotations

import plistlib
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Tuple

from framework.devices.app_metadata import ANDROID_NS as _ANDROID_NS
from framework.devices.app_metadata import android_manifests as _android_manifests
from framework.devices.app_metadata import ios_app_plist as _ios_app_plist


def deeplinks_from_ios_plist(plist: bytes) -> List[str]:
    """Custom URL schemes from an Info.plist's ``CFBundleURLTypes`` as ``scheme://``
    sample URIs. Ignores the http/https universal-link schemes (not app-openable on
    their own). Returns [] on a malformed plist."""
    try:
        data = plistlib.loads(plist)
    except Exception:
        return []
    out: List[str] = []
    for entry in data.get("CFBundleURLTypes", []) or []:
        for scheme in entry.get("CFBundleURLSchemes", []) or []:
            s = str(scheme).strip()
            if s and s not in ("http", "https"):
                out.append(f"{s}://")
    return sorted(set(out))


def deeplinks_from_android_manifest(manifest_xml: str) -> List[str]:
    """Deeplink URIs from an AndroidManifest's browsable VIEW intent-filters.

    For each ``<intent-filter>`` that has both ``action VIEW`` and ``category
    BROWSABLE``, expand its ``<data>`` entries into ``scheme://host/path`` URIs
    (a scheme alone yields ``scheme://``). Returns [] on unparseable XML.
    """
    try:
        root = ET.fromstring(manifest_xml)
    except ET.ParseError:
        return []

    def attr(el: ET.Element, name: str) -> str:
        return el.get(f"{{{_ANDROID_NS}}}{name}") or el.get(name) or ""

    uris: List[str] = []
    for intent in root.iter("intent-filter"):
        actions = {attr(a, "name") for a in intent.findall("action")}
        categories = {attr(c, "name") for c in intent.findall("category")}
        if "android.intent.action.VIEW" not in actions:
            continue
        if "android.intent.category.BROWSABLE" not in categories:
            continue
        schemes = [attr(d, "scheme") for d in intent.findall("data") if attr(d, "scheme")]
        hosts = [attr(d, "host") for d in intent.findall("data") if attr(d, "host")]
        paths = [
            attr(d, "path") or attr(d, "pathPrefix") or attr(d, "pathPattern")
            for d in intent.findall("data")
            if (attr(d, "path") or attr(d, "pathPrefix") or attr(d, "pathPattern"))
        ]
        for scheme in schemes or []:
            if scheme in ("http", "https"):
                continue  # app links; not a custom app-openable scheme on their own
            host = hosts[0] if hosts else ""
            path = paths[0].lstrip("/") if paths else ""
            uri = f"{scheme}://{host}" + (f"/{path}" if path else "")
            uris.append(uri)
    return sorted(set(uris))


def extract_deeplinks(config: Dict[str, Any]) -> List[str]:
    """Declared deeplinks for the app in ``config`` — best-effort, never raises.

    Always includes any URIs listed explicitly under ``deeplinks``; then, by
    platform, the discovered ones (iOS reads the app's Info.plist, Android its
    manifest). Returns a sorted, de-duplicated list of URI templates (possibly
    empty)."""
    return extract_deeplinks_checked(config)[0]


def extract_deeplinks_checked(config: Dict[str, Any]) -> Tuple[List[str], bool]:
    """:func:`extract_deeplinks`, plus whether the app's own declarations were read —
    its AndroidManifest.xml / Info.plist. An empty list from an unread manifest means
    "not checked", not "the app declares none"."""
    explicit = [str(u).strip() for u in (config.get("deeplinks") or []) if str(u).strip()]
    discovered: List[str] = []
    read = False
    platform = config.get("platform", "android")
    try:
        if platform == "ios":
            plist = _ios_app_plist(config)
            read, discovered = bool(plist), deeplinks_from_ios_plist(plist)
        elif platform == "android":
            manifests = _android_manifests(config)  # every manifest: the first may not declare them
            read, discovered = bool(manifests), [u for m in manifests for u in deeplinks_from_android_manifest(m)]
    except Exception:
        read, discovered = False, []
    return sorted(set(explicit) | set(discovered)), read


# Why each platform's declarations can go unread, for the "not checked" line.
_UNREAD = {
    "android": "its AndroidManifest.xml was not read (give the crawl the app's source folder)",
    "ios": "its Info.plist was not read (the installed app was not found on the simulator)",
}


def deeplinks_markdown(uris: List[str], package: str, checked: bool = True, platform: str = "android") -> str:
    """The ``deeplinks.md`` kit artifact. ``checked`` False: the app's manifest/plist was not
    read, so the app's own deeplinks are unknown — said as such, never as "none declared"."""
    why = _UNREAD.get(platform, "its manifest was not read")
    unread = f"Not checked: {why}, so the deeplinks the app declares are unknown."
    if not uris:
        said = unread if not checked else "No browsable deeplinks were declared by the app."
        return f"# Deeplinks — {package}\n\n{said}\n"
    lines = [f"# Deeplinks — {package}", "", f"{len(uris)} declared deeplink(s):", ""]
    lines += [f"- `{u}`" for u in uris]
    if not checked:
        lines += ["", f"These were given to the crawl. {unread}"]
    lines += ["", "Open one with:", "", "```bash", *_open_command(platform, package), "```", ""]
    return "\n".join(lines)


def _open_command(platform: str, package: str) -> List[str]:
    """How to open a deeplink on the kit's own platform — an adb command means nothing for an
    iOS bundle id — or both platforms', each under its name, when the platform is unknown."""
    android = f"adb shell am start -W -a android.intent.action.VIEW -d '<uri>' {package}"
    ios = "xcrun simctl openurl booted '<uri>'"
    if platform == "android":
        return [android]
    if platform == "ios":
        return [ios]
    return ["# Android", android, "# iOS simulator", ios]
