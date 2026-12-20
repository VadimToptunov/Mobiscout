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


class AndroidProtectionAnalyzer(BaseProtectionAnalyzer):
    """
    Android Runtime Protection Analyzer

    Analyzes Android apps for runtime protection mechanisms.
    """

    EXTENSIONS: ClassVar[List[str]] = [".java", ".kt", ".xml", ".smali"]

    # Patterns are case-sensitive and matched in code only (comments removed), except the
    # ``config=True`` ones, which are matched in XML. Evidence is an API, a library, or a literal
    # a check needs (an su path, a Frida artifact name); ``weak=True`` marks a hint — a method
    # name whose body is unseen, a bare word, a generic API — that is reported but not scored.

    # Root detection patterns
    ROOT_DETECTION_PATTERNS = {
        r'"(?:/system(?:/bin|/xbin|/sd/xbin|/bin/failsafe)?|/sbin|/su/bin|/vendor/bin|/data/local(?:/bin|/xbin)?)/su"': (
            Signal("su binary path check", "easy")
        ),
        r'"which",\s*"su"|"which su"': Signal("su lookup via which", "easy"),
        r'"/system/app/Superuser\.apk"': Signal("Superuser app check", "easy"),
        r'"(?:com\.noshufou\.android\.su|com\.thirdparty\.superuser|eu\.chainfire\.supersu'
        r"|com\.koushikdutta\.superuser|com\.topjohnwu\.magisk)": Signal("Root manager package check", "moderate"),
        r'"test-keys"': Signal("test-keys build tag check", "easy"),
        r"\bRootBeer\b": Signal("RootBeer root detection library", "hard"),
        r"\bSafetyNet\.getClient\b|\bSafetyNetClient\b": Signal("SafetyNet attestation API", "hard"),
        r"\bIntegrityManagerFactory\b|\bStandardIntegrityManager\b": Signal("Play Integrity API", "hard"),
        r"\b(?:isRooted|checkRoot|detectRoot|isDeviceRooted)\b": Signal(
            "Root-check method name (body unseen)", "moderate", weak=True
        ),
        r"\bSafetyNet\b": Signal("SafetyNet mention", "hard", weak=True),
    }

    # Emulator detection patterns
    _BUILD_PROP = r"\bBuild\.(?:FINGERPRINT|MODEL|MANUFACTURER|HARDWARE|PRODUCT|BRAND|DEVICE|BOARD)\b"
    _EMULATOR_VALUE = (
        r'"[^"]*(?:generic|goldfish|ranchu|vbox86|google_sdk|sdk_gphone|sdk_google|Emulator|Genymotion'
        r'|Android SDK built for x86)[^"]*"'
    )
    EMULATOR_DETECTION_PATTERNS = {
        f"{_BUILD_PROP}.*{_EMULATOR_VALUE}|{_EMULATOR_VALUE}.*{_BUILD_PROP}": Signal(
            "Build property compared with an emulator value", "moderate"
        ),
        r'"/dev/(?:qemu_pipe|socket/qemud)"': Signal("QEMU device check", "hard"),
        r'"(?:ro\.kernel\.qemu|init\.goldfish\.rc|/system/lib/libc_malloc_debug_qemu\.so)"': Signal(
            "QEMU property/file check", "hard"
        ),
        r'"com\.(?:bluestacks|bignox)\.': Signal("Known emulator package check", "moderate"),
        r"\bBuild\.(?:FINGERPRINT|HARDWARE)\b": Signal("Device property read", "moderate", weak=True),
        r"\b(?:isEmulator|detectEmulator|isRunningOnEmulator)\b": Signal(
            "Emulator-check method name (body unseen)", "moderate", weak=True
        ),
    }

    # Debug detection patterns
    DEBUG_DETECTION_PATTERNS = {
        r"\bisDebuggerConnected\s*\(": Signal("Debugger check (Debug.isDebuggerConnected)", "easy"),
        r"\bwaitingForDebugger\s*\(": Signal("Debugger check (Debug.waitingForDebugger)", "easy"),
        r'"[^"]*TracerPid': Signal("TracerPid check (/proc/self/status)", "hard"),
        r"\bptrace\s*\(": Signal("ptrace call", "hard"),
        r"\bFLAG_DEBUGGABLE\b": Signal("Own debuggable-flag read (often a build switch)", "easy", weak=True),
        r'\bJDWP\b|"[^"]*jdwp': Signal("JDWP mention", "moderate", weak=True),
    }

    # Frida/Hook detection patterns
    FRIDA_DETECTION_PATTERNS = {
        r'"[^"]*\b(?:frida-server|frida-agent|frida-gadget|frida-helper|libfrida|gum-js-loop|linjector'
        r"|re\.frida\.server)": Signal("Frida artifact name check", "moderate"),
        FRIDA_NAME_MATCH: Signal("Frida name matched in a string check", "easy"),
        r"\b27042\b": Signal("Frida default port check", "moderate"),
        r'"de\.robv\.android\.xposed|"[^"]*XposedBridge': Signal("Xposed class/package check", "moderate"),
        r'"com\.saurik\.substrate': Signal("Substrate package check", "moderate"),
        r"(?i)\bfrida\b": Signal("Frida word mention", "easy", weak=True),
        r"(?i)\bxposed\b": Signal("Xposed word mention", "moderate", weak=True),
        r"(?i)\bsubstrate\b": Signal("Substrate word mention", "moderate", weak=True),
        r'"/proc/self/maps"': Signal("/proc/self/maps read", "moderate", weak=True),
    }

    # Tamper detection patterns
    TAMPER_DETECTION_PATTERNS = {
        r"\bGET_SIGNATURES\b|\bGET_SIGNING_CERTIFICATES\b": Signal("App signature read", "moderate"),
        r"\b(?:signingInfo|getSigningInfo)\b": Signal("Signing info check", "moderate"),
        r"\b(?:checkSignatures|hasSigningCertificate)\s*\(": Signal("Signature verification", "moderate"),
        r"\b(?:getInstallerPackageName|getInstallSourceInfo)\s*\(": Signal(
            "Installer source read (also used for review/update prompts)", "moderate", weak=True
        ),
        r'"classes\.dex"': Signal("DEX file check", "moderate"),
        r"\bIntegrityManagerFactory\b|\bStandardIntegrityManager\b": Signal("Play Integrity API", "hard"),
        r"(?i)\bchecksum\b|\bCRC32\b": Signal("Checksum mention (of any data)", "hard", weak=True),
        r"\.getCrc\s*\(": Signal("ZIP entry CRC read", "hard", weak=True),
    }

    # SSL Pinning patterns
    SSL_PINNING_PATTERNS = {
        r"\bCertificatePinner\b": Signal("OkHttp pinning", "hard"),
        r'"sha256/[A-Za-z0-9+/]{43}=': Signal("Pinned key hash", "hard"),
        r"\bTrustKit\b": Signal("TrustKit pinning", "hard"),
        r"<pin-set\b": Signal("Pin set in network security config", "hard", config=True),
        r"\b(?:TrustManagerFactory|X509TrustManager|checkServerTrusted)\b": Signal(
            "Custom TrustManager (not pinning by itself)", "moderate", weak=True
        ),
        r"network_security_config": Signal(
            "Network security config (not pinning by itself)", "hard", weak=True, config=True
        ),
    }

    def analyze_source(self, source_dir: Path) -> List[ProtectionAnalysis]:
        """Analyze Android source code for protection mechanisms"""
        analyses = []

        # Collect all indicators
        root_indicators = self._find_patterns(
            source_dir, self.ROOT_DETECTION_PATTERNS, ProtectionCategory.ROOT_DETECTION
        )
        emulator_indicators = self._find_patterns(
            source_dir, self.EMULATOR_DETECTION_PATTERNS, ProtectionCategory.EMULATOR_DETECTION
        )
        debug_indicators = self._find_patterns(
            source_dir, self.DEBUG_DETECTION_PATTERNS, ProtectionCategory.DEBUG_DETECTION
        )
        frida_indicators = self._find_patterns(
            source_dir, self.FRIDA_DETECTION_PATTERNS, ProtectionCategory.FRIDA_DETECTION
        )
        tamper_indicators = self._find_patterns(
            source_dir, self.TAMPER_DETECTION_PATTERNS, ProtectionCategory.TAMPER_DETECTION
        )
        ssl_indicators = self._find_patterns(source_dir, self.SSL_PINNING_PATTERNS, ProtectionCategory.SSL_PINNING)

        # Analyze each category
        analyses.append(
            self._analyze_category(
                ProtectionCategory.ROOT_DETECTION,
                root_indicators,
                [
                    "Implement multiple root detection methods",
                    "Use SafetyNet attestation for strong verification",
                    "Combine binary, package, and property checks",
                    "Check for Magisk hide and similar bypass tools",
                ],
            )
        )

        analyses.append(
            self._analyze_category(
                ProtectionCategory.EMULATOR_DETECTION,
                emulator_indicators,
                [
                    "Check multiple device properties",
                    "Analyze build fingerprint and hardware",
                    "Check for emulator-specific files",
                    "Monitor performance characteristics",
                ],
            )
        )

        analyses.append(
            self._analyze_category(
                ProtectionCategory.DEBUG_DETECTION,
                debug_indicators,
                [
                    "Check debugger connection status",
                    "Monitor TracerPid in /proc/self/status",
                    "Use timing-based anti-debug",
                    "Implement multi-threaded debug detection",
                ],
            )
        )

        analyses.append(
            self._analyze_category(
                ProtectionCategory.FRIDA_DETECTION,
                frida_indicators,
                [
                    "Scan for Frida artifacts and libraries",
                    "Monitor for Frida's default port (27042)",
                    "Check for Xposed framework",
                    "Implement memory scanning for hooks",
                ],
            )
        )

        analyses.append(
            self._analyze_category(
                ProtectionCategory.TAMPER_DETECTION,
                tamper_indicators,
                [
                    "Verify APK signature at runtime",
                    "Check DEX file integrity",
                    "Implement checksum verification",
                    "Use code obfuscation to hinder analysis",
                ],
            )
        )

        analyses.append(
            self._analyze_category(
                ProtectionCategory.SSL_PINNING,
                ssl_indicators,
                [
                    "Implement certificate pinning with OkHttp",
                    "Use network_security_config.xml",
                    "Pin multiple certificates for redundancy",
                    "Implement backup pins for certificate rotation",
                ],
            )
        )

        return analyses
