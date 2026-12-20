"""Weak crypto, command execution and debuggable report what is really there, once.

Found by running the security CLI on open-source apps (AntennaPod, NetNewsWire, Wonderous,
Now in Android) and checking every high/critical by hand:

- ``\\bDES\\b`` (case-insensitive) matched the French/Catalan word "des" in translated
  strings.xml: 88 high "DES" in an app that uses no DES. DES / 3DES now match only a cipher
  use (``Cipher.getInstance("DES...")`` and the like).
- MD5 / SHA1 were high anywhere, including file-name hashing, backup checksums, a method merely
  named ``md5`` and a test name. A hash is high only next to a password / signature / token /
  secret; elsewhere low, "possible". HMAC-SHA1 is low (collisions do not break HMAC).
- ``os.system`` / ``eval`` in a mobile app's Python build scripts were high/critical app
  vulnerabilities; a constant command was high. Build tooling is low; a constant command is low;
  a fixed non-shell program with dynamic arguments is medium.
- A debug build's ``android:debuggable="true"`` was critical/high "debuggable in production".
  It is info on a debug build; high only when nothing shows a debug build.
- One manifest attribute / plist key was reported twice (the generic rule + the manifest/plist
  analyzer), and Info.plist findings at line 1.
"""

import io
import struct
import textwrap
import zipfile
from pathlib import Path

from framework.security import build_type
from framework.security.advanced.base import RiskLevel
from framework.security.advanced.binary import BinarySecurityAnalyzer
from framework.security.sast.analyzer import SASTAnalyzer
from framework.security.sast.base import Severity, VulnerabilityType
from framework.security.scanner import AndroidSecurityScanner

VT = VulnerabilityType


def _write(path, code):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(code).lstrip("\n"), encoding="utf-8")
    return path


def _weak(findings):
    return [
        (f.line_number, f.title.split(": ")[1], f.severity) for f in findings if f.vulnerability_type == VT.WEAK_CRYPTO
    ]


def _sast_file(path):
    return SASTAnalyzer().analyze_file(path)


# --------------------------------------------------------------------------- DES / 3DES


def test_the_word_des_in_translated_strings_is_not_des(tmp_path):
    xml = _write(
        tmp_path / "values-fr" / "strings.xml",
        """
        <resources>
            <string name="downloads_log">Journal des téléchargements</string>
            <string name="des">DES</string>
        </resources>
        """,
    )
    kt = _write(tmp_path / "Labels.kt", 'val title = "Liste des épisodes"\nval desc = DESCRIPTION\n')
    assert _weak(_sast_file(xml)) == []
    assert _weak(_sast_file(kt)) == []


def test_a_des_cipher_is_still_high(tmp_path):
    java = _write(
        tmp_path / "Legacy.java",
        """
        class Legacy {
            Cipher a = Cipher.getInstance("DES/CBC/PKCS5Padding");
            Cipher b = Cipher.getInstance("DESede");
            SecretKeyFactory c = SecretKeyFactory.getInstance("DES");
        }
        """,
    )
    py = _write(tmp_path / "legacy.py", "from Crypto.Cipher import DES\ncipher = DES.new(key, DES.MODE_ECB)\n")
    assert _weak(_sast_file(java)) == [(2, "DES", Severity.HIGH), (3, "3DES", Severity.HIGH), (4, "DES", Severity.HIGH)]
    assert _weak(_sast_file(py)) == [(2, "DES", Severity.HIGH)]


# --------------------------------------------------------------------------- MD5 / SHA1


def test_md5_for_a_password_is_high(tmp_path):
    java = _write(
        tmp_path / "Auth.java",
        """
        class Auth {
            String hashPassword(String password) throws Exception {
                MessageDigest md = MessageDigest.getInstance("MD5");
                return hex(md.digest(password.getBytes()));
            }
        }
        """,
    )
    py = _write(tmp_path / "auth.py", "import hashlib\nstored = hashlib.md5(password.encode()).hexdigest()\n")
    [finding] = [f for f in _sast_file(java) if f.vulnerability_type == VT.WEAK_CRYPTO]
    assert (finding.line_number, finding.severity) == (3, Severity.HIGH)
    assert "password" in finding.description.lower()
    assert _weak(_sast_file(py)) == [(2, "MD5", Severity.HIGH)]


