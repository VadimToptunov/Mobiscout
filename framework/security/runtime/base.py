"""
Runtime Protection Analyzer

Analyzes runtime security protections and detection mechanisms.

Features:
- Anti-tampering detection analysis
- Anti-debugging protection analysis
- Root/Jailbreak detection analysis
- Emulator detection analysis
- Code integrity verification
- Memory protection analysis
- Hooking detection analysis
- Frida/Xposed detection analysis
"""

import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import ClassVar, Dict, Any, List, Mapping, NamedTuple, Optional, Tuple, Union


class ProtectionCategory(Enum):
    """Protection categories"""

    ROOT_DETECTION = "root_detection"
    JAILBREAK_DETECTION = "jailbreak_detection"
    EMULATOR_DETECTION = "emulator_detection"
    DEBUG_DETECTION = "debug_detection"
    TAMPER_DETECTION = "tamper_detection"
    HOOK_DETECTION = "hook_detection"
    FRIDA_DETECTION = "frida_detection"
    MEMORY_PROTECTION = "memory_protection"
    CODE_INTEGRITY = "code_integrity"
    SSL_PINNING = "ssl_pinning"
    OBFUSCATION = "obfuscation"


class ImplementationQuality(Enum):
    """Protection implementation quality"""

    STRONG = "strong"
    MODERATE = "moderate"
    WEAK = "weak"
    NONE = "none"


@dataclass
class ProtectionIndicator:
    """A protection indicator found in code"""

    category: ProtectionCategory
    indicator: str
    location: str
    line_number: int
    description: str
    bypass_difficulty: str  # easy, moderate, hard
    # A hint (a name, a word, a generic API) does not show the protection exists on its own;
    # it is reported, never scored.
    weak: bool = False


class Signal(NamedTuple):
    """What a pattern means when it matches.

    ``weak`` marks a hint — a method name whose body is unseen, a bare word, a generic API —
    that does not show the protection exists. ``config`` patterns are matched in the config
    files (``.xml`` / ``.plist``), every other pattern in code only (never in comments).
    """

    description: str
    difficulty: str  # easy, moderate, hard
    weak: bool = False
    config: bool = False


# A pattern table maps a case-sensitive regex to its Signal (a bare (description, difficulty)
# pair is an evidence code pattern).
PatternTable = Mapping[str, Union[Signal, Tuple[str, str]]]

# The literal "frida" (any case) searched for in a string — a loaded-module name from
# /proc/self/maps or _dyld_get_image_name: ``it.contains("frida")``, ``strstr(name, "frida")``,
# ``[name containsString:@"frida"]``. The bare word elsewhere is only a hint.
FRIDA_NAME_MATCH = (
    r"\b(?:contains|containsString|localizedCaseInsensitiveContains|strstr|strcasestr|indexOf|startsWith"
    r'|endsWith|hasPrefix|hasSuffix|range|rangeOfString)\s*[(:][^)]*"(?i:frida)"'
)

_CONFIG_EXTENSIONS = (".xml", ".plist")
# Test sources and build output are not the app's runtime code. Only directories are judged: a
# production class may be named ``…Test`` (``DeviceIntegrityTest`` under src/main is app code).
_TEST_DIR = re.compile(
    r"^(?:[Tt]ests?|testing|androidTest\w*|sharedTest|testFixtures|test[A-Z]\w*)$|\w(?:Tests|UITests)$"
)
_GENERATED_DIRS = {"build", ".gradle", "DerivedData"}


def _is_app_source(rel: Path) -> bool:
    """Whether a file (relative to the scanned root) is app code, not tests or build output."""
    return not any(part in _GENERATED_DIRS or _TEST_DIR.search(part) for part in rel.parts[:-1])


