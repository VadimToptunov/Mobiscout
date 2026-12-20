"""Analyzer extracted from runtime_protection (mechanical split; see runtime/base.py)."""

from collections import Counter
from html import escape
from pathlib import Path
from typing import List

from framework.security.runtime.base import (
    ProtectionAnalysis,
    ProtectionCategory,
    ProtectionIndicator,
    ProtectionStatus,
    BypassMethod,
    RuntimeProtectionResult,
    QuickCheckResult,
)

from framework.security.runtime.android import AndroidProtectionAnalyzer
from framework.security.runtime.ios import IOSProtectionAnalyzer


def _binary_note(app_path: Path) -> str:
    """The "Not analysed" reason for an app binary.

    The protection patterns are source-code patterns (``frida``, ``which su``, ``CRC32``…);
    grepped over an APK/IPA's strings they match license texts, UI resources and library
    code, so a plain app would score as protected.
    """
    return (
        f"Not analysed: {app_path.name} is an app binary — runtime protections are detected from "
        "source. Decompile it (jadx / apktool / class-dump) and pass the source directory."
    )


def _no_source_note(source_dir: Path, platform: str, extensions: List[str]) -> str:
    """The "Not analysed" reason for a directory without a file the platform analyzer reads.

    Every check would find no pattern there, which reads as "every protection missing"
    about code that was never read (an empty folder, docs only, or the other platform's source).
    """
    return (
        f"Not analysed: no {platform} source files ({', '.join(extensions)}) in {source_dir} — "
        "pass the app's source directory."
    )


def _not_analysed(note: str) -> RuntimeProtectionResult:
    """The result when nothing was read: nothing detected, every status marked "Not analysed".

    No bypass methods are listed either — "App can run on rooted devices" would be a claim
    about code that was never read.
    """
    return RuntimeProtectionResult(
        root_detection=ProtectionStatus(details=note),
        emulator_detection=ProtectionStatus(details=note),
        debug_detection=ProtectionStatus(details=note),
        tamper_detection=ProtectionStatus(details=note),
        hook_detection=ProtectionStatus(details=note),
        ssl_pinning=ProtectionStatus(details=note),
        obfuscation=ProtectionStatus(details=note),
        recommendations=[note],
        not_analysed=note,
    )


def _where(indicator: ProtectionIndicator, root: Path) -> str:
    """``<what> — <file>:<line>`` with the file relative to the analysed source root."""
    location = Path(indicator.location)
    try:
        location = location.relative_to(root)
    except ValueError:
        pass
    return f"{indicator.description} — {location.as_posix()}:{indicator.line_number}"


def _status(analysis: ProtectionAnalysis, root: Path) -> ProtectionStatus:
    """The CLI status of one category: a score only next to the evidence it came from.

    A category with hints only (a method name, a bare word, a generic API) is not detected;
    its hints are listed so a reviewer can look, but they are not scored.
    """
    if analysis.implemented:
        evidence = [_where(i, root) for i in analysis.indicators]
        return ProtectionStatus(
            detected=True,
            strength=analysis.quality.value,
            details=f"Score: {analysis.score:.0f}% from {len(evidence)} evidence item(s)",
            evidence=evidence,
        )
    hints = [_where(i, root) for i in analysis.weak_hints]
    if not hints:
        return ProtectionStatus(details="Not detected (no evidence)")
    counts = Counter(i.description for i in analysis.weak_hints)
    summary = ", ".join(f"{what} ×{n}" if n > 1 else what for what, n in counts.items())
    return ProtectionStatus(details=f"Not detected (weak hints: {summary})", weak_hints=hints)


