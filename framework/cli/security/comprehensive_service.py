"""Service layer for ``mobiscout security comprehensive``.

Running the five security analyses (decompile, SAST, runtime, supply chain,
DAST), tallying severities, scoring runtime protections and saving the JSON
reports is plain logic that used to be tangled with the rich progress/table
rendering inside the command. It lives here so it can be unit-tested with stub
analyzers instead of real binaries.

The command in :mod:`framework.cli.security.comprehensive_cmd` stays a thin
shell: it renders the header/table/risk lines and turns :attr:`ComprehensiveScan.exit_code`
into the process exit status.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, List, Optional, Tuple

from framework.security.dast_analyzer import DASTAnalyzer
from framework.security.decompile.base import NOT_ANALYSED_SUFFIX
from framework.security.decompiler import Decompiler
from framework.security.runtime_protection import RuntimeProtectionAnalyzer
from framework.security import coverage
from framework.security.sast_analyzer import SASTAnalyzer
from framework.security.supply_chain import SupplyChainAnalyzer

COMPLETE = "Complete"
NOT_ANALYSED = "Not analysed"
# Some of the input was read and some was not (decompilation; SAST with source it has no rules for).
PARTIAL = "Partial"

# The app binaries APP_PATH may be; any other APP_PATH must be the app's source directory.
BINARY_SUFFIXES = (".apk", ".ipa")

# The analyses whose results feed the risk verdict. Decompilation runs on a binary, but its
# findings are not tallied, so it cannot make a verdict on its own.
_VERDICT_ANALYSES = ("SAST", "Runtime Protection", "Supply Chain", "DAST")


@dataclass
class ComprehensiveScan:
    """The combined result of a comprehensive security scan.

    Attributes:
        decompile_result: Binary decompilation result, or None when APP_PATH is a source directory.
        sast_result: SAST result, or None if it did not run.
        runtime_result: Runtime-protection analysis result (may itself be "not analysed").
        supply_result: Supply-chain result, or None if no source path.
        dast_result: DAST result, or None if no target host.
        total_critical: Critical findings summed across SAST/supply/DAST.
        total_high: High findings summed across SAST/supply/DAST.
        runtime_score: Percentage of runtime protections detected (0–100), or None when the
            runtime analysis did not run — never 0, which would read as "unprotected".
        analyses: ``(name, status, detail)`` rows for the summary table. ``status`` is
            :data:`COMPLETE`, :data:`PARTIAL` or :data:`NOT_ANALYSED`; for a partial or
            not-analysed row ``detail`` gives the reason.
    """

    decompile_result: Any
    runtime_result: Any
    runtime_score: Optional[float]
    sast_result: Optional[Any] = None
    supply_result: Optional[Any] = None
    dast_result: Optional[Any] = None
    total_critical: int = 0
    total_high: int = 0
    analyses: List[Tuple[str, str, str]] = field(default_factory=list)

    @property
    def completed(self) -> List[str]:
        """Names of the analyses that ran."""
        return [name for name, status, _ in self.analyses if status == COMPLETE]

    @property
    def not_analysed(self) -> List[Tuple[str, str]]:
        """``(name, reason)`` for every analysis that did not run."""
        return [(name, detail) for name, status, detail in self.analyses if status == NOT_ANALYSED]

    @property
    def partial(self) -> List[Tuple[str, str]]:
        """``(name, detail)`` for every analysis that read only part of its input."""
        return [(name, detail) for name, status, detail in self.analyses if status == PARTIAL]

    @property
    def verdict_basis(self) -> List[str]:
        """The verdict-feeding analyses that ran (whole or in part); empty means there is no verdict."""
        return [n for n, status, _ in self.analyses if status in (COMPLETE, PARTIAL) and n in _VERDICT_ANALYSES]

    @property
    def verdict(self) -> Tuple[str, str]:
        """The overall risk line as ``(level, text)``, built only from the analyses that ran.

        ``level`` is ``critical``/``high``/``moderate``/``ok``/``partial``/``none``. A check that
        did not run never pushes the verdict either way: with none run there is no verdict, and
        "reasonable security posture" is printed only when every analysis ran.
        """
        basis = self.verdict_basis
        if not basis:
            return "none", "No risk verdict: none of " + ", ".join(_VERDICT_ANALYSES) + " ran (see Not analysed)."
        ran = "Based on: " + ", ".join(basis) + "."
        partly = [name for name, _ in self.partial if name in _VERDICT_ANALYSES]
        if partly:
            ran += " Partly analysed: " + ", ".join(partly) + "."
        if self.not_analysed:
            ran += " Not analysed: " + ", ".join(name for name, _ in self.not_analysed) + "."
        if self.total_critical > 0:
            return "critical", f"CRITICAL RISK - Immediate remediation required! {ran}"
        if self.total_high > 5:
            return "high", f"HIGH RISK - Significant security issues found. {ran}"
        if self.runtime_score is not None and self.runtime_score < 50:
            return "moderate", f"MODERATE RISK - Missing runtime protections. {ran}"
        if self.not_analysed or partly:
            return "partial", f"No major issues in the analyses that ran — not a clean result. {ran}"
        return "ok", f"Application has reasonable security posture. {ran}"

    @property
    def exit_code(self) -> int:
        """Process exit status: 2 if any critical, 1 if any high or if no verdict-feeding
        analysis ran (nothing checked is not a pass), else 0."""
        if self.total_critical > 0:
            return 2
        if self.total_high > 0 or not self.verdict_basis:
            return 1
        return 0


def _tally(items: Any, severity_of: Callable[[Any], str]) -> Tuple[int, int]:
    """Count critical/high severities in ``items``.

    Args:
        items: Iterable of findings/vulnerabilities.
        severity_of: Maps one item to its severity string.

    Returns:
        A ``(critical, high)`` count pair.
    """
    critical = high = 0
    for item in items:
        sev = severity_of(item)
        if sev == "critical":
            critical += 1
        elif sev == "high":
            high += 1
    return critical, high


def unsupported_app_path(app_path: Path) -> Optional[str]:
    """Why ``app_path`` cannot be scanned, or None when it can.

    An ``.apk``/``.ipa`` is decompiled; a directory is the app's source. An iOS ``.app`` bundle
    is a directory too, but compiled, so reading it as source would misreport it.
    """
    if app_path.is_dir():
        if app_path.suffix.lower() == ".app":
            return (
                f"{app_path.name} is an .app bundle, not source: package it as an .ipa "
                f"(Payload/{app_path.name}) or pass the app's source directory"
            )
        return None
    if app_path.suffix.lower() in BINARY_SUFFIXES:
        return None
    return f"{app_path.name} is not a supported input: give an .apk, an .ipa, or the app's source directory"


def _decompile_row(decompile_result: Any) -> Tuple[str, str, str]:
    """The summary-table row for the decompilation step.

    A part of the binary that could not be read (the manifest / Info.plist, or the app code)
    makes the row :data:`PARTIAL`, or :data:`NOT_ANALYSED` when nothing was read, so the
    issue count is never presented as a completed analysis.
    """
    gaps = decompile_result.not_analysed
    if not gaps:
        return ("Binary Decompilation", COMPLETE, f"{len(decompile_result.security_findings)} issues")
    if decompile_result.nothing_read:
        return ("Binary Decompilation", NOT_ANALYSED, "; ".join(gaps))
    reasons = "not analysed: " + "; ".join(gaps)
    issues = [f for f in decompile_result.security_findings if not f.title.endswith(NOT_ANALYSED_SUFFIX)]
    return ("Binary Decompilation", PARTIAL, f"{len(issues)} issues in the parts read; {reasons}")


def run_comprehensive_scan(
    app_path: Path,
    platform: str,
    *,
    source_path: Optional[Path] = None,
    target_host: Optional[str] = None,
    on_step: Optional[Callable[[str], None]] = None,
) -> ComprehensiveScan:
    """Run all five security analyses and assemble a :class:`ComprehensiveScan`.

    ``app_path`` is an app binary (decompiled) or the app's source directory, which is
    then the source for the other analyses (``source_path``, if given, takes precedence)
    and decompilation is "Not analysed: no binary given". SAST runs against the given
    source (or the decompiled output); runtime protections are read from the source directory
    (an app binary, or a directory without the platform's source, yields "Not
    analysed"); supply-chain runs only with a source path, and DAST only with a
    target host it can open a TLS connection to. Every analysis that did not
    run gets a ``Not analysed`` row with its reason and is left out of the
    tallies, the runtime score and the verdict.

    Args:
        app_path: The app binary (``.apk``/``.ipa``) or the app's source directory.
        platform: ``"android"`` or ``"ios"`` (selects runtime checks).
        source_path: Source tree for SAST, runtime protections and supply chain (optional).
        target_host: Host for DAST (optional).
        on_step: Called with a human label before each of the five steps, for a
            progress display; ignored if None.

    Returns:
        The assembled scan result (sub-results, tallies, runtime score, table rows).

    Raises:
        ValueError: ``app_path`` is neither a supported binary nor a directory
            (see :func:`unsupported_app_path`).
    """
    problem = unsupported_app_path(app_path)
    if problem:
        raise ValueError(problem)
    binary_given = not app_path.is_dir()
    if not binary_given:
        source_path = source_path or app_path

    def step(label: str) -> None:
        if on_step:
            on_step(label)

    total_critical = 0
    total_high = 0
    sast_result = supply_result = dast_result = None
    analyses: List[Tuple[str, str, str]] = []
    source_dir = source_path if source_path and source_path.is_dir() else None

    # 1. Decompilation — only of a binary.
    step("[1/5] Decompiling binary...")
    decompile_result = None
    if binary_given:
        decompile_result = Decompiler().decompile(app_path, extract_strings=True, analyze_native=True)
        analyses.append(_decompile_row(decompile_result))
    else:
        analyses.append(
            ("Binary Decompilation", NOT_ANALYSED, f"no binary given ({app_path.name} is a source directory)")
        )

    # 2. SAST — against provided source, else the decompiled output.
    step("[2/5] Running SAST analysis...")
    sast_source = source_path or (decompile_result.output_dir if decompile_result else None)
    if not (sast_source and Path(sast_source).exists()):
        analyses.append(("SAST", NOT_ANALYSED, f"no source to scan ({sast_source or 'none'} does not exist)"))
    else:
        sast_run = SASTAnalyzer().analyze(Path(sast_source))
        if sast_run.files_scanned == 0:
            # An empty scan found nothing because it read nothing (#645).
            analyses.append(("SAST", NOT_ANALYSED, f"no analyzable source files in {sast_source}"))
        else:
            sast_result = sast_run
            c, h = _tally(sast_result.findings, lambda f: f.severity.value)
            total_critical += c
            total_high += h
            where = "" if source_path else " (in the decompiled output)"
            row = f"{len(sast_result.findings)} vulnerabilities{where}"
            if sast_result.not_analysed:  # source in a language SAST has no rules for
                unread = ", ".join(coverage.describe(sast_result.not_analysed))
                analyses.append(("SAST", PARTIAL, f"{row} in the files read; not analysed: {unread}"))
            else:
                analyses.append(("SAST", COMPLETE, row))

    # 3. Runtime protection — read from the app's own source when given. An app binary is
    #    reported "Not analysed" by the analyzer; the decompiled output is not used either,
    #    since bundled libraries' own root checks would read as the app's (#645).
    step("[3/5] Analyzing runtime protections...")
    runtime_result = RuntimeProtectionAnalyzer().analyze(source_dir or app_path, platform)
    runtime_score: Optional[float] = None
    if runtime_result.not_analysed and source_dir:
        # A source directory without a file the platform analyzer reads: scoring it would
        # report every protection missing in code that was never read.
        analyses.append(
            ("Runtime Protection", NOT_ANALYSED, runtime_result.not_analysed.removeprefix("Not analysed: "))
        )
    elif runtime_result.not_analysed:
        analyses.append(
            (
                "Runtime Protection",
                NOT_ANALYSED,
                f"{app_path.name} is an app binary; runtime protections are read from source — "
                "pass the source directory as --source-path",
            )
        )
    else:
        protections = [
            runtime_result.root_detection,
            runtime_result.emulator_detection,
            runtime_result.debug_detection,
            runtime_result.tamper_detection,
            runtime_result.hook_detection,
            runtime_result.ssl_pinning,
            runtime_result.obfuscation,
        ]
        runtime_score = (sum(1 for p in protections if p.detected) / len(protections)) * 100
        analyses.append(("Runtime Protection", COMPLETE, f"Score: {runtime_score:.0f}%"))

    # 4. Supply chain — only with a source path.
    step("[4/5] Checking supply chain...")
    if not source_path:
        analyses.append(("Supply Chain", NOT_ANALYSED, "no --source-path given"))
    elif not source_path.exists():
        analyses.append(("Supply Chain", NOT_ANALYSED, f"{source_path} does not exist"))
    else:
        supply_run = SupplyChainAnalyzer().analyze(source_path)
        if supply_run.not_analysed:
            # No dependency read means no dependency checked, not "0 vulnerabilities".
            analyses.append(("Supply Chain", NOT_ANALYSED, supply_run.not_analysed))
        else:
            supply_result = supply_run
            c, h = _tally(supply_result.vulnerabilities, lambda v: v.severity)
            total_critical += c
            total_high += h
            analyses.append(("Supply Chain", COMPLETE, f"{len(supply_result.vulnerabilities)} vulnerabilities"))

    # 5. DAST — only with a target host.
    step("[5/5] Running DAST analysis...")
    if not target_host:
        analyses.append(("DAST", NOT_ANALYSED, "no --target-host given"))
    else:
        dast_run = DASTAnalyzer().analyze(target_host)
        if dast_run.not_analysed:
            # No TLS connection was made, so nothing was tested — not "0 issues".
            analyses.append(("DAST", NOT_ANALYSED, dast_run.not_analysed))
        else:
            dast_result = dast_run
            c, h = _tally(dast_result.findings, lambda f: f.severity.value)
            total_critical += c
            total_high += h
            analyses.append(("DAST", COMPLETE, f"{len(dast_result.findings)} issues"))

    return ComprehensiveScan(
        decompile_result=decompile_result,
        runtime_result=runtime_result,
        runtime_score=runtime_score,
        sast_result=sast_result,
        supply_result=supply_result,
        dast_result=dast_result,
        total_critical=total_critical,
        total_high=total_high,
        analyses=analyses,
    )


def save_reports(scan: ComprehensiveScan, output: Path, app_name: str, platform: str) -> None:
    """Write every analysis result plus a combined summary as JSON into ``output``.

    Only the analyses that actually ran are written (plus the runtime result,
    which records its own "not analysed" reason); a combined
    ``{app_name}_summary.json`` records the tallies, runtime score (null when not
    analysed), which analyses completed, which did not and why, and the verdict.

    Args:
        scan: The scan result to serialize.
        output: Destination directory (assumed to exist).
        app_name: Prefixes each report filename.
        platform: Recorded in the combined summary.
    """
    if scan.decompile_result is not None:
        with open(output / f"{app_name}_decompile.json", "w", encoding="utf-8") as f:
            json.dump(scan.decompile_result.to_dict(), f, indent=2, default=str)

    if scan.sast_result:
        with open(output / f"{app_name}_sast.json", "w", encoding="utf-8") as f:
            json.dump(scan.sast_result.to_dict(), f, indent=2, default=str)

    with open(output / f"{app_name}_runtime.json", "w", encoding="utf-8") as f:
        json.dump(scan.runtime_result.to_dict(), f, indent=2, default=str)

    if scan.supply_result:
        with open(output / f"{app_name}_supply_chain.json", "w", encoding="utf-8") as f:
            json.dump(scan.supply_result.to_dict(), f, indent=2, default=str)

    if scan.dast_result:
        with open(output / f"{app_name}_dast.json", "w", encoding="utf-8") as f:
            json.dump(scan.dast_result.to_dict(), f, indent=2, default=str)

    combined = {
        "app_name": app_name,
        "platform": platform,
        "total_critical": scan.total_critical,
        "total_high": scan.total_high,
        "runtime_score": scan.runtime_score,
        "analyses_completed": scan.completed,
        "analyses_partial": {name: detail for name, detail in scan.partial},
        "analyses_not_analysed": {name: reason for name, reason in scan.not_analysed},
        "verdict": scan.verdict[1],
    }
    with open(output / f"{app_name}_summary.json", "w", encoding="utf-8") as f:
        json.dump(combined, f, indent=2)