def test_a_sha1_signature_is_high(tmp_path):
    java = _write(tmp_path / "Sig.java", 'class S { Signature s = Signature.getInstance("SHA1withRSA"); }\n')
    assert _weak(_sast_file(java)) == [(1, "SHA1", Severity.HIGH)]


def test_md5_for_a_file_name_is_one_low_possible_finding(tmp_path):
    # AntennaPod FileNameGenerator: the call site, the helper's name and its parameter mention
    # md5; only the getInstance call uses it, and nothing around it protects anything.
    java = _write(
        tmp_path / "FileNameGenerator.java",
        """
        class FileNameGenerator {
            static String shorten(String filename) {
                return filename.substring(0, 100) + "_" + md5(filename);
            }

            private static String md5(String md5) {
                try {
                    java.security.MessageDigest md = java.security.MessageDigest.getInstance("MD5");
                    byte[] array = md.digest(md5.getBytes("UTF-8"));
                    return hex(array);
                } catch (Exception e) {
                    return null;
                }
            }
        }
        """,
    )
    [finding] = [f for f in _sast_file(java) if f.vulnerability_type == VT.WEAK_CRYPTO]
    assert (finding.line_number, finding.severity) == (8, Severity.LOW)
    assert finding.metadata == {"confidence": "possible"}
    assert "cache key, file name, checksum" in finding.description


def test_md5_named_in_tests_and_variables_is_not_a_use(tmp_path):
    swift = _write(
        tmp_path / "MD5Tests.swift",
        """
        @Test("Computes MD5 of the empty string")
        func emptyMD5() { #expect("".md5String == "d41d8cd98f00b204e9800998ecf8427e") }
        let imagePath = container.appendingPathComponent(md5, isDirectory: false)
        """,
    )
    assert _weak(_sast_file(swift)) == []


def test_hmac_sha1_is_low(tmp_path):
    swift = _write(
        tmp_path / "Sign.swift",
        "let mac = HMAC<Insecure.SHA1>.authenticationCode(for: Data(utf8), using: symmetricKey)\n",
    )
    java = _write(tmp_path / "Mac.java", 'class M { Mac m = Mac.getInstance("HmacSHA1"); }\n')
    [swift_finding] = [f for f in _sast_file(swift) if f.vulnerability_type == VT.WEAK_CRYPTO]
    assert swift_finding.severity == Severity.LOW
    assert "HMAC" in swift_finding.description
    assert _weak(_sast_file(java)) == [(1, "HmacSHA1", Severity.LOW)]


# --------------------------------------------------------------------------- command execution


def _commands(path):
    return sorted((f.line_number, f.severity) for f in _sast_file(path) if f.vulnerability_type == VT.COMMAND_INJECTION)


def test_runtime_exec_is_graded_by_what_reaches_it(tmp_path):
    java = _write(
        tmp_path / "Report.java",
        """
        class Report {
            void run(String userInput, File filename) throws Exception {
                Runtime.getRuntime().exec("logcat -c");
                String cmd = "logcat -d -f " + filename.getAbsolutePath();
                Runtime.getRuntime().exec(cmd);
                new ProcessBuilder("logcat", "-d").start();
                Runtime.getRuntime().exec("sh -c " + userInput);
                new ProcessBuilder("sh", "-c", userInput).start();
                Runtime.getRuntime().exec(userInput);
            }
        }
        """,
    )
    assert _commands(java) == [
        (3, Severity.LOW),  # constant command
        (5, Severity.MEDIUM),  # fixed program (logcat), no shell: arguments only
        (6, Severity.LOW),
        (7, Severity.HIGH),  # a shell parses the input
        (8, Severity.HIGH),
        (9, Severity.HIGH),  # the program itself comes from the caller
    ]


