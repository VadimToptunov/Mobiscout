"""The code rules report only what they are about (design C6, plan Ф-9 part B).

- A rule applies to its own language: the Python ``compile(``/``exec(``/``eval(``/``assert`` rules
  used to fire as CRITICAL on Kotlin ``Pattern.compile(`` and JS ``regex.exec(``.
- The TLS rules fire on an override that accepts everything, not on naming a TrustManager type
  (``TrustManagerFactory`` is how correct pinning code is written).
- A Google API key (``AIza...``) is low: it ships in apps by design, restrictions protect it.
- A preference-key constant (``PASSWORD_KEY = "user_password_pref"``) is low, "possible".
- Non-Python taint is a line heuristic: at most low, "possible".
- SARIF ``security-severity`` comes from our severity scale, not 7.0 for everything.
"""

import json
import string
import textwrap
from pathlib import Path

from framework.security.advanced.base import RiskLevel
from framework.security.advanced.secrets import HardcodedSecretsScanner
from framework.security.sast.analyzer import SASTAnalyzer
from framework.security.sast.base import Severity, SASTFinding, VulnerabilityType


def _write(tmp_path, name, code):
    path = tmp_path / name
    path.write_text(textwrap.dedent(code), encoding="utf-8")
    return path


def _sast(path):
    return SASTAnalyzer().analyze_file(path)


# --------------------------------------------------------------------------- language scoping


def test_kotlin_pattern_compile_is_not_python_compile(tmp_path):
    src = _write(
        tmp_path,
        "Validators.kt",
        """
        import java.util.regex.Pattern

        object Validators {
            private val EMAIL = Pattern.compile("^[^@]+@[^@]+$")
            fun ok(s: String) = EMAIL.matcher(s).matches()
            val help = "Type the amount and assert the total is shown"
        }
        """,
    )
    assert _sast(src) == []


def test_js_regex_exec_is_not_python_exec(tmp_path):
    src = _write(tmp_path, "parse.js", "const m = /id=(\\d+)/.exec(url);\nconst r = regex.exec(input);\n")
    assert _sast(src) == []


def test_python_builtins_still_flagged_but_not_methods(tmp_path):
    src = _write(
        tmp_path,
        "app.py",
        """
        import ast, re
        p = re.compile("x")
        v = ast.literal_eval(s)
        r = eval(s)
        exec(s)
        """,
    )
    titles = [(f.line_number, f.title, f.severity) for f in _sast(src) if f.title.startswith("Insecure API")]
    assert titles == [
        (5, "Insecure API usage: eval", Severity.CRITICAL),
        (6, "Insecure API usage: exec", Severity.CRITICAL),
    ]


def test_batched_directory_scan_scopes_rules_like_per_file(tmp_path):
    _write(tmp_path, "A.kt", 'val p = Pattern.compile("a")\n')
    _write(tmp_path, "b.py", "eval(x)\n")
    findings = SASTAnalyzer().analyze_directory(tmp_path)
    assert [(Path(f.file_path).name, f.title) for f in findings] == [("b.py", "Insecure API usage: eval")]


# --------------------------------------------------------------------------- TLS: only trust-all


def test_trust_manager_factory_pinning_is_not_a_finding(tmp_path):
    src = _write(
        tmp_path,
        "Pinning.kt",
        """
        import javax.net.ssl.HostnameVerifier
        import javax.net.ssl.TrustManagerFactory
        import javax.net.ssl.X509TrustManager

        class Pinning(private val keyStore: KeyStore) {
            fun trustManager(): X509TrustManager {
                val tmf = TrustManagerFactory.getInstance(TrustManagerFactory.getDefaultAlgorithm())
                tmf.init(keyStore)
                return tmf.trustManagers.first { it is X509TrustManager } as X509TrustManager
            }
            val verifier = HostnameVerifier { hostname, _ -> hostname == "api.example.com" }
        }
        """,
    )
    assert _sast(src) == []


def test_delegating_check_server_trusted_is_not_a_finding(tmp_path):
    src = _write(
        tmp_path,
        "Strict.java",
        """
        class Strict implements X509TrustManager {
            public void checkServerTrusted(X509Certificate[] chain, String authType) throws CertificateException {
                delegate.checkServerTrusted(chain, authType);
            }
        }
        """,
    )
    assert _sast(src) == []


def test_trust_all_x509_trust_manager_is_one_high(tmp_path):
    src = _write(
        tmp_path,
        "TrustAll.kt",
        """
        val trustAll = object : X509TrustManager {
            override fun checkClientTrusted(chain: Array<out X509Certificate>?, authType: String?) {}
            override fun checkServerTrusted(chain: Array<out X509Certificate>?, authType: String?) {}
            override fun getAcceptedIssuers(): Array<X509Certificate> = arrayOf()
        }
        """,
    )
    findings = _sast(src)
    assert [(f.line_number, f.severity, f.vulnerability_type, f.cwe_id) for f in findings] == [
        (4, Severity.HIGH, VulnerabilityType.IMPROPER_CERT_VALIDATION, "CWE-295")
    ]


