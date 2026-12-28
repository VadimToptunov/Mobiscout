"""
`mobiscout crawl` — point at a running app, get a full test kit.

Autonomously crawls the app on a connected device (via adb), then writes the
artifacts a tester needs: a per-screen element inventory (Markdown + JSON), an
accessibility report, and runnable test code in the chosen language(s).
"""

from pathlib import Path
import os
from typing import TYPE_CHECKING, List, Optional, Tuple

if TYPE_CHECKING:
    from framework.crawler.waypoints import Waypoint

import click

from framework.cli.rich_output import print_error, print_header, print_info, print_success, print_warning
from framework.utils.logger import get_logger

logger = get_logger(__name__)


def _stop_managed_appium(crawl_driver: object) -> None:
    """Stop the Appium server Mobiscout auto-started for this crawl, if any.

    build_crawl_driver attaches the process it launched (see ensure_appium) to the
    driver as ``_managed_appium``; a crawl over a user's own running server leaves it
    unset, so this is a best-effort no-op there."""
    managed = getattr(crawl_driver, "_managed_appium", None)
    if managed is not None:
        try:
            managed.stop()
        except Exception:  # noqa: BLE001 — teardown must never mask the crawl's own outcome
            pass


# Words that mark a text field as the one-time-code box (what waypoints._totp types into),
# matched as whole words of its text/desc/id — and the words that make a "code" field some
# other code (postal, promo, dialling, bank sort code, card security code).
_OTP_FIELD_HINTS = ("otp", "totp", "code", "passcode", "one-time", "one time", "verification",
                    "pin", "token", "mfa", "2fa", "twofa")  # fmt: skip
_NOT_OTP_HINTS = ("zip", "post", "postal", "promo", "coupon", "voucher", "discount", "gift", "referral", "invite",
                  "country", "dial", "area", "sort", "swift", "bank", "branch", "card", "cvv", "cvc")  # fmt: skip


def _gate_waypoints(
    login_user: Optional[str],
    login_password: Optional[str],
    login_submit: str,
    otp_secret: Optional[str],
    otp_submit: str,
) -> List["Waypoint"]:
    """The gate-passing waypoints for a crawl, in the order the crawler must pass them.

    A gated app is the normal case in this tool's target niche, and without credentials a
    crawl of one yields exactly its sign-in screen. A password is one gate; a one-time code
    is a SECOND, because the crawler chains waypoints and passes each screen in turn.

    Secrets are read from the environment when the flag is omitted, so they need not appear
    in a command line (and from there in shell history or a CI log).

    Returns Waypoint objects, not the config dicts the daemon accepts: AppCrawler reads
    ``.when``/``.action`` off them, and handing it dicts silently ends the crawl on its very
    first screen (a dict has no such attributes) — a gated app then yields only its sign-in
    screen, which is exactly what asking for credentials was meant to avoid.
    """
    from framework.crawler.waypoints import Waypoint

    user = login_user or os.environ.get("MOBISCOUT_LOGIN_USER")
    if not user:
        return []
    password = login_password or os.environ.get("MOBISCOUT_LOGIN_PASSWORD", "")
    gates = [
        # A sign-in form has a masked field; matching any text field typed the username
        # and password into OTP boxes, search bars and chat composers.
        Waypoint(
            when={"has_password": True},
            action="fill",
            data={"fields": {"user": user, "password": password}, "submit": login_submit or "log in"},
        )
    ]
    secret = otp_secret or os.environ.get("MOBISCOUT_OTP_SECRET")
    if secret:
        gates.append(
            Waypoint(
                when={"input_hint": _OTP_FIELD_HINTS, "input_hint_not": _NOT_OTP_HINTS},
                action="totp",
                data={"secret": secret, "submit": otp_submit or "verify"},
            )
        )
    return gates


def _installed_namespace(platform: str, device: Optional[str], package: str, targets: str) -> Optional[str]:
    """Where the Espresso kit imports R from, read off the installed app (its build may add an
    applicationIdSuffix the R package lacks); None when no Espresso kit is wanted or no device is
    named."""
    if platform != "android" or not device or "kotlin_espresso" not in [t.strip() for t in targets.split(",")]:
        return None
    from framework.devices.app_metadata import r_package_on_device

    return r_package_on_device(device, package)