def test_a_string_template_is_not_a_constant_command(tmp_path):
    kt = _write(
        tmp_path / "Shell.kt",
        """
        fun run(dir: String, tool: String) {
            Runtime.getRuntime().exec("sh -c ls $dir")
            Runtime.getRuntime().exec("${tool} --version")
            Runtime.getRuntime().exec("logcat -d -f $dir")
        }
        """,
    )
    assert _commands(kt) == [(2, Severity.HIGH), (3, Severity.HIGH), (4, Severity.MEDIUM)]


def test_a_constant_python_command_is_low_and_a_dynamic_one_high(tmp_path):
    py = _write(
        tmp_path / "tool.py",
        """
        import os
        os.system("flutter pub get")
        cmd = input("run: ")
        os.system(cmd)
        os.system("ls " + folder)
        """,
    )
    # Line 4 is one finding although both the taint flow and the os.system rule report it.
    assert _commands(py) == [(2, Severity.LOW), (4, Severity.HIGH), (5, Severity.HIGH)]


def _mobile_project(tmp_path):
    _write(tmp_path / "app" / "src" / "main" / "AndroidManifest.xml", '<manifest package="com.example"/>\n')
    _write(tmp_path / "app" / "src" / "main" / "java" / "Main.kt", "class Main\n")


def test_python_build_scripts_of_a_mobile_app_are_low(tmp_path):
    _mobile_project(tmp_path)
    _write(tmp_path / "py" / "builder.py", "import os\nos.system(input())\n")
    _write(tmp_path / "buildscripts" / "gyb.py", "result = eval(self.code, context.local_bindings)\n")
    findings = [f for f in SASTAnalyzer().analyze(tmp_path).findings if f.file_path.endswith(".py")]
    assert findings
    assert {f.severity for f in findings} == {Severity.LOW}
    assert all(f.metadata.get("scope") == "build tooling" for f in findings)
    assert all("build tooling" in f.description for f in findings)


def test_python_in_a_python_project_or_in_chaquopy_app_code_stays_high(tmp_path):
    _write(tmp_path / "service" / "app.py", "import os\nos.system(input())\n")
    assert [f.severity for f in SASTAnalyzer().analyze(tmp_path / "service").findings] == [Severity.HIGH]

    _mobile_project(tmp_path / "android")
    _write(tmp_path / "android" / "app" / "src" / "main" / "python" / "run.py", "import os\nos.system(input())\n")
    findings = SASTAnalyzer().analyze(tmp_path / "android").findings
    assert [f.severity for f in findings if f.file_path.endswith("run.py")] == [Severity.HIGH]


# --------------------------------------------------------------------------- debuggable (manifest)


def _manifest(package="com.example", debuggable=True):
    flag = ' android:debuggable="true"' if debuggable else ""
    return (
        f'<manifest xmlns:android="http://schemas.android.com/apk/res/android" package="{package}">\n'
        f"    <application{flag}\n"
        '        android:usesCleartextTraffic="true"\n'
        '        android:allowBackup="true">\n'
        "    </application>\n"
        "</manifest>\n"
    )


def _by_type(findings, vuln_type):
    return [f for f in findings if f.vulnerability_type == vuln_type]


def test_debuggable_in_the_main_manifest_is_one_high_finding(tmp_path):
    path = _write(tmp_path / "app" / "src" / "main" / "AndroidManifest.xml", _manifest())
    [finding] = _by_type(_sast_file(path), VT.DEBUGGABLE)
    assert (finding.severity, finding.line_number) == (Severity.HIGH, 2)


def test_debuggable_in_a_debug_build_manifest_is_info(tmp_path):
    source_set = _write(tmp_path / "app" / "src" / "debug" / "AndroidManifest.xml", _manifest())
    merged = _write(tmp_path / "merged" / "AndroidManifest.xml", _manifest(package="com.example.demo.debug"))
    for path in (source_set, merged):
        [finding] = _by_type(_sast_file(path), VT.DEBUGGABLE)
        assert finding.severity == Severity.INFO
        assert finding.title == build_type.DEBUG_BUILD_TITLE
        assert "release build is not debuggable" in finding.recommendation


