"""A kit holds the sign-in the crawl used in its `.env`, and nowhere else (device-free).

The values are a test account's, given so the kit's tests can sign in: they go to one file at
the kit's root, `.env`, which the tests read when the variable is not set in the environment —
and to nothing else: not the tests, the feature files, the README, the reports, the captured
traffic or the summary the IDE gets. Every target, in every style (flat, Page-Object, BDD) and
as a cross-platform suite, is generated from a crawl that signed in with sentinel values: they
are in the kit's `.env` (when its tests sign in) and in no other file."""

import json
from dataclasses import asdict
from pathlib import Path
from typing import List

import pytest

from framework.cli.crawl_commands import _gate_waypoints
from framework.codegen import available_targets
from framework.crawler.adb_driver import AdbCrawlerDriver
from framework.crawler.app_crawler import parse_screen
from framework.crawler.errors import CrawlerDriverError
from framework.crawler.page_kit import FRAMEWORK_ONLY_TARGETS, cross_platform_renderer
from framework.crawler.pipeline import build_cross_platform_kit, run_kit
from tests.codegen.test_cross_platform import _crawls

USER = "sentinel-user-5512"
PASSWORD = "S3ntinel-Pw-7781"
OTP_SECRET = "SENTINELSECRETQQSENTINELSECRETQQ"  # base32, so the crawl computes real codes from it
_SECRETS = (USER, PASSWORD, OTP_SECRET)

_FLAT = sorted(t.id for t in available_targets())
# Every Page-Object target: the cross-platform ones, the framework-only ones and Espresso (Android only).
_POM = sorted({t for t in _FLAT if cross_platform_renderer(t)} | set(FRAMEWORK_ONLY_TARGETS) | {"kotlin_espresso"})


@pytest.fixture(autouse=True)
def _heuristic_only(monkeypatch):
    monkeypatch.setenv("MOBISCOUT_ML_AUTOTRAIN", "0")
    monkeypatch.setenv("MOBISCOUT_ML_MODEL", "/nonexistent.pkl")


def _gates():
    """The waypoints exactly as the CLI builds them from --login-user/--login-password/--otp-secret
    (the plugin sends the same shape), as the JSON dicts the daemon receives."""
    return [asdict(w) for w in _gate_waypoints(USER, PASSWORD, "Sign in", OTP_SECRET, "Verify")]


def _node(cls, rid, text="", desc="", password=False, bounds=(0, 0, 300, 60)):
    x1, y1, x2, y2 = bounds
    return (
        f'<node class="{cls}" resource-id="com.x:id/{rid}" text="{text}" content-desc="{desc}" '
        f'password="{str(password).lower()}" clickable="true" package="com.x" bounds="[{x1},{y1}][{x2},{y2}]"/>'
    )


class _SignInApp:
    """login (user + masked password) -> one-time code -> home, which greets the user by name.
    Each submit advances; Back returns to the previous screen with what was typed still in its
    fields, as a real app's form keeps it — a username echoed on screen is crawl data too."""

    def __init__(self):
        self.stack = ["login"]
        self.typed = {}
        self.focus = None

    @property
    def state(self):
        return self.stack[-1]

    def page_source(self):
        field = "android.widget.EditText"
        screens = {
            "login": [
                _node(field, "user", self.typed.get("user", ""), "Username", bounds=(0, 0, 300, 60)),
                _node(
                    field, "password", "•" * len(self.typed.get("password", "")), "Password", True, (0, 70, 300, 130)
                ),
                _node("android.widget.Button", "signin", "Sign in", bounds=(0, 140, 300, 200)),
            ],
            "otp": [
                _node("android.widget.TextView", "title", "Enter the code", bounds=(0, 0, 300, 60)),
                _node(field, "otp_code", self.typed.get("otp_code", ""), "code", bounds=(0, 70, 300, 130)),
                _node("android.widget.Button", "verify", "Verify", bounds=(0, 140, 300, 200)),
            ],
            "home": [
                _node("android.widget.TextView", "title", "Accounts", bounds=(0, 0, 300, 60)),
                _node("android.widget.Button", "payments", "Payments", bounds=(0, 70, 300, 130)),
                _node(
                    "android.widget.TextView",
                    "greeting",
                    f"Signed in as {self.typed.get('user', '')}",
                    bounds=(0, 140, 300, 200),
                ),
            ],
        }
        return '<hierarchy rotation="0">' + "".join(screens[self.state]) + "</hierarchy>"

    def current_package(self):
        return "com.x"

    def back(self):
        if len(self.stack) > 1:
            self.stack.pop()

    def type_text(self, text):
        if self.focus:
            self.typed[self.focus] = text

    def tap(self, x, y):
        for e in parse_screen(self.page_source()).elements:
            x1, y1, x2, y2 = e.bounds
            if x1 <= x <= x2 and y1 <= y <= y2:
                rid = e.resource_id.split("/")[-1]
                self.focus = rid
                if (self.state, rid) == ("login", "signin") and self.typed.get("password"):
                    self.stack.append("otp")
                elif (self.state, rid) == ("otp", "verify") and self.typed.get("otp_code"):
                    self.stack.append("home")
                return