class RuntimeProtectionAnalyzer:
    """
    Comprehensive Runtime Protection Analyzer

    Analyzes mobile apps for runtime protection implementations.
    """

    def __init__(self) -> None:
        self.android_analyzer = AndroidProtectionAnalyzer()
        self.ios_analyzer = IOSProtectionAnalyzer()

    def analyze(self, app_path: Path, platform: str) -> RuntimeProtectionResult:
        """
        Analyze app binary for runtime protections.

        This method returns a RuntimeProtectionResult for CLI compatibility.
        """
        # A directory is analyzed as source. A file (APK/IPA/binary) is reported as not
        # analysed — never via its parent folder, whose unrelated files are not the app.
        if app_path.is_file():
            return _not_analysed(_binary_note(app_path))
        platform_analyzer = self.android_analyzer if platform == "android" else self.ios_analyzer
        extensions = platform_analyzer.EXTENSIONS
        if not any(next(app_path.rglob(f"*{ext}"), None) is not None for ext in extensions):
            return _not_analysed(_no_source_note(app_path, platform, extensions))
        analyses = platform_analyzer.analyze_source(app_path)

        result = RuntimeProtectionResult()
        all_recommendations = []

        # Map analyses to result attributes
        for analysis in analyses:
            status = _status(analysis, app_path)

            if analysis.category == ProtectionCategory.ROOT_DETECTION:
                result.root_detection = status
            elif analysis.category == ProtectionCategory.JAILBREAK_DETECTION:
                result.root_detection = status  # Map jailbreak to root for unified interface
            elif analysis.category == ProtectionCategory.EMULATOR_DETECTION:
                result.emulator_detection = status
            elif analysis.category == ProtectionCategory.DEBUG_DETECTION:
                result.debug_detection = status
            elif analysis.category == ProtectionCategory.TAMPER_DETECTION:
                result.tamper_detection = status
            elif analysis.category in [ProtectionCategory.HOOK_DETECTION, ProtectionCategory.FRIDA_DETECTION]:
                result.hook_detection = status
            elif analysis.category == ProtectionCategory.SSL_PINNING:
                result.ssl_pinning = status
            elif analysis.category == ProtectionCategory.OBFUSCATION:
                result.obfuscation = status

            all_recommendations.extend(analysis.recommendations)

        result.recommendations = list(set(all_recommendations))[:10]

        # Calculate overall score
        protections = [
            result.root_detection,
            result.emulator_detection,
            result.debug_detection,
            result.tamper_detection,
            result.hook_detection,
            result.ssl_pinning,
            result.obfuscation,
        ]
        detected_count = sum(1 for p in protections if p.detected)
        result.score = (detected_count / len(protections)) * 100

        # Add potential bypass methods for missing protections
        if not result.root_detection.detected:
            result.bypass_methods.append(
                BypassMethod(
                    method="Root/Jailbreak bypass",
                    description="App can run on rooted/jailbroken devices without detection",
                    difficulty="easy",
                )
            )
        if not result.hook_detection.detected:
            result.bypass_methods.append(
                BypassMethod(
                    method="Frida/Xposed hooking",
                    description="App vulnerable to runtime instrumentation frameworks",
                    difficulty="easy",
                )
            )
        if not result.debug_detection.detected:
            result.bypass_methods.append(
                BypassMethod(
                    method="Debugger attachment",
                    description="App can be debugged to analyze runtime behavior",
                    difficulty="easy",
                )
            )

        return result

    def quick_check(self, app_path: Path, platform: str) -> QuickCheckResult:
        """
        Quick check for protection mechanisms.

        Returns a simple result with boolean flags.
        """
        full_result = self.analyze(app_path, platform)

        return QuickCheckResult(
            has_root_detection=full_result.root_detection.detected,
            has_emulator_detection=full_result.emulator_detection.detected,
            has_debug_detection=full_result.debug_detection.detected,
            has_tamper_detection=full_result.tamper_detection.detected,
            has_ssl_pinning=full_result.ssl_pinning.detected,
            has_obfuscation=full_result.obfuscation.detected,
            not_analysed=full_result.not_analysed,
        )

    def export_html(self, result: RuntimeProtectionResult, output_path: Path) -> None:
        """Export RuntimeProtectionResult to HTML report"""
        output_path.parent.mkdir(parents=True, exist_ok=True)

        # A not-analysed result has no score: a "0%" would read as "no protections".
        if result.not_analysed:
            score_html = '<div class="score not-analysed">Not analysed</div>'
        else:
            band = (
                "excellent"
                if result.score >= 80
                else "good" if result.score >= 60 else "moderate" if result.score >= 40 else "weak"
            )
            score_html = f'<div class="score {band}">{result.score:.0f}%</div>'

        html = f"""<!DOCTYPE html>
<html>
<head>
    <title>Runtime Protection Analysis Report</title>
    <style>
        body {{ font-family: -apple-system, BlinkMacSystemFont, sans-serif; margin: 40px; background: #f5f5f5; }}
        .container {{ max-width: 900px; margin: 0 auto; background: white; padding: 30px; border-radius: 8px; box-shadow: 0 2px 4px rgba(0,0,0,0.1); }}
        h1 {{ color: #333; border-bottom: 2px solid #007bff; padding-bottom: 10px; }}
        .score {{ font-size: 48px; font-weight: bold; text-align: center; padding: 20px; }}
        .score.excellent {{ color: #28a745; }}
        .score.good {{ color: #17a2b8; }}
        .score.moderate {{ color: #ffc107; }}
        .score.weak {{ color: #dc3545; }}
        .score.not-analysed {{ color: #6c757d; font-size: 28px; }}
        .protection {{ display: flex; justify-content: space-between; padding: 15px; border: 1px solid #ddd; margin: 10px 0; border-radius: 4px; }}
        .protection.detected {{ border-left: 4px solid #28a745; }}
        .protection.missing {{ border-left: 4px solid #dc3545; background: #fff5f5; }}
        .status {{ font-weight: bold; }}
        .status.detected {{ color: #28a745; }}
        .status.missing {{ color: #dc3545; }}
        .status.not-analysed {{ color: #6c757d; }}
        .strength {{ color: #666; font-size: 14px; }}
        .recommendations {{ background: #e7f3ff; padding: 15px; border-radius: 4px; margin-top: 20px; }}
        .bypass {{ background: #fff3cd; padding: 10px; margin: 5px 0; border-radius: 4px; }}
    </style>
</head>
<body>
    <div class="container">
        <h1>Runtime Protection Analysis</h1>
        {score_html}

        <h2>Protection Mechanisms</h2>
"""

        protections = [
            ("Root/Jailbreak Detection", result.root_detection),
            ("Emulator Detection", result.emulator_detection),
            ("Debug Detection", result.debug_detection),
            ("Tamper Detection", result.tamper_detection),
            ("Hook Detection", result.hook_detection),
            ("SSL Pinning", result.ssl_pinning),
            ("Code Obfuscation", result.obfuscation),
        ]

        for name, prot in protections:
            if result.not_analysed:
                status_class, status_text = "not-analysed", "Not analysed"
            else:
                status_class = "detected" if prot.detected else "missing"
                status_text = "✓ Detected" if prot.detected else "✗ Missing"
            # The score's evidence (or the unscored hints) under its details.
            evidence_html = "".join(
                f'\n                <div class="strength">• {escape(e)}</div>' for e in prot.evidence or prot.weak_hints
            )
            html += f"""
        <div class="protection {status_class}">
            <div>
                <strong>{name}</strong>
                <div class="strength">Strength: {escape(prot.strength.upper())}</div>
                <div class="strength">{escape(prot.details)}</div>{evidence_html}
            </div>
            <div class="status {status_class}">{status_text}</div>
        </div>
"""

        if result.recommendations:
            html += """
        <div class="recommendations">
            <h3>Recommendations</h3>
            <ul>
"""
            for rec in result.recommendations:
                html += f"            <li>{escape(rec)}</li>\n"
            html += """
            </ul>
        </div>
"""

        if result.bypass_methods:
            html += """
        <h3>Potential Bypass Methods</h3>
"""
            for bypass in result.bypass_methods:
                html += f"""
        <div class="bypass">
            <strong>{escape(bypass.method)}</strong> ({escape(bypass.difficulty)})
            <p>{escape(bypass.description)}</p>
        </div>
"""

        html += """
    </div>
</body>
</html>
"""

        with open(output_path, "w", encoding="utf-8") as f:
            f.write(html)
