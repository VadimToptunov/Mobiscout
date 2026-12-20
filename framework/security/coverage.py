"""What a source check did not read, counted by language.

A check that read no file of a language says nothing about the code in it. Each source command
lists the files of a programming language it has no rules for ("191 .dart files (Dart)"), so
"no findings" is never taken for "nothing to find" in code that was never read.
"""

from collections import Counter
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Tuple

# Source-code extension -> language. Only programming languages: a config or data file that a
# check does not read is not code left unread.
SOURCE_LANGUAGES: Dict[str, str] = {
    ".dart": "Dart",
    ".kt": "Kotlin",
    ".java": "Java",
    ".swift": "Swift",
    ".m": "Objective-C",
    ".mm": "Objective-C++",
    ".h": "C/Objective-C header",
    ".c": "C",
    ".cc": "C++",
    ".cpp": "C++",
    ".py": "Python",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".html": "HTML",
    ".cs": "C#",
    ".go": "Go",
    ".rs": "Rust",
}


def files_under(path: Path) -> List[Path]:
    """The files a check given ``path`` walks: the file itself, or every file under the directory."""
    return [path] if path.is_file() else [p for p in path.rglob("*") if p.is_file()]


def split_by_reads(files: Iterable[Path], reads: Callable[[Path], bool]) -> Tuple[int, Dict[str, int]]:
    """``(files read, {extension: count})``: how many of ``files`` the check ``reads``, and the
    source files of each language it does not read (most first)."""
    read = 0
    unread: Counter = Counter()
    for path in files:
        if reads(path):
            read += 1
        elif path.suffix.lower() in SOURCE_LANGUAGES:
            unread[path.suffix.lower()] += 1
    return read, dict(sorted(unread.items(), key=lambda item: (-item[1], item[0])))


def describe(unread: Dict[str, int]) -> List[str]:
    """``["191 .dart files (Dart)", ...]`` for the counts :func:`split_by_reads` returns."""
    return [f"{n} {ext} file{'' if n == 1 else 's'} ({SOURCE_LANGUAGES[ext]})" for ext, n in unread.items()]
