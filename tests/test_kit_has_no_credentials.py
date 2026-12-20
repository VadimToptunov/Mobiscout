"""A kit never contains the sign-in the crawl used (device-free).

Kits are meant to be committed, so a password the crawl typed must not be written into one —
not into the tests, the feature files, the README, the reports or the summary the IDE gets.
Every target, in every style (flat, Page-Object, BDD) and as a cross-platform suite, is
generated from a crawl that signed in with sentinel values, and no file under the kit may
contain them. The tests read the values from the environment at run time instead, and the
README names the variables to set."""

import json
from dataclasses import asdict
from pathlib import Path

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
_POM = sorted({t for t in _FLAT if cross_platform_renderer(t)} | set(FRAMEWORK_ONLY_TARGETS))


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
    """login (user + masked password) -> one-time code -> home. Each submit advances; Back
    returns to the previous screen with what was typed still in its fields, as a real app's
    form keeps it — a username echoed on screen is crawl data too."""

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


def _assert_no_secret(out: Path, *summaries) -> None:
    files = [p for p in out.rglob("*") if p.is_file()]
    assert files
    leaks = [
        f"{p.relative_to(out)}: {s}" for p in files for s in _SECRETS if s.encode() in p.read_bytes()
    ]  # bytes: every file, whatever its encoding
    leaks += [f"summary: {s}" for summary in summaries for s in _SECRETS if s in json.dumps(summary, default=str)]
    assert not leaks, "the crawl's sign-in leaked into the kit:\n" + "\n".join(leaks)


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
    _assert_no_secret(tmp_path, summary)

    # The tests read them at run time instead, and the README says which to set.
    kit = "\n".join(p.read_text(encoding="utf-8") for p in tmp_path.rglob("*") if p.is_file() and p.suffix != ".png")
    readme = (tmp_path / "README.md").read_text(encoding="utf-8")
    if style == "flat":  # the Page-Object kits do not reproduce the sign-in yet (the scenario is skipped)
        assert "MOBISCOUT_LOGIN_PASSWORD" in kit
        assert "set `MOBISCOUT_LOGIN_USER` and `MOBISCOUT_LOGIN_PASSWORD`" in readme, readme
    for target in summary["targets"]:
        assert (tmp_path / target).is_dir()


def test_a_cross_platform_kit_holds_no_sign_in_either(tmp_path):
    crawls = _crawls()
    results = {}
    for platform, result in crawls.items():
        result.gated = {fp for fp in list(result.screens)[1:]}
        package = "com.x" if platform == "android" else "com.x.ios"
        results[platform] = (result, {"package": package, "platform": platform, "waypoints": _gates()})
    summary = build_cross_platform_kit(results, str(tmp_path), _POM)
    assert summary["targets"], summary
    _assert_no_secret(tmp_path, summary)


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
    assert "set `MOBISCOUT_LOGIN_USER` and `MOBISCOUT_LOGIN_PASSWORD` to the test account's values" in lines
    # Maestro does not read the environment: the command passes each one.
    assert (
        'maestro test -e MOBISCOUT_LOGIN_USER="$MOBISCOUT_LOGIN_USER" '
        '-e MOBISCOUT_LOGIN_PASSWORD="$MOBISCOUT_LOGIN_PASSWORD" maestro'
    ) in lines
    # Espresso runs on the device: an instrumentation argument.
    assert "-Pandroid.testInstrumentationRunnerArguments.MOBISCOUT_LOGIN_PASSWORD=..." in lines

    plain = "\n".join(_run_section(["android"], ["maestro"], [], {}, {}, None))
    assert "MOBISCOUT_LOGIN" not in plain and "maestro test maestro" in plain