def _assert_only_in_env(out: Path, *summaries) -> None:
    """The sentinels are in no file under ``out`` but its own ``.env``, and in no summary."""
    files = [p for p in out.rglob("*") if p.is_file() and p != out / ".env"]
    assert files
    leaks = [
        f"{p.relative_to(out)}: {s}" for p in files for s in _SECRETS if s.encode() in p.read_bytes()
    ]  # bytes: every file, whatever its encoding
    leaks += [f"summary: {s}" for summary in summaries for s in _SECRETS if s in json.dumps(summary, default=str)]
    assert not leaks, "the crawl's sign-in leaked out of the kit's .env:\n" + "\n".join(leaks)


def _env(out: Path) -> str:
    return (out / ".env").read_text(encoding="utf-8")


@pytest.mark.parametrize("style", ["flat", "pom"])
def test_no_kit_file_holds_the_sign_in_the_crawl_used(tmp_path, style):
    app = _SignInApp()
    targets = _FLAT if style == "flat" else _POM
    config = {
        "package": "com.x",
        "app_activity": ".Main",
        "targets": targets,
        "style": style,
        "scaffold": True,
        "diff": True,  # manifest.json + CHANGES.md too
        "output": str(tmp_path),
        "waypoints": _gates(),
    }
    summary = run_kit(config, driver=app)
    # The crawl really signed in with them — through both gates, to the screen behind.
    assert app.typed.get("user") == USER and app.typed.get("password") == PASSWORD and app.state == "home"
    _assert_only_in_env(tmp_path, summary)

    # The tests read them from the environment, else from the kit's .env; the README names them.
    kit = "\n".join(p.read_text(encoding="utf-8") for p in tmp_path.rglob("*") if p.is_file() and p.suffix != ".png")
    readme = (tmp_path / "README.md").read_text(encoding="utf-8")
    if style == "flat":
        assert "MOBISCOUT_LOGIN_PASSWORD" in kit
        assert _env(tmp_path).splitlines()[-3:] == [
            f"MOBISCOUT_LOGIN_USER='{USER}'",
            f"MOBISCOUT_LOGIN_PASSWORD='{PASSWORD}'",
            f"MOBISCOUT_OTP_SECRET='{OTP_SECRET}'",
        ]
        assert (
            "is in the kit's `.env`: `MOBISCOUT_LOGIN_USER`, `MOBISCOUT_LOGIN_PASSWORD` and `MOBISCOUT_OTP_SECRET`"
        ) in readme, readme
        _assert_every_runner_signs_in(tmp_path, readme)
    else:  # the Page-Object kits do not reproduce the sign-in yet (the scenario is skipped): no .env
        assert not (tmp_path / ".env").exists()
        assert "MOBISCOUT_LOGIN" not in readme
        # Espresso included: what lies behind the sign-in is a skipped test there as in the Appium
        # kits, never a test that fails on a signed-out app (connectedAndroidTest uninstalls it).
        espresso = "\n".join(p.read_text(encoding="utf-8") for p in (tmp_path / "kotlin_espresso").rglob("*.kt"))
        appium = "\n".join(p.read_text(encoding="utf-8") for p in (tmp_path / "kotlin_appium").rglob("*.kt"))
        assert "credential(" not in espresso
        assert espresso.count("@Ignore(") == appium.count("@Disabled(") > 0
    for target in summary["targets"]:
        assert (tmp_path / target).is_dir()


