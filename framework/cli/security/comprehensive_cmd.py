"""
Comprehensive Security Analysis CLI Command

Command: comprehensive - runs all security analyses in one scan
"""

from pathlib import Path
from typing import Optional

import click
from rich.panel import Panel
from rich.table import Table

from framework.cli.security.comprehensive_service import (
    COMPLETE,
    run_comprehensive_scan,
    save_reports,
    unsupported_app_path,
)
from framework.cli.security.base import (
    security,
    console,
    validate_path,
    create_progress_context,
)


@security.command(name="comprehensive")
@click.argument("app_path", type=Path)
@click.option("--platform", "-p", type=click.Choice(["android", "ios"]), required=True)
@click.option("--app-name", "-n", required=True, help="Application name")
@click.option("--source-path", "-s", type=Path, help="Source code path for SAST")
@click.option("--output", "-o", type=Path, help="Output directory for all reports")
@click.option("--target-host", "-t", type=str, help="Target host for DAST")
def comprehensive(
    app_path: Path,
    platform: str,
    app_name: str,
    source_path: Optional[Path],
    output: Optional[Path],
    target_host: Optional[str],
) -> None:
    """
    Run ALL security analyses in one comprehensive scan.

    Combines SAST, DAST, decompilation, supply chain, and runtime analysis.
    APP_PATH is an .apk/.ipa, or the app's source directory (no decompilation then).

    Example:
        mobiscout security comprehensive app.apk -p android -n MyApp -o ./reports
        mobiscout security comprehensive app.apk -p android -n MyApp -s ./src -t api.example.com
        mobiscout security comprehensive ./MyApp -p android -n MyApp -o ./reports
    """
    if not validate_path(app_path):
        raise SystemExit(1)
    problem = unsupported_app_path(app_path)
    if problem:
        console.print(f"[red]✗[/red] {problem}")
        raise SystemExit(1)
    source_dir_given = app_path.is_dir()

    console.print(
        Panel.fit(
            "COMPREHENSIVE SECURITY ANALYSIS\n\n"
            f"App: {app_name}\n"
            f"Platform: {platform.upper()}\n"
            f"Binary: {'none (source directory)' if source_dir_given else app_path.name}\n"
            f"Source: {source_path or (app_path if source_dir_given else 'N/A')}\n"
            f"DAST Target: {target_host or 'N/A'}",
            style="bold red",
        )
    )

    if output:
        output.mkdir(parents=True, exist_ok=True)

    # Run the five analyses in the service, surfacing each step as a progress spinner.
    with create_progress_context() as progress:

        def _on_step(label: str) -> None:
            progress.add_task(label, total=None)

        scan = run_comprehensive_scan(
            app_path,
            platform,
            source_path=source_path,
            target_host=target_host,
            on_step=_on_step,
        )

    # Summary
    console.print()
    console.print(Panel.fit("COMPREHENSIVE ANALYSIS SUMMARY", style="bold green"))

    summary_table = Table()
    summary_table.add_column("Analysis", style="cyan")
    summary_table.add_column("Status", style="bold")
    summary_table.add_column("Result")

    for name, status, detail in scan.analyses:
        status_style = "green" if status == COMPLETE else "yellow"
        summary_table.add_row(name, f"[{status_style}]{status}[/{status_style}]", detail)

    console.print(summary_table)

    # Totals and the verdict come only from the analyses that ran; the table gives each
    # not-analysed row its reason, so nothing reads as clean (or as risky) without being checked.
    console.print(f"\n[bold]Total Critical Issues:[/bold] [red]{scan.total_critical}[/red]")
    console.print(f"[bold]Total High Issues:[/bold] [yellow]{scan.total_high}[/yellow]")

    level, text = scan.verdict
    style = {"critical": "red bold", "high": "yellow bold", "moderate": "yellow", "ok": "green"}.get(level, "bold")
    console.print(f"\n[{style}]{text}[/{style}]")

    # Save all reports
    if output:
        save_reports(scan, output, app_name, platform)
        console.print(f"\n[green]✓[/green] All reports saved to {output}/")

    raise SystemExit(scan.exit_code)