# --------------------------------------------------------------------------- one finding per location


def test_one_manifest_attribute_is_one_finding(tmp_path):
    path = _write(tmp_path / "app" / "src" / "main" / "AndroidManifest.xml", _manifest(debuggable=False))
    findings = SASTAnalyzer().analyze(tmp_path).findings
    [cleartext] = _by_type(findings, VT.CLEARTEXT_TRANSMISSION)
    [backup] = _by_type(findings, VT.BACKUP_ENABLED)
    assert (cleartext.severity, cleartext.line_number, cleartext.title) == (
        Severity.HIGH,
        3,
        "Cleartext traffic allowed",
    )
    assert cleartext.code_snippet == 'android:usesCleartextTraffic="true"'
    assert backup.line_number == 4
    assert [f.file_path for f in findings] == [str(path)] * len(findings)


_PLIST = """\
<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0">
<dict>
    <key>CFBundleName</key>
    <string>Reader</string>
    <key>NSAppTransportSecurity</key>
    <dict>
        <key>NSAllowsArbitraryLoads</key>
        <true/>
    </dict>
    <key>CFBundleURLTypes</key>
    <array>
        <dict>
            <key>CFBundleURLSchemes</key>
            <array>
                <string>reader</string>
            </array>
        </dict>
    </array>
</dict>
</plist>
"""


def test_ats_disabled_is_one_high_finding_on_its_key_line(tmp_path):
    path = _write(tmp_path / "iOS" / "Resources" / "Info.plist", _PLIST)
    findings = SASTAnalyzer().analyze(tmp_path).findings
    [ats] = _by_type(findings, VT.CLEARTEXT_TRANSMISSION)
    assert (ats.severity, ats.line_number, ats.title) == (Severity.HIGH, 8, "App Transport Security disabled")
    assert ats.code_snippet == "<key>NSAllowsArbitraryLoads</key>"
    [scheme] = [f for f in findings if f.title == "Custom URL scheme: reader"]
    assert scheme.line_number == 16
    assert _sast_file(path) == findings


# --------------------------------------------------------------------------- true positives stay


def test_trust_all_tls_is_still_reported(tmp_path):
    kt = _write(
        tmp_path / "Tls.kt",
        """
        object TrustAll : X509TrustManager {
            override fun checkServerTrusted(chain: Array<X509Certificate>, authType: String) {}
        }
        """,
    )
    [finding] = _by_type(_sast_file(kt), VT.IMPROPER_CERT_VALIDATION)
    assert finding.severity == Severity.HIGH


# --------------------------------------------------------------------------- debuggable (APK)

# The SDK debug keystore's certificate subject is CN=Android Debug,O=Android,C=US; in DER the
# CN attribute is OID 2.5.4.3 followed by the PrintableString "Android Debug".
_DEBUG_CN = b"\x06\x03\x55\x04\x03\x13\x0dAndroid Debug"
_RELEASE_CN = b"\x06\x03\x55\x04\x03\x13\x0bExample Ltd"
_DEBUGGABLE_MANIFEST = '<manifest package="com.example"><application android:debuggable="true"/></manifest>'


def _apk_v1(path, cert):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("classes.dex", b"dex\n")
        z.writestr("META-INF/CERT.RSA", b"0\x82\x03" + cert)
    return path