def _assert_every_runner_signs_in(kit: Path, readme: str) -> None:
    """The sign-in the crawl passed — user, password, one-time code — reproduced by each runner,
    from the variables, never stepped over."""
    flow = (kit / "python_pytest" / "test_crawl_flow.py").read_text(encoding="utf-8")
    assert '_credential("MOBISCOUT_LOGIN_USER")' in flow and '_one_time_code("MOBISCOUT_OTP_SECRET")' in flow
    # Maestro and Espresso cannot use the other targets' XPath: they find the fields by name.
    maestro = (kit / "maestro" / "accounts_screen_shows_expected_controls.yaml").read_text(encoding="utf-8")
    assert "SKIPPED type" not in maestro, maestro
    assert 'id: ".*(user).*"\n- inputText: ${MOBISCOUT_LOGIN_USER}' in maestro, maestro
    assert 'id: ".*(password).*"\n- inputText: ${MOBISCOUT_LOGIN_PASSWORD}' in maestro, maestro
    assert "Maestro cannot compute it from MOBISCOUT_OTP_SECRET" in maestro, maestro  # said, not dropped
    espresso = (
        kit / "kotlin_espresso" / "src" / "androidTest" / "kotlin" / "mobiscout" / "CrawlFlowTest.kt"
    ).read_text(encoding="utf-8")
    assert "SKIPPED" not in espresso, espresso
    assert 'withResourceName(containsString("user"))' in espresso
    assert 'typeText(credential("MOBISCOUT_LOGIN_USER"))' in espresso
    assert 'typeText(oneTimeCode("MOBISCOUT_OTP_SECRET"))' in espresso
    # ...and the README's run commands load the kit's .env and pass the values on to the runners
    # that read neither the environment nor .env.
    assert "set -a; . ./.env; set +a" in readme, readme
    assert 'maestro test -e MOBISCOUT_LOGIN_USER="$MOBISCOUT_LOGIN_USER"' in readme, readme
    assert "Maestro cannot compute the one-time code" in readme, readme
    assert '-Pandroid.testInstrumentationRunnerArguments.MOBISCOUT_OTP_SECRET="$MOBISCOUT_OTP_SECRET"' in readme


class _Capture:
    """Stands in for mitmdump: writes what a capture of this sign-in holds — the sign-in
    request's body (the password), and responses that echo the user."""

    instructions = "fake capture"

    def __init__(self, path: Path):
        self.captured = str(path)


def _sign_in_har() -> str:
    def entry(method, url, body, response):
        request = {"method": method, "url": url, "headers": [], "queryString": []}
        if body is not None:
            request["postData"] = {"mimeType": "application/json", "text": json.dumps(body)}
        content = {"mimeType": "application/json", "text": json.dumps(response)}
        return {"request": request, "response": {"status": 200, "headers": [], "content": content}}

    return json.dumps(
        {
            "log": {
                "entries": [
                    entry("POST", "https://api.x.com/login", {"username": USER, "password": PASSWORD}, {"user": USER}),
                    entry("GET", "https://api.x.com/me", None, {"user": USER, "name": "Ann"}),
                ]
            }
        }
    )