def _code_lines(text: str, ext: str) -> List[str]:
    """The lines of a source file with comments blanked; string literals and line numbers kept.

    A word in a comment ("which supports", "Black Friday") is not code that checks anything.
    """
    if ext == ".smali":
        return ["" if line.lstrip().startswith("#") else line for line in text.splitlines()]
    out: List[str] = []
    in_block = False
    for line in text.splitlines():
        kept: List[str] = []
        quote: Optional[str] = None
        i = 0
        while i < len(line):
            two = line[i : i + 2]
            if in_block:
                in_block = two != "*/"
                i += 1 if in_block else 2
                continue
            ch = line[i]
            if quote:
                kept.append(two if ch == "\\" else ch)
                quote = None if ch == quote else quote
                i += 2 if ch == "\\" else 1
                continue
            if two == "//":
                break
            if two == "/*":
                in_block = True
                i += 2
                continue
            quote = ch if ch in "\"'" else None
            kept.append(ch)
            i += 1
        out.append("".join(kept))
    return out


@dataclass
class ProtectionAnalysis:
    """Protection analysis result"""

    category: ProtectionCategory
    implemented: bool
    quality: ImplementationQuality
    indicators: List[ProtectionIndicator]
    recommendations: List[str]
    score: float  # 0-100, from the evidence ``indicators`` only
    # Hints found in a category with no evidence: shown, never scored.
    weak_hints: List[ProtectionIndicator] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        def rows(indicators: List[ProtectionIndicator]) -> List[Dict[str, Any]]:
            return [
                {
                    "indicator": i.indicator,
                    "location": i.location,
                    "line": i.line_number,
                    "description": i.description,
                    "bypass_difficulty": i.bypass_difficulty,
                }
                for i in indicators
            ]

        return {
            "category": self.category.value,
            "implemented": self.implemented,
            "quality": self.quality.value,
            "indicators": rows(self.indicators),
            "weak_hints": rows(self.weak_hints),
            "recommendations": self.recommendations,
            "score": self.score,
        }


@dataclass
class ProtectionStatus:
    """Status of a specific protection mechanism - for CLI compatibility"""

    detected: bool = False
    strength: str = "none"  # strong, medium, weak, none
    details: str = ""
    # "<what> — <file>:<line>" for each piece of evidence the strength was scored from.
    evidence: List[str] = field(default_factory=list)
    # Hints that were found but not scored (the protection is not detected from them).
    weak_hints: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "detected": self.detected,
            "strength": self.strength,
            "details": self.details,
            "evidence": self.evidence,
            "weak_hints": self.weak_hints,
        }


@dataclass
class BypassMethod:
    """Potential bypass method"""

    method: str
    description: str
    difficulty: str  # easy, moderate, hard

    def to_dict(self) -> Dict[str, Any]:
        return {
            "method": self.method,
            "description": self.description,
            "difficulty": self.difficulty,
        }


@dataclass
class RuntimeProtectionResult:
    """Complete runtime protection analysis result - for CLI compatibility"""

    root_detection: ProtectionStatus = field(default_factory=ProtectionStatus)
    emulator_detection: ProtectionStatus = field(default_factory=ProtectionStatus)
    debug_detection: ProtectionStatus = field(default_factory=ProtectionStatus)
    tamper_detection: ProtectionStatus = field(default_factory=ProtectionStatus)
    hook_detection: ProtectionStatus = field(default_factory=ProtectionStatus)
    ssl_pinning: ProtectionStatus = field(default_factory=ProtectionStatus)
    obfuscation: ProtectionStatus = field(default_factory=ProtectionStatus)
    recommendations: List[str] = field(default_factory=list)
    bypass_methods: List[BypassMethod] = field(default_factory=list)
    score: float = 0.0
    # Why nothing was analysed (an app binary was given, not source); None when the analysis ran.
    # A not-analysed result has no score: ``score`` stays 0.0 but must not be read as "unprotected".
    not_analysed: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "root_detection": self.root_detection.to_dict(),
            "emulator_detection": self.emulator_detection.to_dict(),
            "debug_detection": self.debug_detection.to_dict(),
            "tamper_detection": self.tamper_detection.to_dict(),
            "hook_detection": self.hook_detection.to_dict(),
            "ssl_pinning": self.ssl_pinning.to_dict(),
            "obfuscation": self.obfuscation.to_dict(),
            "recommendations": self.recommendations,
            "bypass_methods": [b.to_dict() for b in self.bypass_methods],
            "score": None if self.not_analysed else self.score,
            "not_analysed": self.not_analysed,
        }


