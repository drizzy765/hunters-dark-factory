#!/usr/bin/env python3
"""Credential scan over a repository.

Applies the same credential shapes and the same file-selection rules as the
kickoff harness (`harness/check.py::SECRETS` and `_credentials`), so a clean
result here matches the offline check's credential half. It prints the file and
the shape name, never the matched text.

Usage:
    python tools/credential_scan.py [PATH ...] [--json]

With no PATH it scans this repository root. A directory is walked recursively,
skipping the harness's SKIP_DIRS (`.git`, `node_modules`, `__pycache__`,
`.venv`, ...). Exit status: 0 clean, 1 problems found, 2 bad path.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

# Identical to harness/check.py::SECRETS.
SECRETS: tuple[tuple[str, str], ...] = (
    ("bearer-token", r"(?i)\bbearer\s+(?=[A-Za-z0-9._\-]*\d)[A-Za-z0-9._\-]{20,}"),
    ("api-key", r"\bsk-[A-Za-z0-9._\-]{16,}"),
    ("aws-access-key", r"\bAKIA[0-9A-Z]{16}\b"),
    ("github-token", r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    ("env-assignment", r"(?i)\b[A-Z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD)\s*=\s*\S+"),
    ("url-credentials", r"""(?<=://)[^/\s:@"'\\]+:(?!\[redacted\]@)[^/\s@"'\\]+(?=@)"""),
)
TEXT_SUFFIXES = {".md", ".py", ".txt", ".json", ".jsonl", ".yml", ".yaml", ".toml",
                 ".env", ".cfg", ".ini", ".js", ".ts", ".sh", ".go", ".rb", ".rs", ".java"}
TEXT_NAMES = {"Dockerfile", ".env", ".envrc", "Makefile"}
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "target", "dist"}
CONFIG_ONLY = {"env-assignment"}
CONFIG_SUFFIXES = {".env", ".yml", ".yaml", ".toml", ".cfg", ".ini"}
ROOM = "room.json"
STAGE_ROOM = re.compile(r"^room-([1-4])\.json$")


def text_files(root: Path):
    """(path, path relative to root) for every text file the harness check reads."""
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if (path.is_file() and not SKIP_DIRS & set(relative.parts)
                and (path.suffix.lower() in TEXT_SUFFIXES or path.name in TEXT_NAMES)):
            yield path, relative


def scan_file(path: Path, relative: Path) -> str | None:
    """Return the harness-worded problem for one file, or None when clean."""
    rel = relative.as_posix()
    config = ((path.suffix.lower() in CONFIG_SUFFIXES or path.name in TEXT_NAMES)
              and rel != ROOM and not STAGE_ROOM.match(rel))
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return None
    for name, pattern in SECRETS:
        if name in CONFIG_ONLY and not config:
            continue
        if re.search(pattern, text):
            article = "an" if name[0] in "aeiou" else "a"
            return (f"{rel} looks like it holds {article} {name}. This repository is "
                    "public: remove it, rotate the credential, and rewrite the history "
                    "that carried it")
    return None


def scan_roots(roots: list[Path]) -> tuple[int, list[dict[str, str]]]:
    scanned = 0
    problems: list[dict[str, str]] = []
    for root in roots:
        if root.is_file():
            if root.suffix.lower() in TEXT_SUFFIXES or root.name in TEXT_NAMES:
                scanned += 1
                message = scan_file(root, Path(root.name))
                if message:
                    problems.append({"file": str(root), "shape": message.split(" holds ")[-1]
                                     .split(".")[0], "message": message})
            continue
        for path, relative in text_files(root):
            scanned += 1
            message = scan_file(path, relative)
            if message:
                problems.append({"file": str(relative), "shape": message.split(" holds ")[-1]
                                 .split(".")[0], "message": message})
    return scanned, problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("paths", nargs="*", help="files or directories to scan "
                        "(default: this repository root)")
    parser.add_argument("--json", action="store_true", help="emit a JSON report")
    args = parser.parse_args(argv)
    roots = [Path(p).expanduser().resolve() for p in (args.paths or [str(REPO_ROOT)])]
    for root in roots:
        if not root.exists():
            print(f"credential scan: {root} does not exist", file=sys.stderr)
            return 2
    scanned, problems = scan_roots(roots)
    if args.json:
        print(json.dumps({"scanned_files": scanned, "problems": problems,
                          "ok": not problems}, indent=2))
    else:
        for item in problems:
            print(item["message"])
        if problems:
            print(f"credential scan: FAILED — {len(problems)} problem(s) in "
                  f"{len({p['file'] for p in problems})} file(s), {scanned} text file(s) scanned")
        else:
            print(f"credential scan: OK — 0 problem(s), {scanned} text file(s) scanned")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