@pytest.mark.parametrize("source", ["captured", "passed"])
def test_the_network_traffic_in_the_kit_holds_no_sign_in(tmp_path, monkeypatch, source):
    # With network capture on, the HAR lands in the kit and the mocks replay it: the sign-in
    # request carries the password, the responses the user. A HAR passed in (--har) feeds the
    # same mocks, and is the user's own file: read redacted, left as it is.
    import contextlib

    import framework.crawler.pipeline as pipeline

    out = tmp_path / "kit"
    config = {
        "package": "com.x",
        "app_activity": ".Main",
        "targets": ["python_pytest"],
        "style": "flat",
        "output": str(out),
        "waypoints": _gates(),
    }
    if source == "captured":

        @contextlib.contextmanager
        def _capture(cfg):
            har = Path(cfg["output"]) / "network.har"
            har.parent.mkdir(parents=True, exist_ok=True)
            har.write_text(_sign_in_har(), encoding="utf-8")
            yield _Capture(har)

        monkeypatch.setattr(pipeline, "network_capture_for", _capture)
        config["capture_network"] = True
    else:
        passed = tmp_path / "traffic.har"
        passed.write_text(_sign_in_har(), encoding="utf-8")
        config["har"] = str(passed)
    summary = run_kit(config, driver=_SignInApp())
    assert (out / "mock" / "recordings.json").is_file()  # the traffic was used
    _assert_only_in_env(out, summary)
    mocks = (out / "mock" / "recordings.json").read_text(encoding="utf-8")
    assert "<MOBISCOUT_LOGIN_USER>" in mocks and "Ann" in mocks  # only the credential is replaced
    if source == "captured":
        assert "<MOBISCOUT_LOGIN_PASSWORD>" in (out / "network.har").read_text(encoding="utf-8")
    else:
        assert PASSWORD in passed.read_text(encoding="utf-8")  # the user's own file is untouched


# RFC 6238 Appendix B: the SHA-1 seed "12345678901234567890" (base32 below) and the published
# 8-digit codes at these times — a kit types the last 6 digits.
_RFC6238_SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
_RFC6238 = {59: "94287082", 1111111109: "07081804", 1111111111: "14050471", 1234567890: "89005924",
            2000000000: "69279037", 20000000000: "65353130"}  # fmt: skip


def _expected_codes() -> List[str]:
    return [code[-6:] for code in _RFC6238.values()]


def test_the_python_kits_one_time_code_matches_rfc_6238():
    from framework.codegen.emitters._python_common import TOTP_CODE

    scope: dict = {}
    exec(TOTP_CODE, scope)  # noqa: S102 - our own generated helper
    assert [scope["_totp"](_RFC6238_SECRET, t) for t in _RFC6238] == _expected_codes()
    assert scope["_totp"](_RFC6238_SECRET.lower()[:8] + " " + _RFC6238_SECRET[8:], 59) == "287082"  # as typed


@pytest.mark.parametrize("language", ["js", "java", "kotlin"])
def test_each_kit_languages_one_time_code_matches_rfc_6238(tmp_path, language):
    # The same generator, in every language a kit is written in, run by that language.
    import shutil
    import subprocess

    from framework.codegen.emitters import _java_common, _js_common, _kotlin_common

    times = list(_RFC6238)
    if language == "js":
        tool = shutil.which("node")
        source = tmp_path / "totp.js"
        source.write_text(
            _js_common.TOTP_CODE + f"console.log({times}.map(t => totp('{_RFC6238_SECRET}', t)).join(','));\n"
        )
        command = [tool, str(source)]
    elif language == "java":
        tool = shutil.which("java")
        source = tmp_path / "Totp.java"
        longs = ", ".join(f"{t}L" for t in times)
        source.write_text(
            "class Totp {\n" + _java_common.TOTP_CODE + "public static void main(String[] a) {\n"
            f"    StringBuilder out = new StringBuilder();\n"
            f'    for (long t : new long[]{{{longs}}}) out.append(out.length() > 0 ? "," : "").append('
            f'totp("{_RFC6238_SECRET}", t));\n'
            "    System.out.println(out);\n}\n}\n"
        )
        command = [tool, str(source)]  # the single-file source launcher
    else:
        tool = shutil.which("kotlinc")
        source = tmp_path / "totp.kts"
        longs = ", ".join(f"{t}L" for t in times)
        source.write_text(
            _kotlin_common.TOTP_CODE
            + f'println(listOf({longs}).joinToString(",") {{ totp("{_RFC6238_SECRET}", it) }})\n'
        )
        command = [tool, "-script", str(source)]
    if tool is None:
        pytest.skip(f"no {language} toolchain")
    proc = subprocess.run(command, capture_output=True, text=True, timeout=300)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip().splitlines()[-1] == ",".join(_expected_codes()), proc.stdout


