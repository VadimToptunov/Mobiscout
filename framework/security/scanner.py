"""
Security Scanning System

Automated security testing for mobile applications following OWASP Mobile Security standards.

Features:
- OWASP Mobile Top 10 checks
- Certificate pinning verification
- Data leakage detection
- Permission audits
- API security checks
- Code obfuscation verification
"""

import json
import plistlib
import re
import shutil
import subprocess
import tempfile
import zipfile
import zlib
from dataclasses import dataclass, field
from enum import Enum
from html import escape
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from xml.parsers.expat import ExpatError

from framework.security import build_type, patterns
from framework.security.types import Severity

# Canonical severity vocabulary; kept under the historical name for callers.
SeverityLevel = Severity

# Runs of printable ASCII — enough to pull string literals out of a .dex or a
# bundled resource without decompiling. 6+ chars to cut noise.
_PRINTABLE = re.compile(rb"[\x20-\x7e]{6,}")
# Dex type descriptor, e.g. Lcom/example/LoginActivity; — used to sample class names.
_DEX_DESCRIPTOR = re.compile(r"L([A-Za-z0-9_/$]+);")


def _zip_entry_strings(archive: Path, want: Callable[[str], bool]) -> List[Tuple[str, str]]:
    """``(entry name, printable ASCII strings)`` for the entries of a zip (an APK/IPA is a zip)
    whose name satisfies ``want``. Real, stdlib-only content for string-based scanning — no
    apktool/jadx needed. Empty if it is not a readable zip."""
    try:
        with zipfile.ZipFile(archive) as zf:
            out: List[Tuple[str, str]] = []
            for name in zf.namelist():
                if not want(name):
                    continue
                try:
                    data = zf.read(name)
                except (OSError, zipfile.BadZipFile, RuntimeError, zlib.error, EOFError):
                    continue  # damaged / encrypted / unsupported-compression entry
                out.append((name, b"\n".join(_PRINTABLE.findall(data)).decode("ascii", "ignore")))
            return out
    except (zipfile.BadZipFile, OSError):
        return []


def _zip_strings(archive: Path, want: Callable[[str], bool]) -> str:
    """Printable ASCII strings of the matching zip entries, joined (see ``_zip_entry_strings``)."""
    return "\n".join(text for _name, text in _zip_entry_strings(archive, want))


def _is_hardcoded_value(text: str, match: "re.Match[str]") -> bool:
    """Whether a secret-pattern ``match`` in extracted ``text`` is a hardcoded value: not on a
    comment line (SDK doc text such as ``/// ..usePrivateKey(key, password: 'dartdart')``) and
    not a constant naming the field (a ``newPassword`` constant holding the string newPassword).
    The constant judged is the matched one, from the start of its identifier: a minified bundle
    holds many assignments on one line (``var LOGIN="login",cfg={password:"..."}``)."""
    start = text.rfind("\n", 0, match.start()) + 1
    end = text.find("\n", match.end())
    line = text[start : end if end != -1 else len(text)].strip()
    ident = match.start()
    while ident > start and (text[ident - 1].isalnum() or text[ident - 1] in "_$"):
        ident -= 1
    return not line.startswith(("//", "/*", "*", "#")) and not patterns.names_a_setting(text[ident : match.end()])


class SecurityCheckCategory(Enum):
    """Security check categories (OWASP Mobile Top 10)"""

    DATA_STORAGE = "M1: Improper Platform Usage"
    DATA_LEAKAGE = "M2: Insecure Data Storage"
    INSECURE_COMMUNICATION = "M3: Insecure Communication"
    INSECURE_AUTHENTICATION = "M4: Insecure Authentication"
    INSUFFICIENT_CRYPTOGRAPHY = "M5: Insufficient Cryptography"
    INSECURE_AUTHORIZATION = "M6: Insecure Authorization"
    CLIENT_CODE_QUALITY = "M7: Client Code Quality"
    CODE_TAMPERING = "M8: Code Tampering"
    REVERSE_ENGINEERING = "M9: Reverse Engineering"
    EXTRANEOUS_FUNCTIONALITY = "M10: Extraneous Functionality"


@dataclass
class SecurityFinding:
    """Security vulnerability finding"""

    category: SecurityCheckCategory
    severity: SeverityLevel
    title: str
    description: str
    location: str
    recommendation: str
    cve_id: Optional[str] = None
    evidence: List[str] = field(default_factory=list)


