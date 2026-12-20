"""Analyzer extracted from sast_analyzer (mechanical split; see sast/base.py)."""

import logging
from pathlib import Path
from typing import Dict, List, Optional, Tuple
import xml.etree.ElementTree as ET
from xml.parsers import expat

from framework.security import build_type
from framework.security.sast.base import (
    VulnerabilityType,
    Severity,
    SASTFinding,
)

logger = logging.getLogger(__name__)

_ANDROID = "{http://schemas.android.com/apk/res/android}"


def _parse_with_lines(manifest_path: Path) -> Tuple[ET.Element, Dict[ET.Element, int]]:
    """Parse ``manifest_path`` into an ElementTree root plus each element's 1-based source line.

    ElementTree drops positions, so the tree is built from expat events, which know the line of
    every start tag. Namespaced names are rewritten to ElementTree's ``{uri}local`` form.
    """

    def qname(name: str) -> str:
        """``uri}local`` (expat with a ``}`` separator) -> ``{uri}local``."""
        return "{" + name if "}" in name else name

    builder = ET.TreeBuilder()
    lines: Dict[ET.Element, int] = {}
    parser = expat.ParserCreate(namespace_separator="}")

    def start(tag: str, attrs: Dict[str, str]) -> None:
        """Open an element and remember the line its start tag is on."""
        elem = builder.start(qname(tag), {qname(k): v for k, v in attrs.items()})
        lines[elem] = parser.CurrentLineNumber

    parser.StartElementHandler = start
    parser.EndElementHandler = lambda tag: builder.end(qname(tag))
    with open(manifest_path, "rb") as f:
        parser.ParseFile(f)
    return builder.close(), lines


def _attr_line(source: List[str], tag_line: int, attr: str) -> int:
    """The line of ``android:<attr>=`` within the start tag that begins on ``tag_line`` (1-based),
    so a finding about one attribute points at it rather than at the tag; ``tag_line`` if not found."""
    for number in range(tag_line, len(source) + 1):
        text = source[number - 1]
        if f":{attr}=" in text.replace(" ", ""):
            return number
        if ">" in text:  # the start tag ended without it
            break
    return tag_line


def _is_entry_point(component: ET.Element) -> bool:
    """Whether an activity is exported on purpose: the launcher (MAIN + LAUNCHER) or a BROWSABLE
    deep-link target. Both must be exported to work, so "exported without permission" is no finding.
    Only when EVERY intent-filter is such an entry point: any other filter (a custom action, a share
    target) is still open to every app."""
    intent_filters = component.findall("intent-filter")
    if not intent_filters:
        return False
    for intent_filter in intent_filters:
        actions = {a.get(f"{_ANDROID}name") for a in intent_filter.findall("action")}
        categories = {c.get(f"{_ANDROID}name") for c in intent_filter.findall("category")}
        if "android.intent.category.BROWSABLE" in categories:
            continue
        if "android.intent.action.MAIN" in actions and "android.intent.category.LAUNCHER" in categories:
            continue
        return False
    return True