def test_a_cross_platform_kit_holds_no_sign_in_either(tmp_path):
    crawls = _crawls()
    results = {}
    for platform, result in crawls.items():
        result.gated = {fp for fp in list(result.screens)[1:]}
        package = "com.x" if platform == "android" else "com.x.ios"
        results[platform] = (result, {"package": package, "platform": platform, "waypoints": _gates()})
    summary = build_cross_platform_kit(results, str(tmp_path), _POM)
    assert summary["targets"], summary
    _assert_only_in_env(tmp_path, summary)
    assert not list(tmp_path.rglob(".env"))  # its Page-Object tests do not sign in (yet)


def test_a_timed_out_typing_does_not_put_the_text_in_the_error(monkeypatch):
    # A crawl that ends on a device error writes the error into its stop reason — the README and
    # the summary. `adb shell input text <password>` timing out must not carry the password there.
    import subprocess

    def _hang(*_a, **_k):
        raise subprocess.TimeoutExpired("adb", 1)

    monkeypatch.setattr(subprocess, "run", _hang)
    monkeypatch.setattr("time.sleep", lambda *_a: None)
    driver = AdbCrawlerDriver(serial="emulator-5554", timeout=1, retries=0)
    with pytest.raises(CrawlerDriverError) as err:
        driver._run("shell", "input", "text", PASSWORD)
    assert PASSWORD not in str(err.value) and "shell input text" in str(err.value)
    with pytest.raises(CrawlerDriverError) as err:
        driver._run("shell", "input", "tap", "10", "20")
    assert "shell input tap 10 20" in str(err.value)  # every other command still says what timed out


_BOTH = ["MOBISCOUT_LOGIN_USER", "MOBISCOUT_LOGIN_PASSWORD"]


def test_the_readme_names_the_variables_and_how_each_runner_takes_them():
    from framework.crawler.kit_readme import _run_section, kit_credentials

    assert kit_credentials({"python_pytest": {"t.py": 'x("MOBISCOUT_LOGIN_PASSWORD") y("MOBISCOUT_LOGIN_USER")'}}) == {
        "python_pytest": ["MOBISCOUT_LOGIN_PASSWORD", "MOBISCOUT_LOGIN_USER"]
    }
    assert kit_credentials({"python_pytest": {"t.py": "no sign-in here"}}) == {}

    creds = {"maestro": _BOTH, "kotlin_espresso": ["MOBISCOUT_LOGIN_PASSWORD"]}
    lines = "\n".join(_run_section(["android"], ["maestro", "kotlin_espresso"], [], {}, {}, None, credentials=creds))
    assert "is in the kit's `.env`: `MOBISCOUT_LOGIN_USER` and `MOBISCOUT_LOGIN_PASSWORD`" in lines, lines
    assert "from the environment when it is set there, else from `.env`" in lines, lines
    # Maestro reads neither the environment nor .env: the commands load .env and pass each one.
    assert (
        "set -a; . ./.env; set +a   # the sign-in from the kit's .env (skip it to pass your own variables)\n"
        'maestro test -e MOBISCOUT_LOGIN_USER="$MOBISCOUT_LOGIN_USER" '
        '-e MOBISCOUT_LOGIN_PASSWORD="$MOBISCOUT_LOGIN_PASSWORD" maestro'
    ) in lines, lines
    # Espresso runs on the device, which cannot read .env: an instrumentation argument.
    assert (
        "Load them in the kit folder (`set -a; . ./.env; set +a`), then run `./gradlew connectedAndroidTest "
        '-Pandroid.testInstrumentationRunnerArguments.MOBISCOUT_LOGIN_PASSWORD="$MOBISCOUT_LOGIN_PASSWORD"`'
    ) in lines, lines

    # Flat tests copied into another project take the kit's .env along: they look for it there.
    copied = "\n".join(_run_section(["android"], ["java_testng"], [], {}, {}, None, credentials={"java_testng": _BOTH}))
    assert "copy it to that project's root too" in copied, copied

    plain = "\n".join(_run_section(["android"], ["maestro"], [], {}, {}, None))
    assert "MOBISCOUT_LOGIN" not in plain and ".env" not in plain and "maestro test maestro" in plain


