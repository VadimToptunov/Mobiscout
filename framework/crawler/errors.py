"""Crawler driver error type.

Drivers (adb, Appium) talk to a live device over flaky I/O: adb round-trips and
Appium calls hang or fail intermittently (a busy ``uiautomator`` service, a
momentary socket stall, a device mid-animation). A driver raises
``CrawlerDriverError`` for a transient failure that outlived its own retries, so
the crawl loop can end gracefully — keeping the screens gathered so far — instead
of crashing and losing the whole run to a single hiccup.
"""

from __future__ import annotations

from typing import Sequence


class CrawlerDriverError(RuntimeError):
    """A driver command failed to reach the device after exhausting its retries.

    Raised by concrete drivers (e.g. :class:`AdbCrawlerDriver`) so callers can
    distinguish a transient device/transport failure from a programming error and
    degrade gracefully rather than propagate a raw ``subprocess.TimeoutExpired``.
    """


class SystemAlertError(CrawlerDriverError):
    """A system alert is over the app and the crawl may tap none of its buttons (see
    obstacles.system_alert_button). Every tap would land on the alert, not the app, so the crawl
    ends here rather than record taps that went nowhere. ``title``: the alert's first line."""

    def __init__(self, title: str, buttons: Sequence[str]) -> None:
        super().__init__(f"the system alert \u201c{title}\u201d stayed over the app (buttons: {', '.join(buttons)})")
        self.title = title