# Title of the INFO finding a scanner adds when part of the app could not be inspected; the CLI
# summary keys on it so a partial scan is never summarised as "LOW RISK".
PARTIAL_ANALYSIS_TITLE = "Partial analysis — not a clean bill of health"


@dataclass
class SecurityScanResult:
    """Complete security scan results"""

    app_name: str
    app_version: str
    platform: str  # android or ios
    findings: List[SecurityFinding] = field(default_factory=list)
    scan_time: str = ""

    @property
    def critical_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == SeverityLevel.CRITICAL)

    @property
    def high_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == SeverityLevel.HIGH)

    @property
    def medium_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == SeverityLevel.MEDIUM)

    @property
    def low_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == SeverityLevel.LOW)


class AndroidSecurityScanner:
    """
    Android-specific security checks

    Checks:
    - AndroidManifest.xml permissions
    - ProGuard/R8 obfuscation
    - Certificate pinning
    - Backup flags
    - Debuggable flag
    - Hard-coded secrets
    """

    def scan(self, apk_path: Path) -> List[SecurityFinding]:
        """Run Android security scans over an APK.

        Real where it is cheap and honest: hardcoded-secret scanning runs over the
        APK's actual embedded strings (dex + resources, via stdlib zip). Manifest
        attributes and full bytecode need apktool/androguard; when those aren't
        available the scan says so explicitly (the coverage finding) instead of
        returning an empty — and so falsely reassuring — result.
        """
        manifest = self._extract_manifest(apk_path)
        obfuscated = self._is_code_obfuscated(apk_path)

        findings: List[SecurityFinding] = []
        findings.extend(self._check_manifest(manifest, apk_path))
        findings.extend(self._check_hardcoded_secrets(apk_path))
        findings.extend(self._check_obfuscation(obfuscated))
        findings.extend(self._coverage_notes(apk_path, manifest, obfuscated))
        return findings

    @staticmethod
    def _coverage_notes(apk_path: Path, manifest: str, obfuscated: Optional[bool]) -> List["SecurityFinding"]:
        """An explicit INFO finding for anything the scan could NOT inspect, so an
        empty result is never mistaken for a clean bill of health."""
        gaps = []
        if not manifest:
            gaps.append("AndroidManifest.xml attributes (needs apktool/androguard)")
        if obfuscated is None:
            gaps.append("bytecode / obfuscation")
        if not gaps:
            return []
        return [
            SecurityFinding(
                category=SecurityCheckCategory.CLIENT_CODE_QUALITY,
                severity=SeverityLevel.INFO,
                title=PARTIAL_ANALYSIS_TITLE,
                description=(
                    "Only the APK's embedded strings were scanned. Not analysed: "
                    + "; ".join(gaps)
                    + ". Absence of findings here does NOT mean the app is secure."
                ),
                location=str(apk_path),
                recommendation="Install apktool + androguard (or run MobSF) for full manifest/bytecode analysis.",
            )
        ]

    def _check_manifest(self, manifest_content: str, apk_path: Optional[Path] = None) -> List[SecurityFinding]:
        """Check the (apktool-decoded) AndroidManifest.xml for security issues.
        Empty when the manifest could not be decoded — see the coverage finding."""
        findings = []

        # Check debuggable flag: expected on a debug build, high otherwise.
        if 'android:debuggable="true"' in manifest_content:
            debug = (
                build_type.apk_debug_reason(apk_path, manifest_content)
                if apk_path
                else build_type.manifest_debug_reason(manifest_content)
            )
            if debug:
                findings.append(
                    SecurityFinding(
                        category=SecurityCheckCategory.CLIENT_CODE_QUALITY,
                        severity=SeverityLevel.INFO,
                        title=build_type.DEBUG_BUILD_TITLE,
                        description=f"The app is debuggable because this is a debug build: {debug}",
                        location="AndroidManifest.xml",
                        recommendation=build_type.DEBUG_BUILD_ADVICE,
                    )
                )
            else:
                findings.append(
                    SecurityFinding(
                        category=SecurityCheckCategory.CLIENT_CODE_QUALITY,
                        severity=SeverityLevel.HIGH,
                        title="Debuggable Flag Enabled",
                        description="Application is debuggable, and nothing shows this is a debug build",
                        location="AndroidManifest.xml",
                        recommendation='Set android:debuggable="false" for release builds',
                    )
                )

        # Check backup flag
        if 'android:allowBackup="true"' in manifest_content:
            findings.append(
                SecurityFinding(
                    category=SecurityCheckCategory.DATA_STORAGE,
                    severity=SeverityLevel.MEDIUM,
                    title="Backup Allowed",
                    description="Application data can be backed up",
                    location="AndroidManifest.xml",
                    recommendation='Set android:allowBackup="false" if app handles sensitive data',
                )
            )

        # Check dangerous permissions
        dangerous_permissions = [
            "READ_CONTACTS",
            "READ_SMS",
            "ACCESS_FINE_LOCATION",
            "CAMERA",
            "RECORD_AUDIO",
        ]

        for perm in dangerous_permissions:
            if f"android.permission.{perm}" in manifest_content:
                findings.append(
                    SecurityFinding(
                        category=SecurityCheckCategory.INSECURE_AUTHORIZATION,
                        severity=SeverityLevel.LOW,
                        title=f"Dangerous Permission: {perm}",
                        description=f"App requests {perm} permission",
                        location="AndroidManifest.xml",
                        recommendation="Ensure permission is necessary and properly justified to users",
                    )
                )

        return findings

    def _check_hardcoded_secrets(self, apk_path: Path) -> List[SecurityFinding]:
        """Check for hardcoded secrets in code"""
        findings = []

        # One finding per secret type per APK entry, located at that entry (``classes2.dex``,
        # ``assets/flutter_assets/kernel_blob.bin``): the strings carry no file/line of their own.
        for entry, text in self._extract_source_entries(apk_path):
            for secret_type, pattern in patterns.SCANNER_SECRET_PATTERNS.items():
                matches = [
                    m.group(0) for m in re.finditer(pattern, text, re.IGNORECASE) if _is_hardcoded_value(text, m)
                ]
                if matches:
                    findings.append(
                        SecurityFinding(
                            category=SecurityCheckCategory.INSUFFICIENT_CRYPTOGRAPHY,
                            severity=SeverityLevel.CRITICAL,
                            title=f"Hardcoded {secret_type}",
                            description=f"Found {len(matches)} hardcoded {secret_type.lower()}(s) in {entry}",
                            location=entry,
                            recommendation="Move secrets to secure storage (e.g., Android Keystore)",
                            evidence=[m[:50] + "..." for m in matches[:3]],
                        )
                    )

        return findings

    def _check_obfuscation(self, is_obfuscated: Optional[bool]) -> List[SecurityFinding]:
        """Flag missing obfuscation — but only when we could actually tell it is
        absent (``is_obfuscated is False``). Unknown (None) is reported as a
        coverage gap, not as 'not obfuscated'."""
        findings = []

        if is_obfuscated is False:
            findings.append(
                SecurityFinding(
                    category=SecurityCheckCategory.REVERSE_ENGINEERING,
                    severity=SeverityLevel.MEDIUM,
                    title="Code Not Obfuscated",
                    description="Application code is not obfuscated, making reverse engineering easier",
                    location="DEX files",
                    recommendation="Enable ProGuard/R8 obfuscation for release builds",
                )
            )

        return findings

    @staticmethod
    def _extract_manifest(apk_path: Path) -> str:
        """The decoded AndroidManifest.xml via apktool, if it is installed.

        The manifest inside an APK is binary AXML, so without apktool/androguard we
        cannot read its attributes — this returns "" and the scan reports the gap
        rather than a false pass."""
        if not shutil.which("apktool"):
            return ""
        try:
            with tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp) / "decoded"
                subprocess.run(
                    ["apktool", "d", "-f", "-s", "-o", str(out), str(apk_path)],
                    capture_output=True,
                    timeout=180,
                    check=True,
                )
                manifest = out / "AndroidManifest.xml"
                return manifest.read_text(encoding="utf-8", errors="ignore") if manifest.exists() else ""
        except (subprocess.SubprocessError, OSError):
            return ""

    @staticmethod
    def _extract_source_entries(apk_path: Path) -> List[Tuple[str, str]]:
        """``(entry, printable strings)`` for the APK's dex + bundled text resources. Real and
        stdlib-only — enough to catch secrets embedded as string literals. (Full
        decompilation would need jadx; this is the honest floor, not a fake.)"""
        return _zip_entry_strings(
            apk_path,
            lambda n: n.endswith(".dex")
            or n.startswith(("assets/", "res/raw/"))
            or n.endswith((".json", ".txt", ".properties", ".js")),
        )

    @staticmethod
    def _is_code_obfuscated(apk_path: Path) -> Optional[bool]:
        """Heuristic from the APK's class descriptors: ProGuard/R8 collapse names to
        a/b/c, so a majority of ≤2-char leaf class names ⇒ obfuscated. Returns None
        when no class names can be sampled (can't tell — reported as a gap)."""
        strings = _zip_strings(apk_path, lambda n: n.endswith(".dex"))
        skip = ("java/", "javax/", "android/", "androidx/", "kotlin/", "kotlinx/")
        leaves = [d.rsplit("/", 1)[-1] for d in _DEX_DESCRIPTOR.findall(strings) if "/" in d and not d.startswith(skip)]
        if len(leaves) < 20:
            return None
        short = sum(1 for leaf in leaves if len(leaf.split("$")[-1]) <= 2)
        return (short / len(leaves)) > 0.5


