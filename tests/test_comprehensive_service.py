"""The comprehensive security scan lives in a service layer so its orchestration
— which analyses run, severity tallying, runtime scoring, report saving, exit
code — is testable with stub analyzers instead of real app binaries."""

import json
from types import SimpleNamespace

import pytest

from framework.cli.security import comprehensive_service as svc
from framework.cli.security.comprehensive_service import run_comprehensive_scan, save_reports


def _sev(value):
    return SimpleNamespace(severity=SimpleNamespace(value=value))


def _protection(detected):
    return SimpleNamespace(detected=detected)


@pytest.fixture()
def stub_analyzers(monkeypatch, tmp_path):
    """Replace the five analyzer classes with deterministic stubs."""
    decompiled_dir = tmp_path / "decompiled"
    decompiled_dir.mkdir()

    decompile_result = SimpleNamespace(
        output_dir=str(decompiled_dir),
        security_findings=[1, 2, 3],
        not_analysed=[],
        nothing_read=False,
        to_dict=lambda: {"kind": "decompile"},
    )
    sast_result = SimpleNamespace(
        findings=[_sev("critical"), _sev("high"), _sev("low")],
        vulnerabilities=[1, 2],
        files_scanned=4,
        not_analysed={},
        to_dict=lambda: {"kind": "sast"},
    )
    runtime_result = SimpleNamespace(
        root_detection=_protection(True),
        emulator_detection=_protection(True),
        debug_detection=_protection(False),
        tamper_detection=_protection(False),
        hook_detection=_protection(False),
        ssl_pinning=_protection(False),
        obfuscation=_protection(False),
        not_analysed=None,
        to_dict=lambda: {"kind": "runtime"},
    )
    supply_result = SimpleNamespace(
        dependencies=["flask", "requests"],
        vulnerabilities=[SimpleNamespace(severity="critical"), SimpleNamespace(severity="high")],
        not_analysed=None,
        to_dict=lambda: {"kind": "supply"},
    )
    dast_result = SimpleNamespace(
        findings=[_sev("high")],
        not_analysed=None,
        to_dict=lambda: {"kind": "dast"},
    )

    monkeypatch.setattr(svc, "Decompiler", lambda: SimpleNamespace(decompile=lambda *a, **k: decompile_result))
    monkeypatch.setattr(svc, "SASTAnalyzer", lambda: SimpleNamespace(analyze=lambda p: sast_result))
    runtime_calls = []

    def _runtime_analyze(path, platform):
        runtime_calls.append(path)
        return runtime_result

    monkeypatch.setattr(svc, "RuntimeProtectionAnalyzer", lambda: SimpleNamespace(analyze=_runtime_analyze))
    monkeypatch.setattr(svc, "SupplyChainAnalyzer", lambda: SimpleNamespace(analyze=lambda p: supply_result))
    monkeypatch.setattr(svc, "DASTAnalyzer", lambda: SimpleNamespace(analyze=lambda h: dast_result))
    return SimpleNamespace(
        decompile=decompile_result,
        sast=sast_result,
        runtime=runtime_result,
        supply=supply_result,
        dast=dast_result,
        runtime_calls=runtime_calls,
    )


