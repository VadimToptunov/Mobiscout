"""
The launch arguments a crawl started the app with, in the shape each Appium driver takes them.

A crawl records them as one list of strings: on iOS the app's process arguments
(``-StartUnlocked YES``), on Android the ``am start`` options the crawler appended to its launch
(``--es START_UNLOCKED true``). A kit must pass them both when its session opens and on every
relaunch between tests, or the app opens on the screen they let the crawl skip (a sign-in gate).

* iOS: the ``appium:processArguments`` capability, then ``mobile: launchApp`` with ``arguments``.
* Android: the ``appium:optionalIntentArguments`` capability (the ``am start`` options as one
  string), then ``mobile: startActivity`` with ``extras`` — the intent extras among them, as
  ``[type, key, value]`` triples (``[type, key]`` for a null extra). UiAutomator2 driver docs,
  ``mobile: startActivity``; the types are ``am start``'s ``--e<type>`` suffixes.
"""

from __future__ import annotations

from typing import List, Sequence, Tuple

# `am start --e<type> KEY VALUE` suffixes that `mobile: startActivity` extras accept. `sn` (a
# null string) takes a key only.
_EXTRA_TYPES = frozenset({"s", "z", "i", "l", "f", "u", "cn", "ia", "ial", "la", "lal", "fa", "fal", "sa", "sal"})


def _split(launch_args: Sequence[str]) -> Tuple[List[List[str]], List[str]]:
    """The intent extras among Android launch arguments, and the options that are not extras."""
    args = list(launch_args)
    extras: List[List[str]] = []
    other: List[str] = []
    i = 0
    while i < len(args):
        kind = "s" if args[i] == "-e" else args[i][3:] if args[i].startswith("--e") else ""
        if kind == "sn" and i + 1 < len(args):
            extras.append(["sn", args[i + 1]])
            i += 2
        elif kind in _EXTRA_TYPES and i + 2 < len(args):
            extras.append([kind, args[i + 1], args[i + 2]])
            i += 3
        else:
            other.append(args[i])
            i += 1
    return extras, other


def intent_extras(launch_args: Sequence[str]) -> List[List[str]]:
    """Android launch arguments' intent extras (``--es KEY VALUE``, ``-e``, ``--ez``, ``--esn KEY``,
    ...) as ``mobile: startActivity`` ``extras``: ``[type, key, value]`` (``[type, key]`` for ``sn``)."""
    return _split(launch_args)[0]


def non_extra_args(launch_args: Sequence[str]) -> List[str]:
    """The Android launch arguments that are not intent extras (``-d URI``, ``-f FLAGS``, ...):
    the session's ``optionalIntentArguments`` carries them, a ``mobile: startActivity`` relaunch
    does not."""
    return _split(launch_args)[1]