def test_accept_all_hostname_verifiers_are_flagged(tmp_path):
    src = _write(
        tmp_path,
        "Http.java",
        """
        class Http {
            public boolean verify(String hostname, SSLSession session) {
                return true;
            }
            void a() { builder.hostnameVerifier((hostname, session) -> true); }
            void b() { conn.setHostnameVerifier(SSLSocketFactory.ALLOW_ALL_HOSTNAME_VERIFIER); }
        }
        """,
    )
    lines = sorted(
        {f.line_number for f in _sast(src) if f.vulnerability_type == VulnerabilityType.IMPROPER_CERT_VALIDATION}
    )
    assert lines == [3, 6, 7]


# --------------------------------------------------------------------------- secrets


def _google_key():
    # Built at runtime so no key-shaped literal sits in the repo.
    return "AIza" + "Sy" + string.ascii_letters[:33]


def test_google_api_key_is_one_low_with_restrictions_advice(tmp_path):
    # google-services.json shape: one AIza key (the old duplicate "Google Maps API Key" spec made it two).
    _write(tmp_path, "google-services.json", json.dumps({"api_key": [{"current_key": _google_key()}]}, indent=2))
    findings = HardcodedSecretsScanner().scan_directory(tmp_path)
    assert [f.risk_level for f in findings] == [RiskLevel.LOW]
    assert "restrict" in findings[0].remediation.lower()
    assert "designed to ship inside apps" in findings[0].description


def test_preference_key_constant_is_low_possible_in_both_scanners(tmp_path):
    src = _write(
        tmp_path,
        "Prefs.kt",
        """
        object Prefs {
            private const val PASSWORD_KEY = "user_password_pref"
            private const val PREF_PASSWORD = "saved_password_pref"
        }
        """,
    )
    keys = [f for f in _sast(src) if f.vulnerability_type == VulnerabilityType.HARDCODED_KEY]
    assert keys and all(f.severity == Severity.LOW and f.metadata == {"confidence": "possible"} for f in keys)

    secrets = HardcodedSecretsScanner().scan_directory(tmp_path)
    assert secrets and all(s.risk_level == RiskLevel.LOW and s.metadata == {"confidence": "possible"} for s in secrets)


def test_real_key_material_keeps_its_severity(tmp_path):
    src = _write(tmp_path, "Crypto.kt", 'private const val AES_KEY = "k8Hq2Lx9Vt3Rz7Wp"\n')
    keys = [f for f in _sast(src) if f.vulnerability_type == VulnerabilityType.HARDCODED_KEY]
    assert [f.severity for f in keys] == [Severity.CRITICAL]

    _write(tmp_path, "Login.kt", 'val password = "Xk9#mP2$vLq7"\n')
    secrets = HardcodedSecretsScanner().scan_directory(tmp_path)
    assert [s.risk_level for s in secrets] == [RiskLevel.HIGH]


# --------------------------------------------------------------------------- taint


def test_non_python_taint_is_low_possible(tmp_path):
    src = _write(
        tmp_path,
        "Login.kt",
        """
        fun login() {
            val name = editText.getText().toString()
            Log.d("login", name)
        }
        """,
    )
    taint = [f for f in _sast(src) if f.taint_flow is not None]
    assert taint, "fixture should produce a heuristic flow"
    assert all(f.severity == Severity.LOW and f.metadata == {"confidence": "possible"} for f in taint)
    assert all(f.title.startswith("Possible tainted") for f in taint)


def test_python_taint_keeps_its_severity(tmp_path):
    src = _write(tmp_path, "app.py", "import os\nuser = input()\nos.system(user)\n")
    taint = [f for f in _sast(src) if f.taint_flow is not None]
    assert [f.severity for f in taint] == [Severity.HIGH]
    assert taint[0].metadata == {}


# --------------------------------------------------------------------------- SARIF


def _finding(vtype, severity):
    return SASTFinding(
        vulnerability_type=vtype,
        severity=severity,
        title=vtype.value,
        description="d",
        file_path="app/Main.kt",
        line_number=1,
    )


def test_sarif_security_severity_follows_our_scale(tmp_path):
    findings = [
        _finding(VulnerabilityType.HARDCODED_KEY, Severity.CRITICAL),
        _finding(VulnerabilityType.HARDCODED_KEY, Severity.LOW),
        _finding(VulnerabilityType.IMPROPER_CERT_VALIDATION, Severity.HIGH),
        _finding(VulnerabilityType.INSECURE_RANDOM, Severity.MEDIUM),
        _finding(VulnerabilityType.DEAD_CODE, Severity.INFO),
    ]
    out = tmp_path / "r.sarif"
    SASTAnalyzer().export_sarif(findings, out)
    run = json.loads(out.read_text(encoding="utf-8"))["runs"][0]
    rules = {r["id"]: r["properties"]["security-severity"] for r in run["tool"]["driver"]["rules"]}
    assert rules == {
        "hardcoded_key": "9.5",
        "hardcoded_key/low": "3.0",
        "improper_cert_validation": "8.0",
        "insecure_random": "5.5",
        "dead_code": "0.0",
    }
    assert [r["ruleId"] for r in run["results"]] == list(rules)