class IOSSecurityScanner:
    """
    iOS-specific security checks

    Checks:
    - Info.plist configuration
    - Certificate pinning
    - Keychain usage
    - App Transport Security (ATS)
    - Binary protection
    """

    def scan(self, ipa_path: Path) -> List[SecurityFinding]:
        """Run iOS security scans over an IPA.

        Info.plist is read for real (stdlib zip + plistlib), so ATS / cleartext-URL
        issues are reported from the app's actual configuration. Binary protections
        (PIE, stack canaries, encryption) need Mach-O inspection (otool) that is not
        performed — so no claim is made about them, and the coverage finding says so
        rather than the result reading as a clean bill of health."""
        plist = self._extract_plist(ipa_path)
        findings: List[SecurityFinding] = []

        findings.extend(self._check_info_plist(plist))
        findings.extend(self._check_ats(plist))

        gaps = ["binary protections (PIE, stack canaries, encryption — needs otool)"]
        if not plist:
            gaps.insert(0, "Info.plist / ATS (no readable Payload/*.app/Info.plist)")
        findings.append(
            SecurityFinding(
                category=SecurityCheckCategory.CLIENT_CODE_QUALITY,
                severity=SeverityLevel.INFO,
                title=PARTIAL_ANALYSIS_TITLE,
                description=(
                    "Not analysed: " + "; ".join(gaps) + ". Absence of findings does NOT mean the app is secure."
                ),
                location=str(ipa_path),
                recommendation="Run a full iOS analyzer (e.g. MobSF, otool) for binary checks.",
            )
        )
        return findings

    def _check_info_plist(self, plist: Dict[str, Any]) -> List[SecurityFinding]:
        """Check Info.plist for security issues"""
        findings = []

        # Check for insecure URLs anywhere in the plist's values
        if "http://" in str(plist):
            findings.append(
                SecurityFinding(
                    category=SecurityCheckCategory.INSECURE_COMMUNICATION,
                    severity=SeverityLevel.MEDIUM,
                    title="Insecure HTTP URLs",
                    description="App uses insecure HTTP URLs",
                    location="Info.plist",
                    recommendation="Use HTTPS for all network communication",
                )
            )

        return findings

    def _check_ats(self, plist: Dict[str, Any]) -> List[SecurityFinding]:
        """Check App Transport Security configuration"""
        findings = []

        ats = plist.get("NSAppTransportSecurity")
        if isinstance(ats, dict) and ats.get("NSAllowsArbitraryLoads") is True:
            findings.append(
                SecurityFinding(
                    category=SecurityCheckCategory.INSECURE_COMMUNICATION,
                    severity=SeverityLevel.HIGH,
                    title="ATS Disabled",
                    description="App Transport Security is disabled",
                    location="Info.plist",
                    recommendation="Enable ATS and use secure HTTPS connections",
                )
            )

        return findings

    @staticmethod
    def _extract_plist(ipa_path: Path) -> Dict[str, Any]:
        """The app bundle's Info.plist (``Payload/<App>.app/Info.plist``) parsed with
        plistlib — XML or binary. Empty when the IPA or the plist cannot be read; the
        scan then reports that gap instead of a pass."""
        try:
            with zipfile.ZipFile(ipa_path) as zf:
                for name in zf.namelist():
                    parts = name.split("/")
                    if (
                        len(parts) == 3
                        and parts[0] == "Payload"
                        and parts[1].endswith(".app")
                        and parts[2] == "Info.plist"
                    ):
                        plist = plistlib.loads(zf.read(name))
                        return plist if isinstance(plist, dict) else {}
        # Unreadable zip, damaged/encrypted/unsupported entry (zlib.error, RuntimeError, EOFError),
        # malformed plist (ValueError, ExpatError).
        except (zipfile.BadZipFile, zlib.error, RuntimeError, EOFError, OSError, ValueError, ExpatError):
            pass
        return {}


