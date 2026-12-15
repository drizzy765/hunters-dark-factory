#!/usr/bin/env python3
"""Generic local-fitness sparring runner (release gate G6).

Plays the same seeded scenario against two service URLs -- a candidate and a
baseline (for example the specification's starting policy) -- scores each seed
with a pluggable scorer, and gates on the candidate beating the baseline on at
least N seeds and not regressing against an earlier report.

The runner knows nothing about any track or endpoint. The scenario simulator is
supplied at run time as an adapter module (`--adapter path/to/adapter.py` or an
importable module name) implementing:

    make_scenario(seed)              -> any scenario object (called once per seed)
    play(service_url, scenario)      -> mapping with numeric "loss" (or object.loss)
    score(candidate_loss, baseline_loss) -> number      # optional; default is
                                        # 100 * (baseline - candidate) / baseline,
                                        # clamped to 0..100, 0 when baseline <= 0
    audit(service_url, scenario, result)                # optional; raise on a
                                        # broken rule or misreported state

Seeds in --seeds are comma-separated; integer-looking seeds become ints, other
tokens stay strings so an adapter can encode profiles or labels itself.

Usage:
    python tools/sparring.py --candidate-url http://127.0.0.1:8080 \\
        --baseline-url http://127.0.0.1:8081 --adapter factory/adapters/stage2.py \\
        --seeds 7,11,19 --out checks/sparring-s2.json

Without --out the JSON report is printed to stdout. Exit status: 0 pass,
1 gate failed, 2 usage or adapter error.
"""
from __future__ import annotations

import argparse
import datetime
import importlib
import importlib.util
import json
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit


class AdapterError(RuntimeError):
    """The adapter cannot be loaded or broke the contract."""