class AndroidManifestAnalyzer:
    """
    Android Manifest Security Analyzer

    Analyzes AndroidManifest.xml for security issues.
    """

    def analyze(self, manifest_path: Path, scan_root: Optional[Path] = None) -> List[SASTFinding]:
        """Analyze AndroidManifest.xml (``scan_root``: the scanned directory, whose own path says
        nothing about the build variant)."""
        findings = []

        try:
            root, lines = _parse_with_lines(manifest_path)
            source = manifest_path.read_text(encoding="utf-8", errors="ignore").splitlines()

            # Check application attributes
            app = root.find(".//application")
            if app is not None:
                # Debuggable: expected in a debug build's manifest (AGP sets it), high otherwise.
                debuggable = app.get("{http://schemas.android.com/apk/res/android}debuggable")
                if debuggable == "true":
                    debug = build_type.manifest_debug_reason("\n".join(source), manifest_path, scan_root)
                    findings.append(
                        SASTFinding(
                            vulnerability_type=VulnerabilityType.DEBUGGABLE,
                            severity=Severity.INFO if debug else Severity.HIGH,
                            title=build_type.DEBUG_BUILD_TITLE if debug else "Application is debuggable",
                            description=(
                                f"The app is debuggable because this is a debug build: {debug}"
                                if debug
                                else "android:debuggable='true' in a manifest that is not a debug build's: "
                                "the app it builds can be debugged"
                            ),
                            file_path=str(manifest_path),
                            line_number=_attr_line(source, lines.get(app, 1), "debuggable"),
                            recommendation=(
                                build_type.DEBUG_BUILD_ADVICE
                                if debug
                                else "Remove android:debuggable from the manifest; the build type sets it"
                            ),
                            cwe_id="CWE-489",
                            owasp_category="M8: Security Misconfiguration",
                        )
                    )

                # Backup: an explicit "true" is a choice to review; an absent attribute is only the
                # platform default, whose effect depends on targetSdk, so it is a low note.
                backup = app.get("{http://schemas.android.com/apk/res/android}allowBackup")
                if backup == "true":
                    findings.append(
                        SASTFinding(
                            vulnerability_type=VulnerabilityType.BACKUP_ENABLED,
                            severity=Severity.MEDIUM,
                            title="Application backup enabled",
                            description="App data can be backed up and potentially extracted",
                            file_path=str(manifest_path),
                            line_number=_attr_line(source, lines.get(app, 1), "allowBackup"),
                            recommendation="Set android:allowBackup='false' unless explicitly needed",
                            cwe_id="CWE-530",
                            owasp_category="M9: Insecure Data Storage",
                        )
                    )
                elif backup is None:
                    findings.append(
                        SASTFinding(
                            vulnerability_type=VulnerabilityType.BACKUP_ENABLED,
                            severity=Severity.LOW,
                            title="android:allowBackup is not set (defaults to true)",
                            description="Without android:allowBackup the platform default (true) applies, so app "
                            "data is included in backups. What that covers depends on targetSdk: from targetSdk 31 "
                            "(Android 12) allowBackup='false' no longer stops device-to-device transfer, which "
                            "android:dataExtractionRules controls instead",
                            file_path=str(manifest_path),
                            line_number=lines.get(app, 1),
                            recommendation="Set android:allowBackup explicitly; on targetSdk 31+ also declare "
                            "android:dataExtractionRules to exclude sensitive data",
                            cwe_id="CWE-530",
                            owasp_category="M9: Insecure Data Storage",
                        )
                    )

                # Cleartext traffic
                cleartext = app.get("{http://schemas.android.com/apk/res/android}usesCleartextTraffic")
                if cleartext == "true":
                    findings.append(
                        SASTFinding(
                            vulnerability_type=VulnerabilityType.CLEARTEXT_TRANSMISSION,
                            severity=Severity.HIGH,
                            title="Cleartext traffic allowed",
                            description="Application allows unencrypted HTTP traffic",
                            file_path=str(manifest_path),
                            line_number=_attr_line(source, lines.get(app, 1), "usesCleartextTraffic"),
                            recommendation="Set android:usesCleartextTraffic='false' and use HTTPS",
                            cwe_id="CWE-319",
                            owasp_category="M5: Insecure Communication",
                        )
                    )

            # Check exported components
            for component_type in ["activity", "service", "receiver", "provider"]:
                for component in root.findall(f".//{component_type}"):
                    exported = component.get("{http://schemas.android.com/apk/res/android}exported")
                    name = component.get("{http://schemas.android.com/apk/res/android}name", "unknown")

                    # Check intent filters (implicit export)
                    has_intent_filter = component.find("intent-filter") is not None

                    if component_type == "activity" and _is_entry_point(component):
                        continue  # the launcher / a deep-link target is exported by design
                    if exported == "true" or (has_intent_filter and exported != "false"):
                        # Check for permission protection
                        permission = component.get("{http://schemas.android.com/apk/res/android}permission")

                        if not permission:
                            findings.append(
                                SASTFinding(
                                    vulnerability_type=VulnerabilityType.INSECURE_DEEP_LINK,
                                    severity=Severity.MEDIUM,
                                    title=f"Exported {component_type} without permission",
                                    description=f"{name} is exported but not protected by permission",
                                    file_path=str(manifest_path),
                                    line_number=lines.get(component, 1),
                                    recommendation=f"Add android:permission to protect the {component_type}",
                                    cwe_id="CWE-926",
                                    owasp_category="M1: Improper Platform Usage",
                                )
                            )

            # Check dangerous permissions
            dangerous_permissions = [
                "android.permission.READ_SMS",
                "android.permission.RECEIVE_SMS",
                "android.permission.READ_CONTACTS",
                "android.permission.READ_CALL_LOG",
                "android.permission.ACCESS_FINE_LOCATION",
                "android.permission.RECORD_AUDIO",
                "android.permission.CAMERA",
            ]

            for perm in root.findall(".//uses-permission"):
                perm_name = perm.get("{http://schemas.android.com/apk/res/android}name")
                if perm_name in dangerous_permissions:
                    findings.append(
                        SASTFinding(
                            vulnerability_type=VulnerabilityType.DANGEROUS_PERMISSION,
                            severity=Severity.INFO,
                            title=f"Dangerous permission: {perm_name}",
                            description=f"Application requests sensitive permission: {perm_name}",
                            file_path=str(manifest_path),
                            line_number=lines.get(perm, 1),
                            recommendation="Ensure this permission is necessary and handle data securely",
                            cwe_id="CWE-250",
                        )
                    )

        except (expat.ExpatError, OSError) as e:
            # A manifest we can't parse/read means its permissions go unaudited.
            logger.debug("SAST android-manifest: skipped %s: %s", manifest_path, e)

        return findings