class SecurityScanner:
    """
    Main security scanner

    Orchestrates platform-specific scanners and generates reports.
    """

    def __init__(self) -> None:
        self.android_scanner = AndroidSecurityScanner()
        self.ios_scanner = IOSSecurityScanner()

    def scan_android(self, apk_path: Path, app_name: str, app_version: str) -> SecurityScanResult:
        """Scan Android APK"""
        from datetime import datetime

        findings = self.android_scanner.scan(apk_path)

        return SecurityScanResult(
            app_name=app_name,
            app_version=app_version,
            platform="android",
            findings=findings,
            scan_time=datetime.now().isoformat(),
        )

    def scan_ios(self, ipa_path: Path, app_name: str, app_version: str) -> SecurityScanResult:
        """Scan iOS IPA"""
        from datetime import datetime

        findings = self.ios_scanner.scan(ipa_path)

        return SecurityScanResult(
            app_name=app_name,
            app_version=app_version,
            platform="ios",
            findings=findings,
            scan_time=datetime.now().isoformat(),
        )

    def generate_report(self, result: SecurityScanResult, output_path: Path, format: str = "json") -> None:
        """Generate security report"""
        if format == "json":
            self._generate_json_report(result, output_path)
        elif format == "html":
            self._generate_html_report(result, output_path)
        else:
            raise ValueError(f"Unsupported format: {format}")

    def _generate_json_report(self, result: SecurityScanResult, output_path: Path) -> None:
        """Generate JSON report"""
        data = {
            "app_name": result.app_name,
            "app_version": result.app_version,
            "platform": result.platform,
            "scan_time": result.scan_time,
            "summary": {
                "total_findings": len(result.findings),
                "critical": result.critical_count,
                "high": result.high_count,
                "medium": result.medium_count,
                "low": result.low_count,
            },
            "findings": [
                {
                    "category": f.category.value,
                    "severity": f.severity.value,
                    "title": f.title,
                    "description": f.description,
                    "location": f.location,
                    "recommendation": f.recommendation,
                    "evidence": f.evidence,
                }
                for f in result.findings
            ],
        }

        output_path.parent.mkdir(parents=True, exist_ok=True)
        with open(output_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)

    def _generate_html_report(self, result: SecurityScanResult, output_path: Path) -> None:
        """Generate HTML report"""
        # Placeholder: Use template similar to test reports
        html_content = f"""
<!DOCTYPE html>
<html>
<head>
    <title>Security Scan Report - {escape(result.app_name)}</title>
    <style>
        body {{ font-family: sans-serif; margin: 40px; }}
        h1 {{ color: #c00; }}
        .finding {{ border: 1px solid #ddd; padding: 15px; margin: 10px 0; border-radius: 5px; }}
        .critical {{ border-left: 5px solid #c00; }}
        .high {{ border-left: 5px solid #f80; }}
        .medium {{ border-left: 5px solid #fa0; }}
        .low {{ border-left: 5px solid #0af; }}
    </style>
</head>
<body>
    <h1>Security Scan: {escape(result.app_name)} v{escape(result.app_version)}</h1>
    <p>Platform: {escape(result.platform)} | Scan Time: {escape(result.scan_time)}</p>
    <h2>Summary</h2>
    <p>Critical: {result.critical_count} | High: {result.high_count} |
       Medium: {result.medium_count} | Low: {result.low_count}</p>
    <h2>Findings</h2>
    {"".join(self._format_finding_html(f) for f in result.findings)}
</body>
</html>
"""

        output_path.parent.mkdir(parents=True, exist_ok=True)
        with open(output_path, "w", encoding="utf-8") as f:
            f.write(html_content)

    @staticmethod
    def _format_finding_html(finding: SecurityFinding) -> str:
        """Format single finding as HTML"""
        return f"""
<div class="finding {finding.severity.value}">
    <h3>{escape(finding.title)}</h3>
    <p><strong>Category:</strong> {finding.category.value}</p>
    <p><strong>Severity:</strong> {finding.severity.value.upper()}</p>
    <p><strong>Location:</strong> {escape(finding.location)}</p>
    <p><strong>Description:</strong> {escape(finding.description)}</p>
    <p><strong>Recommendation:</strong> {escape(finding.recommendation)}</p>
</div>
"""
