"""Analyzer extracted from advanced_security (mechanical split; see advanced/base.py)."""

import hashlib
import logging
import re
from pathlib import Path
from typing import List

from framework.security.advanced.base import (
    OWASPMobileTop10,
    RiskLevel,
    SecurityVulnerability,
)

logger = logging.getLogger(__name__)

# ``android:networkSecurityConfig="@xml/<name>"`` on a manifest's <application>.
_NSC_REF = re.compile(r'networkSecurityConfig\s*=\s*["\']@xml/([\w.]+)["\']')


def _network_security_configs(source_dir: Path) -> List[Path]:
    """The network-security-config files of the Android project under ``source_dir``.

    ``source_dir`` may be the project root, a Gradle module or a ``src/main`` dir, so the
    conventional ``res/xml/network_security_config.xml`` is searched at any depth (a module keeps
    it at ``src/main/res/xml``), plus whatever file each manifest names in
    ``android:networkSecurityConfig`` (``res/xml`` next to that manifest).
    """
    found = {source_dir / "res" / "xml" / "network_security_config.xml"}
    found.update(source_dir.rglob("res/xml/network_security_config.xml"))
    for manifest in source_dir.rglob("AndroidManifest.xml"):
        try:
            text = manifest.read_text(encoding="utf-8", errors="ignore")
        except OSError as e:
            logger.warning(f"Could not read {manifest}: {e}")
            continue
        found.update(manifest.parent / "res" / "xml" / f"{name}.xml" for name in _NSC_REF.findall(text))
    return sorted(p for p in found if p.exists())


