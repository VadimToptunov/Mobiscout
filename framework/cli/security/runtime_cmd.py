"""
Runtime Protection Analysis CLI Commands

Commands: runtime, protections
"""

from pathlib import Path
from typing import List, Optional, Tuple

import click
from rich.panel import Panel
from rich.table import Table

from framework.security.runtime_protection import ProtectionStatus, RuntimeProtectionAnalyzer
from framework.cli.rich_output import output_format, write_report
from framework.cli.security.base import (
    security,
    console,
    validate_path,
    create_progress_context,
    exit_with_severity,
)

# Evidence lines printed per protection; the JSON/HTML report has all of them.
_EVIDENCE_SHOWN = 5


def _print_evidence(protections: List[Tuple[str, ProtectionStatus]]) -> None:
    """Print the evidence each detected protection was scored from: a score is never shown alone."""
    detected = [(name, p) for name, p in protections if p.detected]
    if not detected:
        return
    console.print("\n[bold]Evidence:[/bold]")
    for name, protection in detected:
        console.print(f"  [cyan]{name}[/cyan]")
        for line in protection.evidence[:_EVIDENCE_SHOWN]:
            console.print(f"    • {line}", markup=False)
        hidden = len(protection.evidence) - _EVIDENCE_SHOWN
        if hidden > 0:
            console.print(f"    … {hidden} more in the -o report")


@security.command(name="runtime")
@click.argument("app_path", type=Path)
@click.option("--platform", "-p", type=click.Choice(["android", "ios"]), required=True)
@click.option("--output", "-o", type=Path, help="Output report path")
@output_format("json", "html")
def runtime(
    app_path: Path,
    platform: str,
    output: Optional[Path],
    format: str,
) -> None:
    """
    Analyze runtime protection mechanisms.

    Checks for root/jailbreak detection, anti-debugging, anti-tampering, etc.

    Example:
        mobiscout security runtime app.apk --platform android
        mobiscout security runtime app.ipa -p ios -o runtime_report.json
    """
    if not validate_path(app_path):
        raise SystemExit(1)

    console.print(
        Panel.fit(
            f"Runtime Protection Analysis\n\n" f"App: {app_path.name}\n" f"Platform: {platform.upper()}",
            style="bold red",
        )
    )

    analyzer = RuntimeProtectionAnalyzer()

    with create_progress_context() as progress:
        task = progress.add_task("Analyzing runtime protections...", total=None)
        result = analyzer.analyze(app_path, platform)
        progress.update(task, completed=True)

    console.print()
    console.print(Panel.fit("Runtime Protection Results", style="bold green"))

    protection_table = Table(title="Protection Mechanisms")
    protection_table.add_column("Protection", style="cyan")
    protection_table.add_column("Status", style="bold", justify="center")
    protection_table.add_column("Strength", justify="center")
    protection_table.add_column("Details", style="dim")

    protections = [
        ("Root/Jailbreak Detection", result.root_detection),
        ("Emulator Detection", result.emulator_detection),
        ("Debug Detection", result.debug_detection),
        ("Tamper Detection", result.tamper_detection),
        ("Hook Detection (Frida/Xposed)", result.hook_detection),
        ("SSL Pinning", result.ssl_pinning),
        ("Code Obfuscation", result.obfuscation),
    ]

    for name, protection in protections:
        if result.not_analysed:
            status = "[yellow]Not analysed[/yellow]"
            strength = "[dim]-[/dim]"
        elif protection.detected:
            status = "[green]Detected[/green]"
            strength_color = {"strong": "green", "medium": "yellow", "weak": "red"}.get(protection.strength, "white")
            strength = f"[{strength_color}]{protection.strength.upper()}[/{strength_color}]"
        else:
            status = "[red]Missing[/red]"
            strength = "[dim]-[/dim]"

        # Not truncated: "Not detected (weak hints: …)" is the point of the row.
        protection_table.add_row(name, status, strength, protection.details or "-")

    console.print(protection_table)

    if result.not_analysed:
        # Nothing was read, so there is no score and no verdict: "0% - WEAK" would be a claim
        # about code that was never analysed. The note is also the one recommendation.
        console.print(f"\n[bold]Protection Score:[/bold] [yellow]{result.not_analysed}[/yellow]")
        failed = True
    else:
        _print_evidence(protections)
        detected_count = sum(1 for _, p in protections if p.detected)
        score = (detected_count / len(protections)) * 100
        failed = score < 40

        if score >= 80:
            score_style = "green bold"
            verdict = "EXCELLENT"
        elif score >= 60:
            score_style = "yellow bold"
            verdict = "GOOD"
        elif score >= 40:
            score_style = "yellow"
            verdict = "MODERATE"
        else:
            score_style = "red bold"
            verdict = "WEAK"

        console.print(f"\n[bold]Protection Score:[/bold] [{score_style}]{score:.0f}% - {verdict}[/{score_style}]")

        if result.recommendations:
            console.print("\n[bold]Recommendations:[/bold]")
            for rec in result.recommendations[:5]:
                console.print(f"  [cyan]•[/cyan] {rec}")

        if result.bypass_methods:
            console.print(f"\n[bold red]Potential Bypass Methods ({len(result.bypass_methods)}):[/bold red]")
            for bypass in result.bypass_methods[:5]:
                console.print(f"  [red]•[/red] {bypass.method}: {bypass.description}")

    if output:
        write_report(
            result.to_dict(),
            output,
            format,
            {"html": lambda p: analyzer.export_html(result, p)},
        )
        console.print(f"\n[green]✓[/green] Report saved to {output}")

    # A weak protection score (<40%) fails as a single "high" on the shared severity ladder so
    # exit codes stay 0/1; a run that analysed nothing also exits 1 (like an empty `security sast`
    # scan) — never 0, which a CI step would read as "protected".
    exit_with_severity(0, 1 if failed else 0)