def test_the_readme_says_what_the_authenticator_secret_is_and_that_maestro_cannot_use_it():
    from framework.crawler.kit_readme import _run_section, kit_credentials

    flow = "# SKIPPED one-time code — Maestro cannot compute it from MOBISCOUT_OTP_SECRET: ..."
    assert kit_credentials({"maestro": {"f.yaml": "${MOBISCOUT_LOGIN_USER} " + flow}}) == {
        "maestro": ["MOBISCOUT_LOGIN_USER", "MOBISCOUT_OTP_SECRET"]
    }
    creds = {"maestro": ["MOBISCOUT_LOGIN_USER", "MOBISCOUT_OTP_SECRET"], "python_pytest": ["MOBISCOUT_OTP_SECRET"]}
    lines = "\n".join(_run_section(["android"], ["maestro"], [], {}, {}, None, credentials=creds))
    assert "`MOBISCOUT_OTP_SECRET` is the authenticator's base32 secret" in lines, lines
    # Maestro is not handed a secret it cannot use; the README says its flows stop there.
    assert 'maestro test -e MOBISCOUT_LOGIN_USER="$MOBISCOUT_LOGIN_USER" maestro' in lines, lines
    assert "Maestro cannot compute the one-time code" in lines


def test_the_cli_kit_holds_the_sign_in_in_its_env_too(tmp_path):
    # `mobiscout crawl` writes its kit with write_kit, from the waypoints the crawl fired: the
    # same .env, and the same clean kit around it (the app greets the user by name).
    from framework.cli.crawl_service import write_kit
    from framework.crawler.pipeline import _crawl

    result = _crawl({"package": "com.x", "waypoints": _gates()}, driver=_SignInApp())
    assert result.auth_sequence  # the crawl passed the gates
    write_kit(
        result=result,
        output=str(tmp_path),
        package="com.x",
        targets="python_pytest,maestro",
        style="flat",
        scaffold=False,
        server="http://localhost:4723",
        app_activity=".Main",
        launch_args=(),
    )
    _assert_only_in_env(tmp_path)
    assert f"MOBISCOUT_LOGIN_PASSWORD='{PASSWORD}'" in _env(tmp_path).splitlines()


# Values a credential can hold, each read back exactly by every kit language and by a POSIX shell.
_TRICKY = {
    "MOBISCOUT_LOGIN_PLAIN": "plain-value",
    "MOBISCOUT_LOGIN_SPACES": "  lead and trail  ",
    "MOBISCOUT_LOGIN_SIGNS": "a=b #c $HOME `x` \\d",
    "MOBISCOUT_LOGIN_QUOTES": 'it\'s "q" $HOME `x` \\n',
}


def _tricky_env() -> str:
    """A kit .env holding every _TRICKY value, as kit_env writes it."""
    from framework.crawler.credentials import kit_env

    fields = {name.removeprefix("MOBISCOUT_LOGIN_").lower(): value for name, value in _TRICKY.items()}
    content = kit_env(list(_TRICKY), [{"action": "fill", "data": {"fields": fields}}])
    assert content is not None
    return content


def test_the_env_file_holds_every_variable_even_when_two_values_are_the_same():
    # demo/demo, or a password equal to the authenticator secret: each variable the tests read
    # gets its line, not only the last one that shares the value.
    from framework.crawler.credentials import kit_env

    waypoints = [
        {"action": "fill", "data": {"fields": {"user": "demo", "password": "demo"}, "submit": "Log in"}},
        {"action": "totp", "data": {"secret": "demo", "submit": "Verify"}},
    ]
    names = ["MOBISCOUT_LOGIN_USER", "MOBISCOUT_LOGIN_PASSWORD", "MOBISCOUT_OTP_SECRET"]
    content = kit_env(names, waypoints)
    assert content is not None
    assert [line for line in content.splitlines() if not line.startswith("#")] == [f"{n}='demo'" for n in names]


def test_the_env_file_is_read_back_exactly_by_a_posix_shell(tmp_path):
    # The README's Maestro/Espresso commands load .env with `. ./.env`: the shell must read each
    # value as it was given, quotes, $ and backticks included.
    import shutil
    import subprocess

    if shutil.which("sh") is None:
        pytest.skip("no POSIX shell")
    (tmp_path / ".env").write_text(_tricky_env(), encoding="utf-8", newline="\n")
    for name, value in _TRICKY.items():
        script = f'set -a; . ./.env; set +a; printf %s "${name}"'
        proc = subprocess.run(["sh", "-c", script], cwd=tmp_path, capture_output=True, timeout=30)
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout.decode("utf-8") == value, name