@click.command()
@click.option("--package", required=True, help="App under test: Android package or iOS bundle id")
@click.option(
    "--platform",
    type=click.Choice(["android", "ios"]),
    default="android",
    show_default=True,
    help="android crawls over adb; ios crawls over an Appium/XCUITest session",
)
@click.option(
    "--driver",
    type=click.Choice(["adb", "appium"]),
    default="adb",
    show_default=True,
    help="Android UI backend: adb (no server) or an Appium/UiAutomator2 session (real devices, cloud)",
)
@click.option("--serial", default=None, help="adb device serial (Android/adb; default: the only connected device)")
@click.option("--udid", default=None, help="Device/simulator UDID for an Appium session")
@click.option("--device-name", default=None, help="Device name for the Appium session")
@click.option("--server", default="http://localhost:4723", show_default=True, help="Appium server URL")
@click.option("--cap", "caps", multiple=True, help="Extra Appium capability KEY=VALUE (repeatable; e.g. cloud grids)")
@click.option("--output", default="crawl-kit", help="Output directory for the artifacts")
@click.option("--targets", default="python_pytest", help="Comma-separated codegen targets for the tests")
@click.option("--app-activity", default=None, help="Android entry activity (for the generated test setup)")
@click.option(
    "--style",
    type=click.Choice(["pom", "flat"]),
    default="pom",
    show_default=True,
    help="pom = a test framework (page objects, base test/fixtures, tests); flat = standalone test files",
)
@click.option(
    "--scaffold",
    is_flag=True,
    help="Also write a runnable project shell (deps + runner config + README) around the tests",
)
@click.option("--max-steps", default=40, show_default=True, help="Crawl step budget")
@click.option("--max-depth", default=8, show_default=True, help="Crawl depth budget")
@click.option(
    "--max-novelty-gap",
    default=25,
    show_default=True,
    help="Steps in a row without a new screen before the crawl stops (0 turns it off)",
)
@click.option(
    "--allow-destructive",
    is_flag=True,
    help="Let the crawler tap destructive/financial actions (Pay/Buy/Transfer/Send/Delete/Confirm) to reach "
    "the screens behind them. Only for throwaway sandbox/test apps — never a real app with real data. "
    "Session-enders (Logout) stay blocked regardless.",
)
@click.option(
    "--launch-arg",
    "launch_args",
    multiple=True,
    help="iOS launch argument passed to the app on start (repeatable) — e.g. "
    "--launch-arg -MyAppStartUnlocked --launch-arg 1 to skip a login gate",
)
@click.option(
    "--assert-values",
    "assert_values",
    is_flag=True,
    default=False,
    help="Also pin observed text values (assert element.text == captured value) in the generated state "
    "tests — for deterministic/seeded apps; off by default.",
)
@click.option(
    "--record-events",
    "record_events",
    default=None,
    type=click.Path(),
    help="Also record the crawl as a queryable event session (SQLite). Off by default so it "
    "never affects crawl speed — events are derived after the crawl. Query with `mobiscout events`.",
)
@click.option(
    "--uninstall-after",
    "uninstall_after",
    is_flag=True,
    default=False,
    help="After a successful crawl, uninstall the app from the device (adb uninstall / simctl "
    "uninstall). Off by default; a failed uninstall only warns and never fails the crawl.",
)
@click.option(
    "--capture-network",
    "capture_network",
    is_flag=True,
    default=False,
    help="Capture the app's HTTP traffic during the crawl (runs mitmproxy's mitmdump; Android "
    "is routed automatically) and generate API contract tests from it — no separate HAR needed. "
    "The capture is kept as <output>/network.har.",
)
@click.option(
    "--har",
    default=None,
    type=click.Path(exists=True, dir_okay=False),
    help="Proxy capture (HAR) from the same session: also generate API contract tests for the "
    "endpoints the app called, alongside the UI tests.",
)
@click.option(
    "--fuzz",
    "fuzz",
    is_flag=True,
    default=False,
    help="Also generate opt-in fuzz tests: submit adversarial inputs (empty / overflow / "
    "unicode+emoji / injection / format-string) to each form and assert the app handles "
    "them without crashing or advancing. Off by default.",
)
@click.option(
    "--diff",
    "diff",
    is_flag=True,
    default=False,
    help="Diff-aware regeneration: compare this crawl against a baseline manifest (a prior "
    "kit's manifest.json) and write CHANGES.md listing added/changed/removed tests. Records "
    "manifest.json so the next crawl can diff. Off by default.",
)
@click.option(
    "--baseline",
    "baseline",
    default=None,
    type=click.Path(exists=False),
    help="With --diff: the prior kit directory (or manifest.json) to diff against. Defaults to "
    "the output directory's existing manifest.json (i.e. diff against the last kit written there).",
)
@click.option(
    "--only-changed",
    "only_changed",
    is_flag=True,
    default=False,
    help="With --diff: emit tests only for the added+changed cases (the delta), not the whole "
    "app. The generated kit then contains ONLY those tests — unchanged tests are not written "
    "(flat files are overwritten). The baseline manifest still records the full case set. "
    "Off by default.",
)
@click.option(
    "--login-user",
    "login_user",
    default=None,
    help="Username for the app's sign-in gate. With it the crawl fills the first screen that "
    "has text fields, submits, and maps the app BEHIND the login instead of stopping at it. "
    "Without it a gated app yields only its sign-in screen.",
)
@click.option(
    "--login-password",
    "login_password",
    default=None,
    help="Password for --login-user. Prefer the MOBISCOUT_LOGIN_PASSWORD environment variable: "
    "a password on the command line lands in your shell history.",
)
@click.option(
    "--login-submit",
    "login_submit",
    default="log in",
    show_default=True,
    help="Visible label of the sign-in button to tap after filling the credentials.",
)
@click.option(
    "--otp-secret",
    "otp_secret",
    default=None,
    help="Base32 TOTP secret (from the authenticator enrolment) for a one-time-code gate AFTER "
    "the password — the usual second step in a banking app. The code is computed locally. "
    "Prefer the MOBISCOUT_OTP_SECRET environment variable, for the same reason as the password.",
)
@click.option(
    "--otp-submit",
    "otp_submit",
    default="verify",
    show_default=True,
    help="Visible label of the button that submits the one-time code.",
)
def crawl(
    package: str,
    platform: str,
    driver: str,
    serial: Optional[str],
    udid: Optional[str],
    device_name: Optional[str],
    server: str,
    caps: Tuple[str, ...],
    output: str,
    targets: str,
    app_activity: Optional[str],
    style: str,
    scaffold: bool,
    max_steps: int,
    max_depth: int,
    max_novelty_gap: int,
    allow_destructive: bool,
    login_user: Optional[str],
    login_password: Optional[str],
    login_submit: str,
    otp_secret: Optional[str],
    otp_submit: str,
    launch_args: Tuple[str, ...],
    assert_values: bool,
    record_events: Optional[str],
    uninstall_after: bool,
    har: Optional[str],
    capture_network: bool,
    fuzz: bool,
    diff: bool,
    baseline: Optional[str],
    only_changed: bool,
) -> None:
    """
    Crawl a running app and export an element inventory + tests.

    Android over adb (default) or over an Appium/UiAutomator2 session
    (--driver appium, which unlocks real devices and cloud grids via --cap), and
    iOS over an Appium/XCUITest session.

    \b
    Examples:
        mobiscout crawl --package com.example.app --targets python_pytest,java_testng
        mobiscout crawl --package com.example.app --driver appium --udid <UDID>
        mobiscout crawl --platform ios --package com.apple.Preferences --udid <UDID>
    """
    from framework.cli.crawl_service import (
        CrawlServiceError,
        build_crawl_driver,
        ensure_foreground,
        uninstall_app,
        write_kit,
    )
    from framework.crawler import AppCrawler
    from framework.crawler.network_capture import NetworkCaptureError
    from framework.crawler.pipeline import network_capture_for
    from framework.crawler.classify import ensure_model

    print_header("🕷️  Crawling app", f"{package} ({platform})")

    # Provision the element-classification model (trains from synthetic data in
    # ~1s on first run, then cached). Never fatal: falls back to the heuristic.
    if ensure_model() is None:
        print_info("Element typing: using the rule heuristic (ML model unavailable).")

    extra_caps = dict(c.split("=", 1) for c in caps if "=" in c)
    try:
        crawl_driver, appium_session = build_crawl_driver(
            package=package,
            platform=platform,
            driver=driver,
            serial=serial,
            udid=udid,
            device_name=device_name,
            server=server,
            extra_caps=extra_caps,
            launch_args=launch_args,
            app_activity=app_activity,
        )
    except CrawlServiceError as e:
        print_error(str(e))
        raise click.Abort()

    # Get the app to the foreground (launching it ourselves if the device left it
    # behind), so a capricious device doesn't need a manual pre-launch every time.
    check = ensure_foreground(crawl_driver, package, platform)
    if check.launched:
        print_info(f"App '{package}' was not in the foreground (found '{check.found}') — launched it.")
    if not check.ok:
        print_error(
            f"App '{package}' is not in the foreground (found '{check.current}'). Launch it first: {check.hint}"
        )
        if appium_session:
            appium_session.quit()
        _stop_managed_appium(crawl_driver)
        raise click.Abort()

    if allow_destructive:
        print_info("Sandbox mode: destructive/financial actions are tappable (Logout stays blocked).")

    try:
        # Record the activity the app is actually running, while it is on screen. The kit
        # needs it for appActivity: left unset, Appium resolves the launcher itself, and an
        # app that declares more than one launcher entry (a debug build shipping LeakCanary,
        # say) resolves to Android's chooser — not launchable, so every generated test errors
        # out before it starts. An explicit --app-activity always wins.
        if not app_activity:
            detect = getattr(crawl_driver, "current_activity", None)
            if callable(detect):
                app_activity = detect(package) or None
        capture_config = {
            "capture_network": capture_network,
            "output": output,
            "platform": platform,
            "serial": serial,
            "udid": udid,
        }
        with network_capture_for(capture_config) as capture:
            if capture is not None and capture.instructions:
                print_warning(capture.instructions)
            result = AppCrawler(
                crawl_driver,
                package,
                max_steps=max_steps,
                max_depth=max_depth,
                max_novelty_gap=max_novelty_gap,
                allow_destructive=allow_destructive,
                waypoints=_gate_waypoints(login_user, login_password, login_submit, otp_secret, otp_submit),
                relaunch_on_start=True,  # a cold start, so the entry is the same each run
            ).crawl()
        if capture is not None:
            har = har or capture.captured
            print_info(f"Network capture: {capture.captured or 'no HTTP traffic captured'}")
    except NetworkCaptureError as e:
        print_error(str(e))
        raise click.Abort()
    finally:
        if appium_session:
            appium_session.quit()
        _stop_managed_appium(crawl_driver)
    # An installed Flutter app on Android 14 names no Flutter class in its dump: ask the device.
    from framework.crawler import flutter_detect

    if platform == "android" and (serial or udid) and flutter_detect.flutter_on_device(serial or udid, package):
        result = flutter_detect.as_flutter(result)
    namespace = _installed_namespace(platform, serial or udid, package, targets)
    # A crawl that died on a device failure kept its partial map — report it as partial,
    # not as a finished discovery whose counts describe the app.
    if getattr(result, "ended_early", None):
        print_warning(
            f"Crawl ended early ({result.ended_early}). "
            f"Partial map: {len(result.screens)} screen(s), {len(result.transitions)} transition(s)"
        )
    else:
        print_success(f"Discovered {len(result.screens)} screen(s), {len(result.transitions)} transition(s)")

    # Opt-in: persist the crawl as a queryable event session. Derived from the
    # finished result, so it adds nothing to crawl latency.
    if record_events:
        import uuid

        from framework.storage.crawl_recorder import record_crawl_session

        session_id = f"{package}-{uuid.uuid4().hex[:8]}"
        n_events = record_crawl_session(result, record_events, session_id, package=package, platform=platform)
        print_info(f"Recorded {n_events} event(s) as session '{session_id}' in {record_events}")

    report = write_kit(
        result=result,
        output=output,
        package=package,
        targets=targets,
        style=style,
        scaffold=scaffold,
        server=server,
        app_activity=app_activity,
        launch_args=launch_args,
        assert_values=assert_values,
        har=har,
        fuzz=fuzz,
        diff=diff,
        baseline=baseline,
        only_changed=only_changed,
        udid=udid,
        namespace=namespace,
    )
    for line in report.info:
        print_info(line)
    for warning in report.warnings:
        print_error(warning)

    print_success(f"Kit written to {Path(output).absolute()}")
    logger.info(f"Crawl kit for {package}: {len(result.screens)} screens -> {output}")

    # Opt-in cleanup: remove the app from the device now the crawl succeeded. A
    # failed uninstall is a warning only — it must never fail an otherwise-good run.
    if uninstall_after:
        ok, message = uninstall_app(platform=platform, package=package, serial=serial, udid=udid)
        if ok:
            print_info(message)
        else:
            print_warning(message)
