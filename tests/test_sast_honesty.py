"""SAST must never report a clean pass for something it did not analyze.

Pins four regressions:

- an ancestor folder whose name merely CONTAINS an excluded word (``/builds/`` on every
  GitLab CI job, ``rebuild-2026/``, ``redistributable/``) excluded every file, and an empty
  scan printed "No vulnerabilities found!" with exit 0;
- an .apk/.ipa was read as one text file, nothing was analyzed, and the run passed;
- ``language`` / ``enable_taint`` / ``enable_crypto`` were accepted and ignored;
- the crypto rules flagged every ``forKey: "..."`` (UserDefaults / NSCoder / KVC) as a
  CRITICAL hardcoded key, and missed CommonCrypto's weak primitives.
"""

import zipfile

import pytest
from click.testing import CliRunner

from framework.cli.security import security
from framework.security.sast.analyzer import SASTAnalyzer
from framework.security.sast.crypto import CryptoAnalyzer

_VULN_JAVA = (
    "import java.security.MessageDigest;\n"
    'class A { void f() { MessageDigest.getInstance("MD5"); String password = "hunter2hunter2"; } }\n'
)


@pytest.fixture()
def runner(monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    return CliRunner()


def _write(path, content=_VULN_JAVA):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


@pytest.mark.parametrize("ancestor", ["builds", "rebuild-2026", "redistributable", ".github"])
def test_ancestor_folder_name_containing_an_excluded_word_is_still_scanned(tmp_path, ancestor):
    project = tmp_path / ancestor / "MyApp"
    _write(project / "src" / "A.java")
    result = SASTAnalyzer().analyze(project)
    assert result.files_scanned == 1
    assert result.findings


def test_excluded_folders_are_matched_as_whole_path_components(tmp_path):
    _write(tmp_path / "src" / "A.java")
    _write(tmp_path / "build" / "Gen.java")
    _write(tmp_path / "node_modules" / "lib" / "x.js", 'var key = "aaaaaaaaaaaa";\n')
    _write(tmp_path / ".git" / "hooks" / "h.py", "import os\nos.system(input())\n")
    result = SASTAnalyzer().analyze(tmp_path)
    assert result.files_scanned == 1
    assert {f.file_path for f in result.findings} == {str(tmp_path / "src" / "A.java")}


@pytest.mark.parametrize(
    "dep",
    [
        ".venv/lib/python3.12/site-packages/pkg/m.py",
        "env/lib/python3/dist-packages/pkg/m.py",
        ".build/checkouts/Dep/Sources/x.py",
        "cmake-build-debug/c.py",
        "ios/Pods/Lib/l.py",
        "DerivedData/App/gen.py",
    ],
)
def test_dependency_and_build_folders_stay_excluded_by_default(tmp_path, dep):
    _write(tmp_path / "src" / "a.py", "import hashlib\nhashlib.md5(b'x')\n")
    _write(tmp_path / dep, "import hashlib\nhashlib.md5(b'x')\n")
    result = SASTAnalyzer().analyze(tmp_path)
    assert result.files_scanned == 1
    assert {f.file_path for f in result.findings} == {str(tmp_path / "src" / "a.py")}


def test_empty_scan_is_not_reported_as_a_clean_pass(runner, tmp_path):
    (tmp_path / "README.md").write_text("nothing to analyze\n", encoding="utf-8")
    result = runner.invoke(security, ["sast", str(tmp_path)])
    assert result.exit_code == 1
    assert "No vulnerabilities found" not in result.output
    assert "No analyzable source files" in result.output


def test_empty_taint_scan_is_not_reported_as_a_clean_pass(runner, tmp_path):
    (tmp_path / "README.md").write_text("nothing to analyze\n", encoding="utf-8")
    result = runner.invoke(security, ["taint", str(tmp_path)])
    assert result.exit_code == 1
    assert "No taint flow vulnerabilities found" not in result.output
    assert "No analyzable source files" in result.output


@pytest.mark.parametrize("name", ["app.apk", "app.ipa", "app.aab"])
def test_sast_refuses_an_app_binary(runner, tmp_path, name):
    archive = tmp_path / name
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("classes.dex", b"dex\n035\x00" + _VULN_JAVA.encode())
    with pytest.raises(ValueError, match="security comprehensive"):
        SASTAnalyzer().analyze(archive)
    result = runner.invoke(security, ["sast", str(archive)])
    assert result.exit_code == 1
    assert "No vulnerabilities found" not in result.output
    assert "security comprehensive" in result.output


def test_language_selects_which_files_are_scanned(tmp_path):
    _write(tmp_path / "A.java")
    _write(tmp_path / "b.py", "import hashlib\nhashlib.md5(b'x')\n")
    java = SASTAnalyzer().analyze(tmp_path, language="java")
    python = SASTAnalyzer().analyze(tmp_path, language="python")
    assert java.files_scanned == 1 and python.files_scanned == 1
    assert {f.file_path for f in java.findings} == {str(tmp_path / "A.java")}
    assert {f.file_path for f in python.findings} == {str(tmp_path / "b.py")}
    # A single file in another language is not scanned (and is reported as such).
    assert SASTAnalyzer().analyze(tmp_path / "A.java", language="python").files_scanned == 0
    with pytest.raises(ValueError):
        SASTAnalyzer().analyze(tmp_path, language="cobol")


def test_crypto_flag_gates_the_crypto_analyzer(tmp_path):
    _write(tmp_path / "A.java")
    on = {f.vulnerability_type.value for f in SASTAnalyzer().analyze(tmp_path).findings}
    off = {f.vulnerability_type.value for f in SASTAnalyzer().analyze(tmp_path, enable_crypto=False).findings}
    assert {"weak_cryptography", "hardcoded_key"} <= on
    assert not off & {"weak_cryptography", "hardcoded_key"}
    single = SASTAnalyzer().analyze(tmp_path / "A.java", enable_crypto=False)
    assert not {f.vulnerability_type.value for f in single.findings} & {"weak_cryptography", "hardcoded_key"}


def test_taint_flag_gates_the_taint_analyzer(tmp_path):
    _write(tmp_path / "app.py", "import os\ncmd = input('run: ')\nos.system(cmd)\n")
    assert any(f.taint_flow for f in SASTAnalyzer().analyze(tmp_path).findings)
    assert not any(f.taint_flow for f in SASTAnalyzer().analyze(tmp_path, enable_taint=False).findings)
    assert not any(f.taint_flow for f in SASTAnalyzer().analyze(tmp_path / "app.py", enable_taint=False).findings)


@pytest.mark.parametrize(
    "line",
    [
        'UserDefaults.standard.set(token, forKey: "authToken")',
        'let name = coder.decodeObject(forKey: "username") as? String',
        '[defaults setObject:token forKey:@"authToken"];',
    ],
)
def test_forkey_argument_labels_are_not_hardcoded_keys(tmp_path, line):
    path = _write(tmp_path / "A.swift", line + "\n")
    assert not [f for f in CryptoAnalyzer().analyze(path) if f.vulnerability_type.value == "hardcoded_key"]


def test_real_hardcoded_keys_are_still_flagged(tmp_path):
    # (a bare `key` holding a word, `key = "encoding"`, is a key NAME: see test_hardcoded_key_precision.py)
    path = _write(tmp_path / "A.swift", 'let aesKey = "0123456789abcdef0123"\nlet key = "q7Rw2xZ9pL4mK8vT"\n')
    keys = [f for f in CryptoAnalyzer().analyze(path) if f.vulnerability_type.value == "hardcoded_key"]
    assert [f.line_number for f in keys] == [1, 2]


@pytest.mark.parametrize(
    "line, algo",
    [
        ("CC_MD5(ptr, CC_LONG(data.count), &digest)", "CC_MD5"),
        ("CC_SHA1(ptr, CC_LONG(data.count), &digest)", "CC_SHA1"),
        (
            "CCCrypt(op, CCAlgorithm(kCCAlgorithmDES), CCOptions(kCCOptionPKCS7Padding), k, 8, iv, i, n, o, m, &mv)",
            "kCCAlgorithmDES",
        ),
        (
            "CCCrypt(op, CCAlgorithm(kCCAlgorithmAES), CCOptions(kCCOptionECBMode), k, 16, nil, i, n, o, m, &mv)",
            "kCCOptionECBMode",
        ),
        ("let alg = CCAlgorithm(kCCAlgorithm3DES)", "kCCAlgorithm3DES"),
        ("let alg = CCAlgorithm(kCCAlgorithmRC4)", "kCCAlgorithmRC4"),
        ("CC_MD5_Update(&ctx, ptr, len)", "CC_MD5"),
    ],
)
def test_commoncrypto_weak_primitives_are_detected(tmp_path, line, algo):
    path = _write(tmp_path / "A.swift", line + "\n")
    titles = [f.title for f in CryptoAnalyzer().analyze(path)]
    assert f"Weak cryptographic algorithm: {algo}" in titles


def test_commoncrypto_strong_primitives_are_not_flagged(tmp_path):
    path = _write(tmp_path / "A.swift", "CC_SHA256(ptr, CC_LONG(data.count), &digest)\n")
    assert CryptoAnalyzer().analyze(path) == []


_DEBUGGABLE_MANIFEST = (
    '<manifest xmlns:android="http://schemas.android.com/apk/res/android" package="com.example">\n'
    '  <application android:debuggable="true" android:usesCleartextTraffic="true">\n'
    '    <activity android:name=".Main" android:exported="true"/>\n'
    "  </application>\n"
    "</manifest>\n"
)


@pytest.mark.parametrize("language", ["java", "kotlin"])
def test_language_filter_keeps_the_android_manifest_checks(runner, tmp_path, language):
    _write(tmp_path / "app" / "src" / "main" / "AndroidManifest.xml", _DEBUGGABLE_MANIFEST)
    _write(tmp_path / "app" / "src" / "main" / "Main.kt", "class Main\n")
    every = SASTAnalyzer().analyze(tmp_path)
    filtered = SASTAnalyzer().analyze(tmp_path, language=language)
    manifest = str(tmp_path / "app" / "src" / "main" / "AndroidManifest.xml")
    assert {f.title for f in every.findings if f.file_path == manifest}
    assert {f.title for f in filtered.findings if f.file_path == manifest} == {
        f.title for f in every.findings if f.file_path == manifest
    }
    result = runner.invoke(security, ["sast", str(tmp_path), "-l", language])
    assert result.exit_code != 0
    assert "No vulnerabilities found" not in result.output


def test_swift_filter_keeps_info_plist_and_objc_files(tmp_path):
    _write(tmp_path / "App" / "Info.plist", "<plist><dict></dict></plist>\n")
    _write(tmp_path / "App" / "Legacy.m", "CC_MD5(ptr, len, digest);\n")
    _write(tmp_path / "App" / "App.swift", "let x = 1\n")
    _write(tmp_path / "tool.py", "x = 1\n")
    assert SASTAnalyzer().analyze(tmp_path, language="swift").files_scanned == 3