# An .env as a person edits it: comments, blank lines, CRLF, spaces around `=`, an unquoted value
# and a double-quoted one with escapes — plus the lines kit_env writes.
_HAND = {"MOBISCOUT_LOGIN_BARE": "bare value", "MOBISCOUT_LOGIN_ESCAPED": 'two\nlines "q"'}


def _hand_env() -> str:
    lines = [
        "# a comment = with an equals sign",
        "",
        "   # an indented comment",
        "MOBISCOUT_LOGIN_BARE = bare value",
        'MOBISCOUT_LOGIN_ESCAPED="two\\nlines \\"q\\""',
        *_tricky_env().splitlines(),
    ]
    return "\r\n".join(lines) + "\r\n"


_EXPECTED = {**_HAND, **_TRICKY, "MOBISCOUT_LOGIN_MISSING": None}


def test_the_python_kits_env_reader_reads_every_value_back(tmp_path):
    from framework.codegen.emitters._python_common import DOTENV_CODE

    (tmp_path / ".env").write_bytes(_hand_env().encode("utf-8"))
    scope: dict = {"__file__": str(tmp_path / "python_pytest" / "test_x.py")}  # the kit root's .env, above
    exec(DOTENV_CODE, scope)  # noqa: S102 - our own generated helper
    assert {name: scope["_dotenv"](name) for name in _EXPECTED} == _EXPECTED


@pytest.mark.parametrize("language", ["js", "java", "kotlin"])
def test_each_kit_languages_env_reader_reads_every_value_back(tmp_path, language):
    # The same reader in every language a kit is written in, run by that language from a target
    # folder below the kit root that holds the .env.
    import base64
    import shutil
    import subprocess

    from framework.codegen.emitters import _java_common, _js_common, _kotlin_common

    (tmp_path / ".env").write_bytes(_hand_env().encode("utf-8"))
    target = tmp_path / "target"
    target.mkdir()
    names = ", ".join(f'"{n}"' for n in _EXPECTED)
    if language == "js":
        tool = shutil.which("node")
        source = target / "env.js"
        source.write_text(
            _js_common.DOTENV_CODE + f"console.log([{names}].map(n => {{ const v = dotenv(n); "
            "return v === undefined ? '-' : Buffer.from(v, 'utf8').toString('base64'); }).join(','));\n",
            encoding="utf-8",
        )
        command = [tool, str(source)]
    elif language == "java":
        tool = shutil.which("java")
        source = tmp_path / "Env.java"
        source.write_text(
            "class Env {\n" + _java_common.DOTENV_CODE + "public static void main(String[] a) {\n"
            "    StringBuilder out = new StringBuilder();\n"
            f"    for (String n : new String[]{{{names}}}) {{\n"
            "        String v = dotenv(n);\n"
            '        out.append(out.length() > 0 ? "," : "").append(v == null ? "-" : '
            "java.util.Base64.getEncoder().encodeToString(v.getBytes(java.nio.charset.StandardCharsets.UTF_8)));\n"
            "    }\n    System.out.println(out);\n}\n}\n",
            encoding="utf-8",
        )
        command = [tool, str(source)]  # the single-file source launcher
    else:
        tool = shutil.which("kotlinc")
        source = tmp_path / "env.kts"
        source.write_text(
            _kotlin_common.DOTENV_CODE + f'println(listOf({names}).joinToString(",") {{ n -> dotenv(n)?.let {{ '
            'java.util.Base64.getEncoder().encodeToString(it.toByteArray(Charsets.UTF_8)) } ?: "-" })\n',
            encoding="utf-8",
        )
        command = [tool, "-script", str(source)]
    if tool is None:
        pytest.skip(f"no {language} toolchain")
    proc = subprocess.run(command, cwd=target, capture_output=True, text=True, timeout=300)
    assert proc.returncode == 0, proc.stderr
    got = proc.stdout.strip().splitlines()[-1].split(",")
    read = {n: None if v == "-" else base64.b64decode(v).decode("utf-8") for n, v in zip(_EXPECTED, got)}
    assert read == _EXPECTED