def redact_url(url: str) -> str:
    """Drop any userinfo before writing a URL into a report."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    if not (parts.username or parts.password):
        return url
    host = parts.hostname or ""
    if parts.port:
        host += f":{parts.port}"
    return urlunsplit((parts.scheme, f"[redacted]@{host}", parts.path,
                       parts.query, parts.fragment))


def load_adapter(spec: str, role: str):
    path = Path(spec).expanduser()
    if spec.endswith(".py") or "/" in spec or "\\" in spec or path.exists():
        resolved = path.resolve()
        if not resolved.is_file():
            raise AdapterError(f"adapter file not found: {resolved}")
        name = f"_factory_{role}_adapter"
        module_spec = importlib.util.spec_from_file_location(name, resolved)
        if module_spec is None or module_spec.loader is None:
            raise AdapterError(f"cannot load adapter file: {resolved}")
        module = importlib.util.module_from_spec(module_spec)
        sys.modules[name] = module
        try:
            module_spec.loader.exec_module(module)
        except Exception as exc:
            raise AdapterError(f"adapter {resolved} failed to import: "
                               f"{type(exc).__name__}: {exc}") from exc
        return module
    try:
        return importlib.import_module(spec)
    except Exception as exc:
        raise AdapterError(f"cannot import adapter module {spec!r}: "
                           f"{type(exc).__name__}: {exc}") from exc


def parse_seeds(raw: str) -> list[int | str]:
    seeds: list[int | str] = []
    for token in raw.split(","):
        token = token.strip()
        if not token:
            continue
        if token.lstrip("-").isdigit():
            seeds.append(int(token))
        else:
            seeds.append(token)
    if not seeds:
        raise AdapterError("--seeds produced no seeds")
    return seeds


def extract_loss(result) -> float:
    loss = result.get("loss") if isinstance(result, Mapping) else getattr(result, "loss", None)
    if isinstance(loss, bool) or not isinstance(loss, (int, float)):
        raise AdapterError("play() must return a mapping with numeric 'loss' "
                           "(or an object with a numeric .loss attribute)")
    return float(loss)


def default_score(candidate_loss: float, baseline_loss: float) -> float:
    if baseline_loss <= 0:
        return 0.0
    return round(max(0.0, min(100.0, 100.0 * (baseline_loss - candidate_loss)
                               / baseline_loss)), 4)


def play_once(adapter, url: str, scenario) -> dict:
    started = time.monotonic()
    try:
        raw = adapter.play(url, scenario)
        if hasattr(adapter, "audit"):
            adapter.audit(url, scenario, raw)
        loss = extract_loss(raw)
        return {"loss": loss, "error": None,
                "seconds": round(time.monotonic() - started, 3)}
    except Exception as exc:  # noqa: BLE001 - adapter errors are recorded, not fatal
        return {"loss": None, "error": f"{type(exc).__name__}: {exc}"[:500],
                "seconds": round(time.monotonic() - started, 3)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--candidate-url", required=True)
    parser.add_argument("--baseline-url", required=True)
    parser.add_argument("--adapter", required=True,
                        help="adapter .py file or importable module name")
    parser.add_argument("--seeds", required=True, help="comma-separated seeds")
    parser.add_argument("--min-winning-seeds", type=int, default=2,
                        help="candidate must strictly beat baseline on this many seeds (default 2)")
    parser.add_argument("--previous-report", default=None,
                        help="earlier sparring JSON report; candidate must not regress per seed")
    parser.add_argument("--out", default=None, help="write JSON report here")
    args = parser.parse_args(argv)

    if args.min_winning_seeds < 1:
        print("sparring: --min-winning-seeds must be at least 1", file=sys.stderr)
        return 2
    try:
        adapter = load_adapter(args.adapter, "sparring")
        for name in ("make_scenario", "play"):
            if not callable(getattr(adapter, name, None)):
                raise AdapterError(f"adapter is missing callable {name}()")
        seeds = parse_seeds(args.seeds)
        previous: dict[str, float] = {}
        if args.previous_report:
            try:
                previous_doc = json.loads(Path(args.previous_report).expanduser().read_text())
            except (OSError, json.JSONDecodeError) as exc:
                raise AdapterError(f"cannot read previous report: {exc}") from exc
            for item in previous_doc.get("results", []):
                candidate = item.get("candidate") or {}
                loss = candidate.get("loss")
                if item.get("seed") is not None and isinstance(loss, (int, float)) \
                        and not isinstance(loss, bool):
                    previous[str(item["seed"])] = float(loss)
    except AdapterError as exc:
        print(f"sparring: {exc}", file=sys.stderr)
        return 2

    results = []
    reasons: list[str] = []
    winning = 0
    for seed in seeds:
        try:
            scenario = adapter.make_scenario(seed)
        except Exception as exc:  # noqa: BLE001
            message = f"{type(exc).__name__}: {exc}"[:500]
            reasons.append(f"seed {seed}: make_scenario failed: {message}")
            results.append({"seed": seed, "baseline": None, "candidate": None,
                            "score": None, "beat": False, "regressed": False,
                            "error": f"make_scenario: {message}"})
            continue
        baseline = play_once(adapter, args.baseline_url, scenario)
        candidate = play_once(adapter, args.candidate_url, scenario)
        score = None
        error = None
        beat = False
        regressed = False
        if baseline["error"]:
            reasons.append(f"seed {seed}: baseline failed: {baseline['error']}")
        if candidate["error"]:
            reasons.append(f"seed {seed}: candidate failed: {candidate['error']}")
        if not baseline["error"] and not candidate["error"]:
            try:
                if callable(getattr(adapter, "score", None)):
                    score = float(adapter.score(candidate["loss"], baseline["loss"]))
                else:
                    score = default_score(candidate["loss"], baseline["loss"])
            except Exception as exc:  # noqa: BLE001
                error = f"score failed: {type(exc).__name__}: {exc}"[:500]
                reasons.append(f"seed {seed}: {error}")
            beat = candidate["loss"] < baseline["loss"]
            winning += int(beat)
            prev_loss = previous.get(str(seed))
            if prev_loss is not None and candidate["loss"] > prev_loss:
                regressed = True
                reasons.append(
                    f"seed {seed}: candidate regressed from {prev_loss} to {candidate['loss']}")
        results.append({
            "seed": seed,
            "baseline": baseline,
            "candidate": candidate,
            "score": score,
            "beat": beat,
            "regressed": regressed,
            "previous_candidate_loss": previous.get(str(seed)),
            "error": error,
        })
    if winning < args.min_winning_seeds:
        reasons.append(
            f"candidate beat baseline on {winning}/{len(seeds)} seed(s); "
            f"required at least {args.min_winning_seeds}")
    scores = [item["score"] for item in results if item["score"] is not None]
    mean_score = round(sum(scores) / len(scores), 4) if len(scores) == len(results) \
        and scores else None
    passed = not reasons
    report = {
        "tool": "factory-sparring",
        "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "candidate_url": redact_url(args.candidate_url),
        "baseline_url": redact_url(args.baseline_url),
        "adapter": args.adapter,
        "seeds": seeds,
        "min_winning_seeds": args.min_winning_seeds,
        "results": results,
        "summary": {
            "total_seeds": len(seeds),
            "winning_seeds": winning,
            "mean_score": mean_score,
            "passed": passed,
            "reasons": reasons,
        },
    }
    if args.out:
        out_path = Path(args.out).expanduser()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        for item in results:
            base = item["baseline"]["loss"] if item.get("baseline") else None
            cand = item["candidate"]["loss"] if item.get("candidate") else None
            print(f"seed {item['seed']}: baseline={base} candidate={cand} "
                  f"score={item['score']} beat={'yes' if item['beat'] else 'no'}")
        print(f"sparring gate: {'PASS' if passed else 'FAIL'} — "
              f"{winning}/{len(seeds)} seed(s) beat baseline, "
              f"required {args.min_winning_seeds}; mean_score={mean_score}")
        for reason in reasons:
            print(f"  - {reason}")
        print(f"report: {out_path}")
    else:
        print(json.dumps(report, indent=2))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