def _apk_v2(path, cert):
    """An APK whose certificate is only in the APK Signing Block (v2 scheme), placed right
    before the central directory as the scheme defines it."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("classes.dex", b"dex\n")
    data = buf.getvalue()
    eocd = data.rfind(b"PK\x05\x06")
    (central_directory,) = struct.unpack_from("<I", data, eocd + 16)
    pairs = struct.pack("<QI", 4 + len(cert), 0x7109871A) + cert
    size = len(pairs) + 8 + 16
    block = struct.pack("<Q", size) + pairs + struct.pack("<Q", size) + b"APK Sig Block 42"
    out = bytearray(data[:central_directory] + block + data[central_directory:])
    struct.pack_into("<I", out, eocd + len(block) + 16, central_directory + len(block))
    path.write_bytes(bytes(out))
    return path


def test_the_signing_certificate_tells_a_debug_apk_from_a_release_one(tmp_path):
    assert build_type.apk_debug_signed(_apk_v1(tmp_path / "v1-debug.apk", _DEBUG_CN)) is True
    assert build_type.apk_debug_signed(_apk_v2(tmp_path / "v2-debug.apk", _DEBUG_CN)) is True
    assert build_type.apk_debug_signed(_apk_v2(tmp_path / "v2-release.apk", _RELEASE_CN)) is False
    unsigned = tmp_path / "unsigned.apk"
    with zipfile.ZipFile(unsigned, "w") as z:
        z.writestr("classes.dex", b"dex\n")
    assert build_type.apk_debug_signed(unsigned) is None
    with zipfile.ZipFile(tmp_path / "v2-debug.apk") as z:
        assert z.read("classes.dex") == b"dex\n"  # the fixture is still a readable APK


def test_apk_scan_says_info_for_a_debug_build_and_high_for_a_release_one(tmp_path):
    scanner = AndroidSecurityScanner()
    [debug] = scanner._check_manifest(_DEBUGGABLE_MANIFEST, _apk_v2(tmp_path / "d.apk", _DEBUG_CN))
    [release] = scanner._check_manifest(_DEBUGGABLE_MANIFEST, _apk_v2(tmp_path / "r.apk", _RELEASE_CN))
    assert (debug.severity, debug.title) == (Severity.INFO, build_type.DEBUG_BUILD_TITLE)
    assert "Android debug certificate" in debug.description
    assert "production" not in debug.description
    assert (release.severity, release.title) == (Severity.HIGH, "Debuggable Flag Enabled")


def test_binary_analysis_says_info_for_a_debug_build_and_high_for_a_release_one(tmp_path):
    debug = BinarySecurityAnalyzer._debuggable(_apk_v1(tmp_path / "d.apk", _DEBUG_CN), _DEBUGGABLE_MANIFEST)
    release = BinarySecurityAnalyzer._debuggable(_apk_v1(tmp_path / "r.apk", _RELEASE_CN), _DEBUGGABLE_MANIFEST)
    assert (debug.risk_level, debug.title) == (RiskLevel.INFO, build_type.DEBUG_BUILD_TITLE)
    assert (release.risk_level, release.title) == (RiskLevel.HIGH, "Application is Debuggable")


def test_a_release_signed_apk_is_high_even_with_a_debug_package_name(tmp_path):
    manifest = _DEBUGGABLE_MANIFEST.replace("com.example", "com.example.debug")
    apk = _apk_v1(tmp_path / "r.apk", _RELEASE_CN)
    assert build_type.apk_debug_reason(apk, manifest) is None
    unsigned = tmp_path / "u.apk"
    with zipfile.ZipFile(unsigned, "w") as z:
        z.writestr("classes.dex", b"dex\n")
    assert "debug application id" in build_type.apk_debug_reason(unsigned, manifest)


# --------------------------------------------------------------------------- review follow-ups
# Each case below was a true positive on master that the first version of this change lowered
# or lost.


def test_a_shell_fed_on_stdin_is_not_a_constant_command(tmp_path):
    # The usual Android root-command pattern: start a bare shell, write the command to its stdin.
    java = _write(
        tmp_path / "Root.java",
        """
        class Root {
            static void runAsRoot(String command) throws Exception {
                Process p = Runtime.getRuntime().exec("su");
                new DataOutputStream(p.getOutputStream()).writeBytes(command + "\\n");
                Process q = new ProcessBuilder("sh").start();
                Runtime.getRuntime().exec("su -c reboot");
            }
        }
        """,
    )
    assert _commands(java) == [(3, Severity.HIGH), (5, Severity.HIGH), (6, Severity.LOW)]


def test_a_command_variable_changed_or_shadowed_after_its_literal_is_not_constant(tmp_path):
    java = _write(
        tmp_path / "Exec.java",
        """
        class Exec {
            void ping(String host) throws Exception {
                String cmd = "ping -c 1 ";
                cmd += host;
                Runtime.getRuntime().exec(cmd);
            }
            void run(String command) throws Exception {
                if (command == null) command = "ls";
                Runtime.getRuntime().exec(command);
            }
            void clear() throws Exception {
                String clearCmd = "logcat -c";
                Runtime.getRuntime().exec(clearCmd);
            }
        }
        """,
    )
    kt = _write(
        tmp_path / "ExecKt.kt",
        """
        class ExecKt {
            private val cmd = "id"
            fun run(cmd: String) {
                Runtime.getRuntime().exec(cmd)
            }
        }
        """,
    )
    assert _commands(java) == [(5, Severity.HIGH), (9, Severity.HIGH), (13, Severity.LOW)]
    assert _commands(kt) == [(4, Severity.HIGH)]


def test_a_command_call_split_over_lines_reads_every_argument(tmp_path):
    java = _write(
        tmp_path / "Shell.java",
        """
        class Shell {
            void shell(String userCommand) throws Exception {
                new ProcessBuilder("sh", "-c",
                        userCommand).start();
                new ProcessBuilder("logcat",
                        "-d").start();
            }
        }
        """,
    )
    assert _commands(java) == [(3, Severity.HIGH), (5, Severity.LOW)]


def test_python_app_code_and_secrets_in_a_mobile_repo_keep_their_severity(tmp_path):
    # A Kivy app (main.py IS the app; one Java helper comes with it) and a backend next to the
    # Android sources are not build tooling; a secret in a build script leaks all the same.
    _write(tmp_path / "kivy" / "src" / "org" / "ex" / "Helper.java", "class Helper {}\n")
    _write(
        tmp_path / "kivy" / "main.py",
        """
        import os
        def on_ping(host_input):
            os.system("ping -c 1 " + host_input.text)
            return eval(host_input.text)
        """,
    )
    _mobile_project(tmp_path / "mono")
    _write(tmp_path / "mono" / "backend" / "api.py", 'import os\nos.system("ping -c 1 " + input())\n')
    _write(tmp_path / "mono" / "scripts" / "deploy.py", 'secret_key = "9f8e7d6c5b4a39281706f5e4d3c2b1a0"\n')

    kivy = SASTAnalyzer().analyze(tmp_path / "kivy").findings
    assert sorted((f.line_number, f.severity) for f in kivy if f.file_path.endswith("main.py")) == [
        (3, Severity.HIGH),
        (4, Severity.CRITICAL),
    ]
    mono = SASTAnalyzer().analyze(tmp_path / "mono").findings
    assert [f.severity for f in mono if f.file_path.endswith("api.py")] == [Severity.HIGH]
    [secret] = [f for f in mono if f.file_path.endswith("deploy.py")]
    assert (secret.vulnerability_type, secret.severity) == (VT.HARDCODED_KEY, Severity.CRITICAL)


def test_okio_cryptoswift_and_crypto_js_hashes_are_uses(tmp_path):
    kt = _write(
        tmp_path / "Hash.kt",
        """
        object Hash {
            fun okioPassword(password: String) = password.encodeUtf8().md5().hex()
            fun okioSha1Password(password: String) = password.encodeUtf8().sha1().hex()
        }
        """,
    )
    swift = _write(
        tmp_path / "Auth.swift",
        """
        final class Auth {
            func hashPassword(_ password: String) -> String {
                return password.md5()
            }
            func legacyToken(_ token: String) -> String { token.sha1() }
        }
        """,
    )
    js = _write(
        tmp_path / "auth.js",
        """
        import md5 from 'crypto-js/md5';
        export function hashPassword(password) {
          return md5(password).toString();
        }
        """,
    )
    assert _weak(_sast_file(kt)) == [(2, "MD5", Severity.HIGH), (3, "SHA1", Severity.HIGH)]
    assert _weak(_sast_file(swift)) == [(3, "MD5", Severity.HIGH), (5, "SHA1", Severity.HIGH)]
    assert _weak(_sast_file(js)) == [(1, "MD5", Severity.HIGH), (3, "MD5", Severity.HIGH)]


def test_dart_package_crypto_hashes_are_uses(tmp_path):
    # SAST reads Dart (#677): package:crypto's md5 / sha1 / Hmac are uses, graded like any other.
    auth = _write(
        tmp_path / "lib" / "auth.dart",
        """
        String hashPassword(String password) => md5.convert(utf8.encode(password)).toString();
        final mac = Hmac(sha1, secretBytes);
        """,
    )
    cache = _write(
        tmp_path / "lib" / "cache.dart",
        """
        String cacheName(String url) => sha1.convert(utf8.encode(url)).toString();
        final md5Label = 'md5 of the file';
        """,
    )
    assert _weak(_sast_file(auth)) == [(1, "MD5", Severity.HIGH), (2, "HmacSHA1", Severity.LOW)]
    assert _weak(_sast_file(cache)) == [(1, "SHA1", Severity.LOW)]


def test_pins_passcodes_signatures_otps_sessions_and_key_derivation_are_security_uses(tmp_path):
    uses = [
        'fun hashPin(pin: String) = MessageDigest.getInstance("MD5").digest(pin.toByteArray())',
        'fun hashPasscode(passcode: String) = MessageDigest.getInstance("MD5").digest(passcode.toByteArray())',
        'fun hashUserPwd(userPwd: String) = MessageDigest.getInstance("SHA-1").digest(userPwd.toByteArray())',
        'fun signRequest(body: String, apiKey: String) = MessageDigest.getInstance("MD5").digest(body + apiKey)',
        'fun otpHash(otp: String) = MessageDigest.getInstance("SHA-1").digest(otp.toByteArray())',
        'fun sessionId(userId: String) = MessageDigest.getInstance("MD5").digest(userId.toByteArray())',
        'val hmacKey = MessageDigest.getInstance("MD5").digest(password.toByteArray())',
    ]
    kt = _write(tmp_path / "H.kt", "".join(use + "\n" * 8 for use in uses))
    assert [severity for _line, _algo, severity in _weak(_sast_file(kt))] == [Severity.HIGH] * len(uses)

    # The well-known SHA-1 key derivation: the SecretKeySpec is three lines below the digest.
    java = _write(
        tmp_path / "Aes.java",
        """
        class Aes {
            static void setKey(final String myKey) throws Exception {
                key = myKey.getBytes("UTF-8");
                MessageDigest sha = MessageDigest.getInstance("SHA-1");
                key = sha.digest(key);
                key = Arrays.copyOf(key, 16);
                secretKey = new SecretKeySpec(key, "AES");
            }
        }
        """,
    )
    assert _weak(_sast_file(java)) == [(4, "SHA1", Severity.HIGH)]


def test_des_in_ecb_mode_on_one_line_is_two_findings(tmp_path):
    java = _write(tmp_path / "Cipherz.java", 'class C { Cipher a = Cipher.getInstance("DES/ECB/PKCS5Padding"); }\n')
    assert _weak(_sast_file(java)) == [(1, "DES", Severity.HIGH), (1, "ECB", Severity.HIGH)]


# --------------------------------------------------------------------------- merge follow-ups


def test_a_checkout_folder_named_like_a_debug_variant_does_not_hide_debuggable(tmp_path):
    # Folders above the scanned project are not its build variants, and src/main is every
    # variant's source set: android:debuggable there is the true positive (lint HardcodedDebugMode).
    for checkout in (tmp_path / "myapp-debug", tmp_path / "debug" / "myapp"):
        manifest = _write(checkout / "app" / "src" / "main" / "AndroidManifest.xml", _manifest())
        for findings in (
            _sast_file(manifest),
            SASTAnalyzer().analyze(checkout).findings,
            SASTAnalyzer().analyze(checkout / "app").findings,
        ):
            [finding] = _by_type(findings, VT.DEBUGGABLE)
            assert (finding.severity, finding.title) == (Severity.HIGH, "Application is debuggable")
        # An Eclipse-layout project keeps its manifest at the top: no source set to go by.
        eclipse = checkout / "legacy"
        _write(eclipse / "AndroidManifest.xml", _manifest())
        [finding] = _by_type(SASTAnalyzer().analyze(eclipse).findings, VT.DEBUGGABLE)
        assert finding.severity == Severity.HIGH


def test_a_debug_variant_below_the_scanned_folder_is_still_a_debug_build(tmp_path):
    root = tmp_path / "myapp"
    _write(root / "app" / "src" / "debug" / "AndroidManifest.xml", _manifest())
    _write(root / "app" / "src" / "demoDebug" / "AndroidManifest.xml", _manifest())
    _write(root / "decoded" / "app-debug" / "AndroidManifest.xml", _manifest())  # apktool output of app-debug.apk
    findings = _by_type(SASTAnalyzer().analyze(root).findings, VT.DEBUGGABLE)
    assert [(f.severity, f.title) for f in findings] == [(Severity.INFO, build_type.DEBUG_BUILD_TITLE)] * 3


def test_a_line_with_a_constant_and_an_injectable_command_is_high(tmp_path):
    java = _write(
        tmp_path / "E.java",
        """
        class E {
            void run(String userCmd) throws Exception {
                Runtime.getRuntime().exec("id"); Runtime.getRuntime().exec(userCmd);
                Runtime.getRuntime().exec("id"); Runtime.getRuntime().exec("logcat -d -f " + userCmd);
                Runtime.getRuntime().exec("id"); Runtime.getRuntime().exec("ls");
            }
        }
        """,
    )
    assert _commands(java) == [(3, Severity.HIGH), (4, Severity.MEDIUM), (5, Severity.LOW)]
    py = _write(tmp_path / "run.py", 'import os\ndef run(cmd):\n    os.system("clear"); os.system(cmd)\n')
    assert _commands(py) == [(3, Severity.HIGH)]


def test_two_identical_findings_on_one_line_are_one(tmp_path):
    py = _write(tmp_path / "load.py", "import pickle\nd = input()\npickle.loads(d); pickle.loads(d)\n")
    findings = [f for f in _sast_file(py) if f.vulnerability_type == VT.UNSAFE_DESERIALIZATION]
    assert [(f.line_number, f.title) for f in findings] == [(3, "Tainted data flow to unsafe_deserialization")]


def test_a_key_in_test_code_is_judged_below_the_scanned_folder(tmp_path):
    # The checkout sits in a folder named "tests": that does not make its app code test code,
    # and a fixture under src/test is test code although its file name does not say so.
    root = tmp_path / "tests" / "myapp"
    key = 'class Fixture { static final String AES_KEY = "q8Zk3VbX9mT2pL7wR4nY6cH1"; }\n'
    _write(root / "app" / "src" / "test" / "java" / "Fixture.java", key)
    _write(root / "app" / "src" / "main" / "java" / "Fixture.java", key)
    keys = _by_type(SASTAnalyzer().analyze(root).findings, VT.HARDCODED_KEY)
    # Path().parts, not "/": the analyzer reports native paths (backslashes on Windows).
    source_set = [Path(f.file_path).parts[Path(f.file_path).parts.index("src") + 1] for f in keys]
    assert sorted(zip(source_set, (f.severity for f in keys))) == [
        ("main", Severity.CRITICAL),
        ("test", Severity.LOW),
    ]


def test_dart_hmac_md5_is_low(tmp_path):
    dart = _write(tmp_path / "lib" / "mac.dart", "final mac = Hmac(md5, secretBytes);\n")
    assert _weak(_sast_file(dart)) == [(1, "HmacMD5", Severity.LOW)]