class CertificatePinningAnalyzer:
    """
    Analyzes certificate pinning implementation

    Checks for proper SSL/TLS certificate pinning in mobile apps
    """

    def __init__(self) -> None:
        self.android_pinning_patterns = [
            # OkHttp CertificatePinner
            re.compile(r"CertificatePinner\.Builder\(\)", re.MULTILINE),
            re.compile(r'\.add\s*\(\s*["\'][^"\']+["\']\s*,\s*["\']sha256/', re.MULTILINE),
            # Network Security Config
            re.compile(r"<pin-set[^>]*>", re.MULTILINE),
            re.compile(r'<pin\s+digest=["\']SHA-256["\']>', re.MULTILINE),
            # TrustKit
            re.compile(r"TrustKit\.initWithConfiguration", re.MULTILINE),
        ]

        self.ios_pinning_patterns = [
            # TrustKit
            re.compile(r"TrustKit\.initSharedInstance", re.MULTILINE),
            # Alamofire
            re.compile(r"ServerTrustPolicy\.pinCertificates", re.MULTILINE),
            re.compile(r"ServerTrustPolicy\.pinPublicKeys", re.MULTILINE),
            # URLSession
            re.compile(r"URLAuthenticationChallenge", re.MULTILINE),
            re.compile(r"SecTrustEvaluate", re.MULTILINE),
        ]

        self.bypass_patterns = [
            # Common bypass indicators
            re.compile(r"trustAllCerts|trustAll|disableCertificateValidation", re.I),
            re.compile(r"ALLOW_ALL_HOSTNAME_VERIFIER", re.I),
            re.compile(r"setHostnameVerifier\s*\(\s*null", re.I),
            re.compile(r"X509TrustManager.*checkServerTrusted.*\{\s*\}", re.DOTALL),
            re.compile(r"NSAllowsArbitraryLoads.*true", re.I),
        ]

    @staticmethod
    def reads(path: Path, platform: str) -> bool:
        """Whether ``analyze_<platform>`` reads ``path`` as source (Java/Kotlin, or Swift/ObjC)."""
        return path.suffix in ((".java", ".kt") if platform == "android" else (".swift", ".m", ".mm"))

    def analyze_android(self, source_dir: Path) -> List[SecurityVulnerability]:
        """Analyze Android app for certificate pinning"""
        vulnerabilities = []
        has_pinning = False
        has_bypass = False

        # Check for network security config
        for network_config in _network_security_configs(source_dir):
            try:
                content = network_config.read_text(encoding="utf-8", errors="ignore")
                if any(p.search(content) for p in self.android_pinning_patterns[2:4]):
                    has_pinning = True
            except OSError as e:
                logger.warning(f"Could not read {network_config}: {e}")

        # Scan Java/Kotlin files
        for ext in ["*.java", "*.kt"]:
            for file_path in source_dir.rglob(ext):
                try:
                    content = file_path.read_text(encoding="utf-8", errors="ignore")
                except OSError as e:
                    logger.warning(f"Could not read {file_path}: {e}")
                    continue

                # Check for pinning implementation
                if any(p.search(content) for p in self.android_pinning_patterns):
                    has_pinning = True

                # Check for bypass patterns
                for pattern in self.bypass_patterns:
                    match = pattern.search(content)
                    if match:
                        has_bypass = True
                        line_num = content[: match.start()].count("\n") + 1
                        vulnerabilities.append(
                            SecurityVulnerability(
                                id=f"CERT-BYPASS-{hashlib.md5(str(file_path).encode()).hexdigest()[:8]}",
                                title="Certificate Validation Bypass Detected",
                                description="Code that bypasses SSL/TLS certificate validation was found. "
                                "This makes the app vulnerable to man-in-the-middle attacks.",
                                owasp_category=OWASPMobileTop10.M5_INSECURE_COMMUNICATION,
                                risk_level=RiskLevel.CRITICAL,
                                cvss_score=9.0,
                                cwe_ids=[295],  # CWE-295: Improper Certificate Validation
                                location=f"{file_path}:{line_num}",
                                evidence=f"Pattern: {pattern.pattern}",
                                remediation="Remove certificate validation bypass code. Implement proper "
                                "certificate pinning using OkHttp CertificatePinner or "
                                "Network Security Config.",
                                references=[
                                    "https://developer.android.com/training/articles/security-ssl",
                                    "https://owasp.org/www-community/controls/Certificate_and_Public_Key_Pinning",
                                ],
                            )
                        )

        # Pinning is extra hardening, not a baseline requirement: none found is a note, not a risk.
        if not has_pinning and not has_bypass:
            vulnerabilities.append(
                SecurityVulnerability(
                    id="CERT-NO-PINNING",
                    title="No certificate pinning found",
                    description="No certificate pinning was found in the source or network security config. "
                    "Pinning is extra hardening against rogue certificates, not a baseline requirement.",
                    owasp_category=OWASPMobileTop10.M5_INSECURE_COMMUNICATION,
                    risk_level=RiskLevel.INFO,
                    cvss_score=0.0,
                    cwe_ids=[295],
                    location="Application-wide",
                    evidence="No certificate pinning patterns found in source code",
                    remediation="Implement certificate pinning:\n"
                    "1. Use Network Security Config (Android 7+)\n"
                    "2. Use OkHttp CertificatePinner\n"
                    "3. Use TrustKit library",
                    references=["https://developer.android.com/training/articles/security-config"],
                )
            )

        return vulnerabilities

    def analyze_ios(self, source_dir: Path) -> List[SecurityVulnerability]:
        """Analyze iOS app for certificate pinning"""
        vulnerabilities = []
        has_pinning = False

        # Check Info.plist for ATS settings
        info_plist = source_dir / "Info.plist"
        if info_plist.exists():
            try:
                content = info_plist.read_text(encoding="utf-8", errors="ignore")
            except OSError as e:
                logger.warning(f"Could not read {info_plist}: {e}")
                content = ""
            if "NSAllowsArbitraryLoads" in content and "true" in content.lower():
                vulnerabilities.append(
                    SecurityVulnerability(
                        id="CERT-ATS-DISABLED",
                        title="App Transport Security Disabled",
                        description="NSAllowsArbitraryLoads is set to true, disabling App Transport Security. "
                        "This allows insecure HTTP connections.",
                        owasp_category=OWASPMobileTop10.M5_INSECURE_COMMUNICATION,
                        risk_level=RiskLevel.HIGH,
                        cvss_score=7.5,
                        cwe_ids=[319],  # CWE-319: Cleartext Transmission
                        location="Info.plist",
                        evidence="NSAllowsArbitraryLoads = true",
                        remediation="Remove NSAllowsArbitraryLoads or set it to false. "
                        "Configure specific exceptions if needed.",
                        references=[
                            "https://developer.apple.com/documentation/security/preventing_insecure_network_connections"
                        ],
                    )
                )

        # Scan Swift/Objective-C files
        for ext in ["*.swift", "*.m", "*.mm"]:
            for file_path in source_dir.rglob(ext):
                try:
                    content = file_path.read_text(encoding="utf-8", errors="ignore")
                except OSError as e:
                    logger.warning(f"Could not read {file_path}: {e}")
                    continue

                if any(p.search(content) for p in self.ios_pinning_patterns):
                    has_pinning = True

        if not has_pinning:
            vulnerabilities.append(
                SecurityVulnerability(
                    id="CERT-NO-PINNING-IOS",
                    title="No certificate pinning found",
                    description="No certificate pinning was found in the iOS source. "
                    "Pinning is extra hardening against rogue certificates, not a baseline requirement.",
                    owasp_category=OWASPMobileTop10.M5_INSECURE_COMMUNICATION,
                    risk_level=RiskLevel.INFO,
                    cvss_score=0.0,
                    cwe_ids=[295],
                    location="Application-wide",
                    evidence="No certificate pinning patterns found",
                    remediation="Implement certificate pinning using TrustKit or URLSession delegate.",
                    references=[
                        "https://developer.apple.com/documentation/foundation/url_loading_system/handling_an_authentication_challenge"
                    ],
                )
            )

        return vulnerabilities


# ============================================================================
# Binary Security Analyzer
# ============================================================================
