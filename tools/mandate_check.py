#!/usr/bin/env python3
"""Mandate genericity check.

Runs the same scan as the kickoff harness (`harness/vocabulary.py::SHAPES` and
`harness/check.py::_mandates`):

* each file in `mandates/` is scanned line by line for identifier-shaped tokens
  (paths, snake_case identifiers, hyphenated ids) that appear in the track's
  `vocabulary.json`;
* each mandate must carry `Harness:` and `Model:` lines;
* at least three mandate files must exist.

It is track-agnostic: the vocabulary comes from the kickoff checkout (or an
explicit `--vocabulary` JSON list). When the checkout is available the
harness's own `vocabulary` module is imported so the scan is byte-for-byte the
organizer scan; otherwise the identical shapes are used locally.

Usage:
    python tools/mandate_check.py --challenge-root /path/to/kickoff --track exposure
    python tools/mandate_check.py --vocabulary /path/to/vocabulary.json
    python tools/mandate_check.py            # auto-discovers a nearby checkout

Exit status: 0 clean, 1 problems found, 2 could not load the vocabulary.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

# Identical to harness/vocabulary.py::SHAPES.
SHAPES = (
    ("endpoint", re.compile(r"(?<![a-z0-9_])/[a-z][a-z0-9_]*(?:[/-][a-z0-9_{}]+)*")),
    ("identifier", re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b")),
    ("test id", re.compile(r"\b[a-z][a-z0-9]*(?:-[a-z0-9]+)+\b")),
)
SEAT_FIELDS = ("Harness", "Model")
# Folder names a kickoff checkout may have when it sits beside this repository.
CHECKOUT_NAMES = ("starfield-buildathon-2026", "challenge", "kickoff")
REPO_ROOT = Path(__file__).resolve().parent.parent


def terms_in(text: str):
    """(kind, term) for every identifier-shaped token in `text`, lowercased."""
    lowered = text.lower()
    for kind, pattern in SHAPES:
        for term in pattern.findall(lowered):
            yield kind, term


def _is_checkout(path: Path) -> bool:
    return (path / "harness" / "vocabulary.py").is_file() and (path / "challenges").is_dir()


def find_checkout(explicit: str | None) -> Path | None:
    """Locate the kickoff checkout: explicit flag, env var, then nearby names."""
    if explicit:
        candidate = Path(explicit).expanduser().resolve()
        return candidate if _is_checkout(candidate) else None
    env = os.environ.get("DARK_FACTORY_CHALLENGE_ROOT")
    if env:
        candidate = Path(env).expanduser().resolve()
        if _is_checkout(candidate):
            return candidate
    bases = []
    for start in (REPO_ROOT, Path.cwd()):
        bases.extend([start, *start.parents])
    seen = set()
    for base in bases:
        for name in CHECKOUT_NAMES:
            candidate = (base / name).resolve()
            if candidate in seen:
                continue
            seen.add(candidate)
            if _is_checkout(candidate):
                return candidate
    return None


def load_scanner(track: str, checkout: Path | None, vocabulary: str | None):
    """Return (terms_fn, distinctive_terms, source_description)."""
    if vocabulary:
        path = Path(vocabulary).expanduser().resolve()
        terms = tuple(json.loads(path.read_text(encoding="utf-8")))
        return terms_in, terms, str(path)
    if checkout is None:
        raise SystemExit(
            "mandate_check: cannot find the kickoff checkout. Pass --challenge-root "
            "<path>, set DARK_FACTORY_CHALLENGE_ROOT, or pass --vocabulary <json>.")
    # Prefer the organizer's own scanner when importable.
    sys.path.insert(0, str(checkout))
    try:
        from harness import vocabulary as harness_vocabulary  # type: ignore
    except Exception:  # pragma: no cover - fallback for stripped checkouts
        harness_vocabulary = None
    finally:
        try:
            sys.path.remove(str(checkout))
        except ValueError:
            pass
    if harness_vocabulary is not None:
        try:
            distinctive = tuple(harness_vocabulary.for_track(track))
            return (harness_vocabulary.terms_in, distinctive,
                    f"{checkout} (harness.vocabulary)")
        except FileNotFoundError:
            pass
    path = checkout / "challenges" / track / "vocabulary.json"
    if not path.is_file():
        known = ", ".join(sorted(
            p.name for p in (checkout / "challenges").iterdir() if p.is_dir()))
        raise SystemExit(
            f"mandate_check: {path} not found; tracks in this checkout: {known}")
    terms = tuple(json.loads(path.read_text(encoding="utf-8")))
    return terms_in, terms, str(path)


def check_mandates(folder: Path, track: str, terms_fn, distinctive) -> list[str]:
    """Return every problem, in the same wording as the harness check."""
    if not folder.is_dir():
        return [f"gate 1: {folder} is missing; every seat needs a mandate file"]
    files = sorted(folder.glob("*.md"))
    problems: list[str] = []
    if len(files) < 3:
        problems.append(
            f"gate 1: {len(files)} mandate file(s) in {folder.name}/; "
            "three or more distinct seats are required")
    for mandate in files:
        text = mandate.read_text(errors="replace")
        for field in SEAT_FIELDS:
            if not re.search(rf"(?im)^[-*_ \t]*{field}[*_ \t]*:[*_ \t]*[^*_\s]", text):
                problems.append(
                    f"gate 1: mandates/{mandate.name} has no `{field}:` line; "
                    f"say which {field.lower()} this seat runs")
    distinctive_set = set(distinctive)
    for mandate in files:
        text = mandate.read_text(errors="replace")
        seen: set[tuple[int, str]] = set()
        for number, line in enumerate(text.splitlines(), 1):
            for kind, term in terms_fn(line):
                if term in distinctive_set and (number, term) not in seen:
                    seen.add((number, term))
                    problems.append(
                        f"gate 4: mandates/{mandate.name}:{number} names the {track} "
                        f"problem with the {kind} `{term}`, rather than how your "
                        "factory works. Move track-specific detail into the task you "
                        "give the band in the room")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--mandates", default=str(REPO_ROOT / "mandates"),
                        help="mandates folder (default: ./mandates beside this repo)")
    parser.add_argument("--track", default="exposure",
                        help="track whose vocabulary is checked (default: exposure)")
    parser.add_argument("--challenge-root", default=None,
                        help="path to the kickoff checkout containing harness/ and challenges/")
    parser.add_argument("--vocabulary", default=None,
                        help="explicit vocabulary.json list; overrides --challenge-root")
    args = parser.parse_args(argv)

    checkout = None
    if args.vocabulary is None:
        if args.challenge_root and not _is_checkout(Path(args.challenge_root).expanduser().resolve()):
            print(f"mandate_check: {args.challenge_root} is not a kickoff checkout "
                  "(expected harness/vocabulary.py and challenges/)", file=sys.stderr)
            return 2
        checkout = find_checkout(args.challenge_root)
    terms_fn, distinctive, source = load_scanner(args.track, checkout, args.vocabulary)
    folder = Path(args.mandates).expanduser().resolve()
    files = sorted(folder.glob("*.md")) if folder.is_dir() else []
    problems = check_mandates(folder, args.track, terms_fn, distinctive)
    for problem in problems:
        print(problem)
    if problems:
        print(f"mandates check: FAILED — {len(problems)} problem(s) in {len(files)} "
              f"mandate file(s); vocabulary: {source} ({len(distinctive)} {args.track} terms)")
        return 1
    print(f"mandates check: OK — {len(files)} mandate file(s), 0 problem(s); "
          f"vocabulary: {source} ({len(distinctive)} {args.track} terms)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
