"""Analyzer extracted from decompiler (mechanical split; see decompile/base.py)."""

import json
import re
import zipfile
from pathlib import Path
from typing import List, Optional

from framework.security import patterns
from framework.security.decompile.base import (
    NOT_ANALYSED_SUFFIX,
    ProtectionType,
    StringFinding,
    SecurityFinding,
    NativeLibInfo,
    DecompileResult,
)

from framework.security.decompile.apk import APKDecompiler
from framework.security.decompile.ipa import IPAAnalyzer
from framework.security.decompile.native import NativeLibAnalyzer


class Decompiler:
    """
    Comprehensive Decompiler

    Combines all decompilation and analysis capabilities.
    """

    # ABI directory names an APK keys its lib/ entries by.
    ABI_DIRS = ("arm64-v8a", "armeabi-v7a", "x86", "x86_64", "armeabi")

    def __init__(self) -> None:
        self.apk_decompiler = APKDecompiler()
        self.ipa_analyzer = IPAAnalyzer()
        self.native_analyzer = NativeLibAnalyzer()

    def analyze(self, binary_path: Path, output_dir: Optional[Path] = None) -> DecompileResult:
        """Analyze any supported binary"""
        suffix = binary_path.suffix.lower()

        if suffix == ".apk":
            return self.apk_decompiler.decompile(binary_path, output_dir)
        elif suffix == ".ipa":
            return self.ipa_analyzer.analyze(binary_path, output_dir)
        else:
            raise ValueError(f"Unsupported binary type: {suffix}")

    def decompile(
        self,
        binary_path: Path,
        output_dir: Optional[Path] = None,
        extract_strings: bool = True,
        analyze_native: bool = True,
    ) -> DecompileResult:
        """
        Decompile binary with options.

        CLI-compatible entry point.
        """
        result = self.analyze(binary_path, output_dir)

        # Both options were accepted and ignored, while the CLI announced them as
        # "Enabled"/"Disabled".
        if not extract_strings:
            result.strings = []

        if analyze_native:
            result._native_lib_infos = self._analyze_native_libs(result)

        # Add security findings based on analysis
        result.security_findings = self._generate_security_findings(result)

        return result

    def _analyze_native_libs(self, result: DecompileResult) -> List[NativeLibInfo]:
        """Inspect each extracted native library with the ELF analyzer.

        Without this the reported libraries came from ``DecompileResult`` guessing
        at the entry path, which reports size 0 and cannot see any protection.
        Non-ELF entries (an IPA's frameworks) yield nothing, leaving that
        path-derived fallback in place.
        """
        extract_dir = Path(result.output_dir) / "extracted"
        infos = []

        for lib_path in result.native_libs:
            so_file = extract_dir / lib_path
            if not so_file.is_file():
                continue

            details = self.native_analyzer.analyze_so(so_file)
            architectures = [part for part in Path(lib_path).parts if part in self.ABI_DIRS]
            infos.append(
                NativeLibInfo(
                    name=Path(lib_path).name,
                    path=lib_path,
                    architectures=architectures or [details.get("arch", "unknown")],
                    size=so_file.stat().st_size,
                    protections=details.get("protections", []),
                )
            )

        return infos

    def _generate_security_findings(self, result: DecompileResult) -> List[SecurityFinding]:
        """Generate security findings from decompile result"""
        findings = []

        # A manifest that could not be read yields the same empty permission and
        # component lists as a manifest that declares nothing; report the gap so
        # the checks below are not read as "nothing dangerous declared".
        if result.metadata.get("manifest_parsed") is False:
            findings.append(
                SecurityFinding(
                    title="Manifest Not Analysed",
                    description=(
                        result.metadata.get("manifest_error")
                        or "AndroidManifest.xml could not be parsed; permission and component checks did not run"
                    ),
                    severity="medium",
                    location="AndroidManifest.xml",
                )
            )

        # The same for an IPA's Info.plist and for app code (DEX / Mach-O) that was not read.
        meta = result.metadata
        if meta.get("info_plist_parsed") is False:
            findings.append(
                SecurityFinding(
                    title=f"Info.plist {NOT_ANALYSED_SUFFIX}",
                    description=meta.get("info_plist_error") or "Info.plist could not be read",
                    severity="medium",
                    location="Info.plist",
                )
            )
        code_read = meta.get("binary_read") is not False
        if not code_read:
            findings.append(
                SecurityFinding(
                    title=f"App Code {NOT_ANALYSED_SUFFIX}",
                    description=(meta.get("binary_error") or "the app code could not be read")
                    + "; string and protection checks did not run",
                    severity="medium",
                    location="Binary analysis",
                )
            )

        # Check for dangerous permissions
        dangerous_permissions = {
            "android.permission.READ_SMS": ("SMS Access", "high"),
            "android.permission.SEND_SMS": ("SMS Send", "high"),
            "android.permission.READ_CONTACTS": ("Contacts Access", "medium"),
            "android.permission.READ_CALL_LOG": ("Call Log Access", "high"),
            "android.permission.CAMERA": ("Camera Access", "medium"),
            "android.permission.RECORD_AUDIO": ("Audio Recording", "high"),
            "android.permission.ACCESS_FINE_LOCATION": ("Precise Location", "medium"),
            "android.permission.READ_EXTERNAL_STORAGE": ("Storage Read", "low"),
            "android.permission.WRITE_EXTERNAL_STORAGE": ("Storage Write", "medium"),
        }

        for perm in result.permissions:
            if perm in dangerous_permissions:
                name, severity = dangerous_permissions[perm]
                findings.append(
                    SecurityFinding(
                        title=f"Dangerous Permission: {name}",
                        description=f"App requests {perm}",
                        severity=severity,
                        location="AndroidManifest.xml",
                    )
                )

        # Check for exported components without permissions
        for activity in result.activities:
            if ".MainActivity" not in activity:
                findings.append(
                    SecurityFinding(
                        title=f"Exported Activity: {activity.split('.')[-1]}",
                        description="Activity may be exported and accessible by other apps",
                        severity="low",
                        location="AndroidManifest.xml",
                    )
                )

        # Check for sensitive strings
        sensitive_categories = ["api_key", "password", "private_key", "aws_key"]
        for string in result.strings:
            if string.category in sensitive_categories:
                findings.append(
                    SecurityFinding(
                        title=f"Sensitive String: {string.category}",
                        description=f"Found {string.category} in binary",
                        severity="high",
                        location=string.location,
                    )
                )

        # Check for missing protections
        expected_protections = [
            ProtectionType.ROOT_DETECTION,
            ProtectionType.CERTIFICATE_PINNING,
            ProtectionType.OBFUSCATION,
        ]

        # Only from code that was read: "not detected in binary" about unread code is no finding.
        for prot in expected_protections if code_read else []:
            if prot not in result.protections:
                findings.append(
                    SecurityFinding(
                        title=f"Missing Protection: {prot.value.replace('_', ' ').title()}",
                        description=f"{prot.value.replace('_', ' ').title()} not detected in binary",
                        severity="medium",
                        location="Binary analysis",
                    )
                )

        return findings

    def extract_strings(self, binary_path: Path, min_length: int = 8) -> List[StringFinding]:
        """
        Extract strings from binary.

        CLI-compatible method.
        """
        strings = []

        try:
            if binary_path.suffix.lower() == ".apk":
                with zipfile.ZipFile(binary_path, "r") as zf:
                    # Extract strings from DEX files
                    for name in zf.namelist():
                        if name.endswith(".dex"):
                            content = zf.read(name)
                            strings.extend(self._extract_strings_from_bytes(content, name, min_length))
            elif binary_path.suffix.lower() == ".ipa":
                with zipfile.ZipFile(binary_path, "r") as zf:
                    for name in zf.namelist():
                        if "/Payload/" in name and not name.endswith("/"):
                            try:
                                content = zf.read(name)
                                strings.extend(self._extract_strings_from_bytes(content, name, min_length))
                            except Exception:
                                pass
            else:
                content = binary_path.read_bytes()
                strings.extend(self._extract_strings_from_bytes(content, str(binary_path), min_length))

        except (zipfile.BadZipFile, OSError):
            pass

        return strings

    def _extract_strings_from_bytes(self, content: bytes, location: str, min_length: int) -> List[StringFinding]:
        """Extract strings from bytes"""
        strings = []

        # Patterns for categorization (canonical set; the historical local copy
        # carried the buggy ``[A-Z|a-z]`` email class, now fixed in patterns.py).
        categorizers = patterns.EXTRACT_STRING_PATTERNS

        # Extract ASCII strings
        ascii_pattern = rb"[\x20-\x7e]{" + str(min_length).encode() + rb",}"
        raw_strings = re.findall(ascii_pattern, content)

        # Every string is categorized: capping the input at the first 1000 left a
        # real DEX (tens of thousands of strings) all but unscanned, while the CLI
        # still printed "No strings found matching criteria".
        for raw in raw_strings:
            try:
                decoded = raw.decode("utf-8")

                # Categorize string
                category = "other"
                for cat, pattern in categorizers.items():
                    if re.search(pattern, decoded, re.IGNORECASE):
                        category = cat
                        break

                if category != "other":  # Only include categorized strings
                    strings.append(
                        StringFinding(
                            value=decoded,
                            location=location,
                            category=category,
                            confidence=0.7,
                        )
                    )

            except UnicodeDecodeError:
                pass

        return strings

    def export_report(self, result: DecompileResult, output_path: Path) -> None:
        """Export analysis report"""
        output_path.parent.mkdir(parents=True, exist_ok=True)

        with open(output_path, "w", encoding="utf-8") as f:
            json.dump(result.to_dict(), f, indent=2)
