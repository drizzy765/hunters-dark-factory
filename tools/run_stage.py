#!/usr/bin/env python3
"""Run kickoff harness stages in isolated mode (or host mode when asked).

Thin, track-agnostic wrapper around `python -m harness run` from the kickoff
checkout. It never edits harness output: every run goes to a fresh output
directory, and the harness itself writes `report.json` / `summary.json`.

Typical use from the result repository:
    python tools/run_stage.py --track exposure --repo /abs/result --stage 1
    python tools/run_stage.py --track exposure --repo /abs/result --stage 3 \\
        --out ../band-work/checks/s3-01
    python tools/run_stage.py --track exposure --repo /abs/result --all

Defaults: --mode isolated, output under `<repo parent>/checks/<track>-s<N>-<utc>-<rand>`.
Pass --mode host only while iterating; isolated is how judging runs.
Exit status is the harness's exit status.
"""
from __future__ import annotations

import argparse
import datetime
import os
import secrets
import shlex
import string
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CHECKOUT_NAMES = ("starfield-buildathon-2026", "challenge", "kickoff")


def is_checkout(path: Path) -> bool:
    return (path / "harness" / "cli.py").is_file() and (path / "challenges").is_dir()


def find_checkout(explicit: str | None) -> Path | None:
    if explicit:
        candidate = Path(explicit).expanduser().resolve()
        return candidate if is_checkout(candidate) else None
    env = os.environ.get("DARK_FACTORY_CHALLENGE_ROOT")
    if env:
        candidate = Path(env).expanduser().resolve()
        if is_checkout(candidate):
            return candidate
    bases: list[Path] = []
    for start in (REPO_ROOT, Path.cwd()):
        bases.extend([start, *start.parents])
    seen: set[Path] = set()
    for base in bases:
        for name in CHECKOUT_NAMES:
            candidate = (base / name).resolve()
            if candidate in seen:
                continue
            seen.add(candidate)
            if is_checkout(candidate):
                return candidate
    return None


def fresh_out_dir(checks_root: Path, label: str) -> Path:
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    suffix = "".join(secrets.choice(string.ascii_lowercase + string.digits) for _ in range(4))
    candidate = checks_root / f"{label}-{stamp}-{suffix}"
    counter = 1
    while candidate.exists():
        candidate = checks_root / f"{label}-{stamp}-{suffix}-{counter}"
        counter += 1
    return candidate


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--track", required=True, help="track name in the kickoff checkout")
    parser.add_argument("--repo", required=True, help="result repository path")
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--stage", choices=("1", "2", "3", "4"),
                           help="stage folder to build and check (plus earlier suites)")
    selection.add_argument("--all", action="store_true", help="build and check every stage folder")
    parser.add_argument("--mode", choices=("isolated", "host"), default="isolated",
                        help="harness mode (default: isolated)")
    parser.add_argument("--out", default=None, help="fresh output directory (must not exist)")
    parser.add_argument("--checks-root", default=None,
                        help="parent for generated --out directories (default: <repo>/../checks)")
    parser.add_argument("--challenge-root", default=None, help="kickoff checkout path")
    parser.add_argument("--python", default=sys.executable, help="Python interpreter")
    args = parser.parse_args(argv)

    checkout = find_checkout(args.challenge_root)
    if checkout is None:
        print("run_stage: cannot find the kickoff checkout; pass --challenge-root <path> "
              "or set DARK_FACTORY_CHALLENGE_ROOT", file=sys.stderr)
        return 2
    if not (checkout / "challenges" / args.track / "test").is_dir():
        print(f"run_stage: {checkout} has no track {args.track!r}", file=sys.stderr)
        return 2
    repo = Path(args.repo).expanduser().resolve()
    if not repo.is_dir():
        print(f"run_stage: result repository {repo} does not exist", file=sys.stderr)
        return 2
    if args.stage and not (repo / f"stage-{args.stage}").is_dir():
        print(f"run_stage: {repo / ('stage-' + args.stage)} does not exist", file=sys.stderr)
        return 2
    if args.out:
        out_path = Path(args.out).expanduser().resolve()
    else:
        checks_root = (Path(args.checks_root).expanduser().resolve() if args.checks_root
                       else repo.parent / "checks")
        label = f"{args.track}-all" if args.all else f"{args.track}-s{args.stage}"
        out_path = fresh_out_dir(checks_root, label)
    if out_path.exists():
        print(f"run_stage: {out_path} already exists; harness refuses existing output "
              "directories (preserve earlier evidence with a new name)", file=sys.stderr)
        return 2

    command = [args.python, "-m", "harness", "run", "--track", args.track,
               "--repo", str(repo)]
    if args.all:
        command.append("--all")
    else:
        command.extend(["--stage", args.stage])
    command.extend(["--mode", args.mode, "--out", str(out_path)])
    print(f"$ {shlex.join(command)}")
    print(f"cwd: {checkout}")
    sys.stdout.flush()
    completed = subprocess.run(command, cwd=str(checkout), check=False)
    report = out_path / ("summary.json" if args.all else "report.json")
    if report.is_file():
        print(f"report: {report}")
    return completed.returncode


if __name__ == "__main__":
    raise SystemExit(main())