@dataclass
class QuickCheckResult:
    """Quick protection check result - for CLI compatibility"""

    has_root_detection: bool = False
    has_emulator_detection: bool = False
    has_debug_detection: bool = False
    has_tamper_detection: bool = False
    has_ssl_pinning: bool = False
    has_obfuscation: bool = False
    # Why nothing was analysed; None when the check ran. The ``has_*`` flags are then all False
    # because nothing was read, not because the protections are missing.
    not_analysed: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "has_root_detection": self.has_root_detection,
            "has_emulator_detection": self.has_emulator_detection,
            "has_debug_detection": self.has_debug_detection,
            "has_tamper_detection": self.has_tamper_detection,
            "has_ssl_pinning": self.has_ssl_pinning,
            "has_obfuscation": self.has_obfuscation,
            "not_analysed": self.not_analysed,
        }


class BaseProtectionAnalyzer:
    """Shared source-scanning logic for the platform protection analyzers.

    ``_find_patterns`` and ``_analyze_category`` were byte-identical in the
    Android and iOS analyzers; they live here now. Subclasses only declare the
    source file ``EXTENSIONS`` they scan plus their own pattern dicts and
    recommendations, and implement ``analyze_source``.
    """

    # File extensions a subclass scans; overridden per platform.
    EXTENSIONS: ClassVar[List[str]] = []

    def _find_patterns(
        self, source_dir: Path, patterns: PatternTable, category: ProtectionCategory
    ) -> List[ProtectionIndicator]:
        """Find protection patterns in the app's source (tests and build output skipped).

        Patterns are case-sensitive (identifiers are); code patterns are matched in code with
        comments removed, config patterns in ``.xml`` / ``.plist`` files.
        """
        signals = [(pattern, re.compile(pattern), Signal(*value)) for pattern, value in patterns.items()]
        indicators = []

        for ext in self.EXTENSIONS:
            is_config = ext in _CONFIG_EXTENSIONS
            wanted = [(p, rx, sig) for p, rx, sig in signals if sig.config == is_config]
            if not wanted:
                continue
            for file_path in source_dir.rglob(f"*{ext}"):
                if not _is_app_source(file_path.relative_to(source_dir)):
                    continue
                try:
                    content = file_path.read_text(encoding="utf-8", errors="ignore")
                except (OSError, UnicodeDecodeError):
                    continue
                lines = content.splitlines() if is_config else _code_lines(content, ext)
                for pattern, regex, sig in wanted:
                    for i, line in enumerate(lines, 1):
                        if regex.search(line):
                            indicators.append(
                                ProtectionIndicator(
                                    category=category,
                                    indicator=pattern,
                                    location=str(file_path),
                                    line_number=i,
                                    description=sig.description,
                                    bypass_difficulty=sig.difficulty,
                                    weak=sig.weak,
                                )
                            )

        return indicators

    def _analyze_category(
        self, category: ProtectionCategory, indicators: List[ProtectionIndicator], recommendations: List[str]
    ) -> ProtectionAnalysis:
        """Analyze a protection category from its evidence; hints alone do not detect it."""
        evidence = [i for i in indicators if not i.weak]
        if not evidence:
            return ProtectionAnalysis(
                category=category,
                implemented=False,
                quality=ImplementationQuality.NONE,
                indicators=[],
                recommendations=recommendations,
                score=0.0,
                weak_hints=[i for i in indicators if i.weak],
            )

        # Quality from the distinct checks found, by bypass difficulty: twenty lines of one
        # check are one check.
        difficulty = {i.indicator: i.bypass_difficulty for i in evidence}
        weights = {"hard": 3, "moderate": 2, "easy": 1}
        weighted_score = sum(weights.get(d, 1) for d in difficulty.values()) / (len(difficulty) * 3) * 100

        if weighted_score >= 70:
            quality = ImplementationQuality.STRONG
        elif weighted_score >= 40:
            quality = ImplementationQuality.MODERATE
        else:
            quality = ImplementationQuality.WEAK

        # Filter recommendations to what's not implemented
        remaining_recommendations = recommendations[:3] if quality == ImplementationQuality.WEAK else []

        return ProtectionAnalysis(
            category=category,
            implemented=True,
            quality=quality,
            indicators=evidence,
            recommendations=remaining_recommendations,
            score=weighted_score,
        )
