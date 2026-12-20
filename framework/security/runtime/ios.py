"""Analyzer extracted from runtime_protection (mechanical split; see runtime/base.py)."""

from pathlib import Path
from typing import ClassVar, List

from framework.security.runtime.base import (
    FRIDA_NAME_MATCH,
    BaseProtectionAnalyzer,
    ProtectionCategory,
    ProtectionAnalysis,
    Signal,
)


class IOSProtectionAnalyzer(BaseProtectionAnalyzer):
    """
    iOS Runtime Protection Analyzer

    Analyzes iOS apps for runtime protection mechanisms.
    """

    EXTENSIONS: ClassVar[List[str]] = [".swift", ".m", ".h", ".plist"]

    # Patterns are case-sensitive and matched in code only (comments removed), except the
    # ``config=True`` ones, which are matched in plists. ``weak=True`` marks a hint that is
    # reported but not scored (see the Android analyzer).

    # Jailbreak detection patterns
    JAILBREAK_DETECTION_PATTERNS = {
        r'"(?:/Applications/(?:Cydia|Sileo|Zebra|blackra1n|FakeCarrier|Icy|IntelliScreen|MxTube|RockApp'
        r"|SBSettings|WinterBoard)\.app|/Library/MobileSubstrate|/bin/bash|/usr/sbin/sshd|/usr/bin/sshd"
        r"|/usr/libexec/sftp-server|/etc/apt|/private/var/lib/apt|/private/var/lib/cydia|/var/lib/cydia"
        r"|/private/var/stash|/private/var/jb|/var/jb)": Signal("Jailbreak file path check", "easy"),
        r'"(?:cydia|sileo|zbra|undecimus|filza)://': Signal("Jailbreak app URL scheme check", "moderate"),
        r'"/private/[^"]*[Jj]ailbreak': Signal("Write outside the sandbox check", "moderate"),
        r"\bIOSSecuritySuite\.amIJailbroken|\bDTTJailbreakDetection\b": Signal("Jailbreak detection library", "hard"),
        r"\bisJail[Bb]roken\b": Signal("Jailbreak-check method name (body unseen)", "moderate", weak=True),
        r"\bfork\s*\(\s*\)": Signal("fork() call", "hard", weak=True),
        r"(?i)\bcydia\b": Signal("Cydia mention", "moderate", weak=True),
    }

    # Debug detection patterns
    IOS_DEBUG_DETECTION_PATTERNS = {
        r"\bP_TRACED\b": Signal("sysctl P_TRACED check", "hard"),
        r"\bPT_DENY_ATTACH\b": Signal("ptrace(PT_DENY_ATTACH)", "hard"),
        r"\bptrace\s*\(": Signal("ptrace call", "hard"),
        r"\bIOSSecuritySuite\.(?:amIDebugged|denyDebugger)": Signal("Debugger detection library", "moderate"),
        r"\bgetppid\s*\(": Signal("Parent PID read", "moderate", weak=True),
        r"\bisBeingDebugged\b": Signal("Debug-check method name (body unseen)", "moderate", weak=True),
        r"\bSIGSTOP\b": Signal("SIGSTOP mention", "hard", weak=True),
    }

    # Frida detection patterns
    IOS_FRIDA_DETECTION_PATTERNS = {
        r'"[^"]*\b(?:frida-server|frida-agent|frida-gadget|FridaGadget|libfrida|gum-js-loop|re\.frida\.server)': (
            Signal("Frida artifact name check", "moderate")
        ),
        r'"/usr/(?:lib|sbin)/frida': Signal("Frida file check", "moderate"),
        FRIDA_NAME_MATCH: Signal("Frida name matched in a string check", "easy"),
        r"\b27042\b": Signal("Frida default port check", "moderate"),
        r"\bIOSSecuritySuite\.(?:amIReverseEngineered|amIRuntimeHooked)": Signal(
            "Instrumentation detection library", "hard"
        ),
        r"(?i)\bfrida\b": Signal("Frida word mention", "easy", weak=True),
        r"\b_dyld_get_image_name\b": Signal("Loaded-image enumeration", "moderate", weak=True),
    }

    # SSL Pinning patterns
    IOS_SSL_PINNING_PATTERNS = {
        r"\bTrustKit\b|\bkTSKPublicKeyHashes\b|\bTSKPinningValidator\b": Signal("TrustKit pinning", "hard"),
        r"\b(?:PinnedCertificatesTrustEvaluator|PublicKeysTrustEvaluator)\b": Signal(
            "Alamofire pinning evaluator", "hard"
        ),
        r"\b(?:SecTrustCopyPublicKey|SecTrustCopyKey|SecCertificateCopyData|SecTrustCopyCertificateChain"
        r"|SecTrustGetCertificateAtIndex)\b": Signal("Server certificate/key extraction for comparison", "moderate"),
        r"\bNSPinnedDomains\b": Signal("ATS pinned domains", "hard", config=True),
        r"\bSecTrustEvaluate(?:WithError)?\b|\bserverTrust\b": Signal(
            "Server trust evaluation (not pinning by itself)", "moderate", weak=True
        ),
    }

    def analyze_source(self, source_dir: Path) -> List[ProtectionAnalysis]:
        """Analyze iOS source code for protection mechanisms"""
        analyses = []

        # Collect indicators
        jb_indicators = self._find_patterns(
            source_dir, self.JAILBREAK_DETECTION_PATTERNS, ProtectionCategory.JAILBREAK_DETECTION
        )
        debug_indicators = self._find_patterns(
            source_dir, self.IOS_DEBUG_DETECTION_PATTERNS, ProtectionCategory.DEBUG_DETECTION
        )
        frida_indicators = self._find_patterns(
            source_dir, self.IOS_FRIDA_DETECTION_PATTERNS, ProtectionCategory.FRIDA_DETECTION
        )
        ssl_indicators = self._find_patterns(source_dir, self.IOS_SSL_PINNING_PATTERNS, ProtectionCategory.SSL_PINNING)

        # Analyze each category
        analyses.append(
            self._analyze_category(
                ProtectionCategory.JAILBREAK_DETECTION,
                jb_indicators,
                [
                    "Check for jailbreak-related files and directories",
                    "Verify URL scheme availability (cydia://)",
                    "Use fork() to detect jailbreak bypass",
                    "Implement sysctl checks",
                ],
            )
        )

        analyses.append(
            self._analyze_category(
                ProtectionCategory.DEBUG_DETECTION,
                debug_indicators,
                [
                    "Use sysctl to check P_TRACED flag",
                    "Implement ptrace(PT_DENY_ATTACH)",
                    "Monitor for debug exceptions",
                    "Check parent process ID",
                ],
            )
        )

        analyses.append(
            self._analyze_category(
                ProtectionCategory.FRIDA_DETECTION,
                frida_indicators,
                [
                    "Scan for Frida artifacts",
                    "Monitor network connections for Frida ports",
                    "Check for Frida libraries in memory",
                    "Implement anti-instrumentation checks",
                ],
            )
        )

        analyses.append(
            self._analyze_category(
                ProtectionCategory.SSL_PINNING,
                ssl_indicators,
                [
                    "Use TrustKit for certificate pinning",
                    "Implement custom URLSession delegate",
                    "Configure ATS properly in Info.plist",
                    "Pin both leaf and intermediate certificates",
                ],
            )
        )

        return analyses