@security.command()
@click.argument("app_path", type=Path)
@click.option("--platform", "-p", type=click.Choice(["android", "ios"]), required=True)
def protections(app_path: Path, platform: str) -> None:
    """
    Quick check for runtime protections.

    Rapidly scans for common protection mechanisms.

    Example:
        mobiscout security protections app.apk -p android
        mobiscout security protections app.ipa -p ios
    """
    if not validate_path(app_path):
        raise SystemExit(1)

    console.print(Panel.fit(f"Quick Protection Check: {app_path.name}", style="bold cyan"))

    analyzer = RuntimeProtectionAnalyzer()

    with console.status("[cyan]Checking protections..."):
        result = analyzer.quick_check(app_path, platform)

    console.print()

    if result.not_analysed:
        # All flags are False because nothing was read — not because protections are missing.
        console.print(f"[yellow]{result.not_analysed}[/yellow]")
        raise SystemExit(1)

    checks = [
        ("Root/Jailbreak Detection", result.has_root_detection, "Prevents running on compromised devices"),
        ("Emulator Detection", result.has_emulator_detection, "Prevents analysis in emulators"),
        ("Debug Detection", result.has_debug_detection, "Detects attached debuggers"),
        ("Tamper Detection", result.has_tamper_detection, "Verifies app integrity"),
        ("SSL Pinning", result.has_ssl_pinning, "Prevents MITM attacks"),
        ("Code Obfuscation", result.has_obfuscation, "Makes reverse engineering harder"),
    ]

    for name, detected, description in checks:
        if detected:
            console.print(f"[green]✓[/green] {name}")
            console.print(f"  [dim]{description}[/dim]")
        else:
            console.print(f"[red]✗[/red] {name}")
            console.print(f"  [dim]{description}[/dim]")

    detected_count = sum(1 for _, d, _ in checks if d)
    console.print(f"\n[bold]Protection Coverage:[/bold] {detected_count}/{len(checks)}")

    if detected_count < len(checks) // 2:
        console.print("[red]Application lacks basic protections![/red]")
        raise SystemExit(1)

    raise SystemExit(0)