def test_full_scan_tallies_severities_and_scores_runtime(stub_analyzers, tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    steps = []
    scan = run_comprehensive_scan(
        tmp_path / "app.apk",
        "android",
        source_path=src,
        target_host="api.example.com",
        on_step=steps.append,
    )
    # SAST (1c/1h) + supply (1c/1h) + DAST (0c/1h) => 2 critical, 3 high.
    assert scan.total_critical == 2
    assert scan.total_high == 3
    # 2 of 7 protections detected.
    assert scan.runtime_score == pytest.approx(2 / 7 * 100)
    assert scan.exit_code == 2  # criticals present
    assert len(steps) == 5  # every step announced for the progress display
    assert [a[1] for a in scan.analyses] == [svc.COMPLETE] * 5
    assert stub_analyzers.runtime_calls == [src]  # runtime protections are read from the source


def test_scan_skips_optional_analyses_without_source_or_target(stub_analyzers, tmp_path):
    # No source_path and no target_host: supply chain and DAST are not analysed, each
    # with its reason; SAST still runs against the decompiled output. Only SAST
    # contributes (1c/1h).
    scan = run_comprehensive_scan(tmp_path / "app.apk", "android")
    assert scan.supply_result is None
    assert scan.dast_result is None
    rows = {name: (status, detail) for name, status, detail in scan.analyses}
    assert rows["Supply Chain"] == (svc.NOT_ANALYSED, "no --source-path given")
    assert rows["DAST"] == (svc.NOT_ANALYSED, "no --target-host given")
    assert rows["SAST"][0] == svc.COMPLETE
    assert stub_analyzers.runtime_calls == [tmp_path / "app.apk"]  # no source: the binary is passed on
    assert scan.total_critical == 1 and scan.total_high == 1
    assert scan.exit_code == 2


def test_exit_code_is_one_for_highs_only_and_zero_when_clean(stub_analyzers, tmp_path):
    scan = run_comprehensive_scan(tmp_path / "app.apk", "android")
    scan.total_critical = 0
    assert scan.exit_code == 1
    scan.total_high = 0
    assert scan.exit_code == 0


def test_save_reports_writes_only_the_analyses_that_ran(stub_analyzers, tmp_path):
    out = tmp_path / "reports"
    out.mkdir()
    scan = run_comprehensive_scan(tmp_path / "app.apk", "android")  # no supply/dast
    save_reports(scan, out, "MyApp", "android")

    assert (out / "MyApp_decompile.json").exists()
    assert (out / "MyApp_sast.json").exists()
    assert (out / "MyApp_runtime.json").exists()
    assert not (out / "MyApp_supply_chain.json").exists()
    assert not (out / "MyApp_dast.json").exists()

    summary = json.loads((out / "MyApp_summary.json").read_text(encoding="utf-8"))
    assert summary["app_name"] == "MyApp"
    assert "Supply Chain" not in summary["analyses_completed"]
    assert "SAST" in summary["analyses_completed"]
    assert summary["analyses_not_analysed"] == {
        "Supply Chain": "no --source-path given",
        "DAST": "no --target-host given",
    }
    assert "Not analysed: Supply Chain, DAST" in summary["verdict"]


# --------------------------------------------------------------- not analysed (#645 follow-up)
#
# A check that did not run used to be reported as run: an APK's runtime row read
# "Complete, Score: 0%" and drove "MODERATE RISK - Missing runtime protections", a verdict
# about code that was never read. Now it is "Not analysed" with its reason, has no score,
# and the verdict comes only from what ran.


def _runtime_not_analysed(stub_analyzers):
    stub_analyzers.runtime.not_analysed = "Not analysed: app.apk is an app binary"


def test_runtime_not_analysed_is_reported_and_kept_out_of_score_and_verdict(stub_analyzers, tmp_path):
    _runtime_not_analysed(stub_analyzers)
    stub_analyzers.sast.findings = []  # SAST ran and found nothing
    scan = run_comprehensive_scan(tmp_path / "app.apk", "android")

    status, reason = {n: (s, d) for n, s, d in scan.analyses}["Runtime Protection"]
    assert status == svc.NOT_ANALYSED
    assert "app.apk is an app binary" in reason and "--source-path" in reason
    assert scan.runtime_score is None
    level, text = scan.verdict
    assert level == "partial"  # not "moderate": missing protections were never observed
    assert "MODERATE" not in text and "reasonable security posture" not in text
    assert "Based on: SAST." in text
    assert "Not analysed: Runtime Protection, Supply Chain, DAST." in text
    assert scan.exit_code == 0  # SAST ran clean

    out = tmp_path / "reports"
    out.mkdir()
    save_reports(scan, out, "App", "android")
    summary = json.loads((out / "App_summary.json").read_text(encoding="utf-8"))
    assert summary["runtime_score"] is None
    assert "Runtime Protection" in summary["analyses_not_analysed"]
    assert "Runtime Protection" not in summary["analyses_completed"]


def test_an_all_not_analysed_run_gives_no_verdict_and_fails(stub_analyzers, tmp_path):
    _runtime_not_analysed(stub_analyzers)
    stub_analyzers.sast.files_scanned = 0  # the decompiled output held nothing SAST can read
    scan = run_comprehensive_scan(tmp_path / "app.apk", "android")

    assert scan.verdict_basis == []
    assert [name for name, _ in scan.not_analysed] == ["SAST", "Runtime Protection", "Supply Chain", "DAST"]
    assert dict(scan.not_analysed)["SAST"].startswith("no analyzable source files in ")
    assert scan.sast_result is None and scan.total_critical == scan.total_high == 0
    level, text = scan.verdict
    assert level == "none"
    assert text.startswith("No risk verdict: none of SAST, Runtime Protection, Supply Chain, DAST ran")
    assert scan.exit_code == 1  # nothing checked is not a pass


def test_supply_chain_without_dependencies_is_not_analysed(stub_analyzers, tmp_path):
    stub_analyzers.supply.dependencies = []
    stub_analyzers.supply.not_analysed = "no dependency manifest it can read in src (reads ...)"
    src = tmp_path / "src"
    src.mkdir()
    scan = run_comprehensive_scan(tmp_path / "app.apk", "android", source_path=src)
    status, reason = {n: (s, d) for n, s, d in scan.analyses}["Supply Chain"]
    assert status == svc.NOT_ANALYSED and reason.startswith("no dependency manifest")
    assert scan.supply_result is None
    assert scan.total_critical == 1 and scan.total_high == 1  # SAST only; the supply stub's findings are not counted


def test_reasonable_posture_only_when_every_analysis_ran(stub_analyzers, tmp_path):
    for name in ("root_detection", "emulator_detection", "debug_detection", "tamper_detection"):
        setattr(stub_analyzers.runtime, name, _protection(True))  # 4/7 -> 57%
    stub_analyzers.sast.findings = []
    stub_analyzers.supply.vulnerabilities = []
    src = tmp_path / "src"
    src.mkdir()

    partial = run_comprehensive_scan(tmp_path / "app.apk", "android", source_path=src)  # no DAST host
    assert partial.verdict[0] == "partial"
    assert "reasonable security posture" not in partial.verdict[1]

    full = run_comprehensive_scan(tmp_path / "app.apk", "android", source_path=src, target_host="api.example.com")
    assert full.total_high == 1 and full.verdict[0] == "ok"  # the stub DAST high
    assert full.verdict[1].startswith("Application has reasonable security posture.")


def test_sast_row_is_partial_when_source_of_a_language_it_has_no_rules_for_was_left_unread(stub_analyzers, tmp_path):
    for name in ("root_detection", "emulator_detection", "debug_detection", "tamper_detection"):
        setattr(stub_analyzers.runtime, name, _protection(True))  # 4/7 -> 57%
    stub_analyzers.sast.findings = []
    stub_analyzers.sast.not_analysed = {".dart": 195}
    stub_analyzers.supply.vulnerabilities = []
    stub_analyzers.dast.findings = []
    src = tmp_path / "src"
    src.mkdir()

    scan = run_comprehensive_scan(tmp_path / "app.apk", "android", source_path=src, target_host="api.example.com")
    rows = {name: (status, detail) for name, status, detail in scan.analyses}
    assert rows["SAST"] == (svc.PARTIAL, "0 vulnerabilities in the files read; not analysed: 195 .dart files (Dart)")
    level, text = scan.verdict
    assert level == "partial" and "reasonable security posture" not in text
    assert "Based on: SAST," in text and "Partly analysed: SAST." in text
    assert scan.exit_code == 0


def test_decompile_row_is_partial_when_part_of_the_binary_was_not_read(stub_analyzers, tmp_path):
    # An APK whose manifest could not be read but whose code was: not "Complete", and the
    # gap's own "… Not Analysed" finding is not counted as an issue.
    stub_analyzers.decompile.not_analysed = ["AndroidManifest.xml is binary AXML; install apktool to decode it"]
    stub_analyzers.decompile.security_findings = [
        SimpleNamespace(title="Manifest Not Analysed"),
        SimpleNamespace(title="Missing Protection: Root Detection"),
    ]
    out = tmp_path / "reports"
    out.mkdir()
    scan = run_comprehensive_scan(tmp_path / "app.apk", "android")
    save_reports(scan, out, "MyApp", "android")

    status, detail = {name: (status, detail) for name, status, detail in scan.analyses}["Binary Decompilation"]
    assert status == svc.PARTIAL
    assert (
        detail
        == "1 issues in the parts read; not analysed: AndroidManifest.xml is binary AXML; install apktool to decode it"
    )
    summary = json.loads((out / "MyApp_summary.json").read_text(encoding="utf-8"))
    assert "Binary Decompilation" in summary["analyses_partial"]
    assert "Binary Decompilation" not in summary["analyses_completed"]


def test_unreachable_dast_is_not_analysed_and_not_in_the_verdict(stub_analyzers, tmp_path):
    stub_analyzers.dast.not_analysed = "no TLS connection to api.example.com:443 (refused) — nothing was tested"
    scan = run_comprehensive_scan(tmp_path / "app.apk", "android", target_host="api.example.com")
    assert scan.dast_result is None
    assert dict(scan.not_analysed)["DAST"].startswith("no TLS connection to api.example.com:443")
    assert "DAST" not in scan.verdict_basis
    assert scan.total_high == 1  # SAST's only; the DAST stub's high was never tested


# ------------------------------------------------------------------ source directory as APP_PATH
#
# A source directory given as APP_PATH crashed the scan with "ValueError: Unsupported binary
# type: " from the decompiler; only an APK plus -s <source> worked.


def test_source_directory_app_path_runs_the_source_analyses_without_decompiling(stub_analyzers, monkeypatch, tmp_path):
    def _no_binary(*args, **kwargs):
        raise AssertionError("a source directory must not be decompiled")

    monkeypatch.setattr(svc, "Decompiler", lambda: SimpleNamespace(decompile=_no_binary))
    sast_paths, supply_paths = [], []
    monkeypatch.setattr(
        svc, "SASTAnalyzer", lambda: SimpleNamespace(analyze=lambda p: sast_paths.append(p) or stub_analyzers.sast)
    )
    monkeypatch.setattr(
        svc,
        "SupplyChainAnalyzer",
        lambda: SimpleNamespace(analyze=lambda p: supply_paths.append(p) or stub_analyzers.supply),
    )
    src = tmp_path / "MyApp"
    src.mkdir()
    steps = []

    scan = run_comprehensive_scan(src, "android", on_step=steps.append)

    rows = {name: (status, detail) for name, status, detail in scan.analyses}
    assert rows["Binary Decompilation"] == (svc.NOT_ANALYSED, "no binary given (MyApp is a source directory)")
    assert scan.decompile_result is None
    assert sast_paths == [src] and supply_paths == [src] and stub_analyzers.runtime_calls == [src]
    assert rows["SAST"] == (svc.COMPLETE, "3 vulnerabilities")  # the source itself, not "in the decompiled output"
    assert rows["Supply Chain"][0] == svc.COMPLETE
    assert len(steps) == 5
    assert scan.total_critical == 2 and scan.exit_code == 2  # SAST + supply chain criticals
    assert "Not analysed: Binary Decompilation, DAST." in scan.verdict[1]

    out = tmp_path / "reports"
    out.mkdir()
    save_reports(scan, out, "MyApp", "android")
    assert not (out / "MyApp_decompile.json").exists()
    summary = json.loads((out / "MyApp_summary.json").read_text(encoding="utf-8"))
    assert summary["analyses_not_analysed"]["Binary Decompilation"].startswith("no binary given")


def test_source_directory_without_findings_is_never_a_clean_posture(stub_analyzers, tmp_path):
    for name in ("root_detection", "emulator_detection", "debug_detection", "tamper_detection"):
        setattr(stub_analyzers.runtime, name, _protection(True))  # 4/7 -> 57%
    stub_analyzers.sast.findings = []
    stub_analyzers.supply.vulnerabilities = []
    stub_analyzers.dast.findings = []
    src = tmp_path / "src"
    src.mkdir()

    scan = run_comprehensive_scan(src, "android", target_host="api.example.com")
    level, text = scan.verdict
    assert level == "partial" and "reasonable security posture" not in text  # no binary was checked
    assert "Not analysed: Binary Decompilation." in text


@pytest.mark.parametrize(
    "name, is_dir, expected",
    [
        ("app.apk", False, None),
        ("App.IPA", False, None),
        ("src", True, None),
        (
            "notes.txt",
            False,
            "notes.txt is not a supported input: give an .apk, an .ipa, or the app's source directory",
        ),
        ("app", False, "app is not a supported input: give an .apk, an .ipa, or the app's source directory"),
        (
            "My.app",
            True,
            "My.app is an .app bundle, not source: package it as an .ipa (Payload/My.app) "
            "or pass the app's source directory",
        ),
    ],
)
def test_unsupported_app_path(tmp_path, name, is_dir, expected):
    path = tmp_path / name
    path.mkdir() if is_dir else path.write_bytes(b"x")
    assert svc.unsupported_app_path(path) == expected


def test_unsupported_app_path_is_refused_before_any_analysis(stub_analyzers, tmp_path):
    notes = tmp_path / "notes.txt"
    notes.write_text("x", encoding="utf-8")
    with pytest.raises(ValueError, match="notes.txt is not a supported input"):
        run_comprehensive_scan(notes, "android")
