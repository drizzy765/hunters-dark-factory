#!/usr/bin/env python3
"""Generic differential spec-oracle runner (release gate G4 probes).

Runs the same adapter-defined cases against a candidate service URL and an
oracle -- either a second service URL (for example an independently built
reference) or an in-process `oracle(case)` function derived from the
specification -- and reports every difference.

The runner knows nothing about any track or endpoint. The cases and the HTTP
calls live in an adapter module (`--adapter path/to/adapter.py` or an importable
module name) implementing:

    cases()                     -> iterable of case objects
    run(service_url, case)      -> JSON-comparable observation
    oracle(case)                -> JSON-comparable observation     # optional;
                                    # required when --oracle-url is not given
    compare(candidate_obs, oracle_obs) -> iterable of difference strings
                                    # optional; default is a deep structural diff

A case's id comes from `case["id"]`, `case.id`, or a string case itself; any
other object gets `case-<n>`. URLs may point at any service.

Usage:
    python tools/oracle.py --candidate-url http://127.0.0.1:8080 \\
        --oracle-url http://127.0.0.1:8081 --adapter factory/adapters/probes.py \\
        --out checks/oracle.json

Without --oracle-url the adapter's `oracle(case)` supplies the expected value.
Without --out the JSON report is printed to stdout. Exit status: 0 all cases
match, 1 mismatch or error, 2 usage or adapter error.
"""
from __future__ import annotations

import argparse
import datetime
import importlib
import importlib.util
import json
import sys
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit


class AdapterError(RuntimeError):
    """The adapter cannot be loaded or broke the contract."""


def redact_url(url: str) -> str:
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


def case_id(case, index: int) -> str:
    if isinstance(case, Mapping) and "id" in case:
        return str(case["id"])
    if hasattr(case, "id") and not callable(case.id):
        return str(case.id)
    if isinstance(case, (str, int)):
        return str(case)
    return f"case-{index:04d}"


def normalise(value):
    """Round-trip through JSON so tuples/Mappings compare structurally."""
    return json.loads(json.dumps(value, sort_keys=True, default=str))


def deep_diff(candidate, oracle, limit: int = 20) -> list[str]:
    diffs: list[str] = []

    def walk(left, right, path: str) -> None:
        if len(diffs) >= limit:
            return
        numeric = (int, float)
        if (type(left) is not type(right)
                and not (isinstance(left, numeric) and isinstance(right, numeric)
                         and not isinstance(left, bool) and not isinstance(right, bool))):
            diffs.append(f"{path}: candidate={left!r} oracle={right!r}")
            return
        if isinstance(left, dict):
            for key in sorted(set(left) | set(right)):
                if key not in left:
                    diffs.append(f"{path}.{key}: missing in candidate (oracle={right[key]!r})")
                elif key not in right:
                    diffs.append(f"{path}.{key}: extra in candidate (candidate={left[key]!r})")
                else:
                    walk(left[key], right[key], f"{path}.{key}")
        elif isinstance(left, list):
            if len(left) != len(right):
                diffs.append(f"{path}: length candidate={len(left)} oracle={len(right)}")
            for i, (li, ri) in enumerate(zip(left, right)):
                walk(li, ri, f"{path}[{i}]")
        elif left != right:
            diffs.append(f"{path}: candidate={left!r} oracle={right!r}")

    walk(candidate, oracle, "$")
    return diffs


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--candidate-url", required=True)
    parser.add_argument("--oracle-url", default=None,
                        help="second service URL; omit to use the adapter's oracle(case)")
    parser.add_argument("--adapter", required=True,
                        help="adapter .py file or importable module name")
    parser.add_argument("--cases", default=None,
                        help="optional comma-separated case ids to run")
    parser.add_argument("--max-diffs", type=int, default=20,
                        help="maximum differences recorded per case (default 20)")
    parser.add_argument("--out", default=None, help="write JSON report here")
    args = parser.parse_args(argv)

    try:
        adapter = load_adapter(args.adapter, "oracle")
        for name in ("cases", "run"):
            if not callable(getattr(adapter, name, None)):
                raise AdapterError(f"adapter is missing callable {name}()")
        if args.oracle_url is None and not callable(getattr(adapter, "oracle", None)):
            raise AdapterError("no --oracle-url and the adapter has no oracle(case)")
        try:
            raw_cases = list(adapter.cases())
        except Exception as exc:  # noqa: BLE001
            raise AdapterError(f"cases() failed: {type(exc).__name__}: {exc}") from exc
    except AdapterError as exc:
        print(f"oracle: {exc}", file=sys.stderr)
        return 2

    wanted = None
    if args.cases:
        wanted = {token.strip() for token in args.cases.split(",") if token.strip()}
    results = []
    for index, case in enumerate(raw_cases):
        cid = case_id(case, index)
        if wanted is not None and cid not in wanted:
            continue
        candidate_obs = oracle_obs = None
        candidate_error = oracle_error = None
        try:
            candidate_obs = adapter.run(args.candidate_url, case)
        except Exception as exc:  # noqa: BLE001
            candidate_error = f"{type(exc).__name__}: {exc}"[:500]
        try:
            if args.oracle_url is not None:
                oracle_obs = adapter.run(args.oracle_url, case)
            else:
                oracle_obs = adapter.oracle(case)
        except Exception as exc:  # noqa: BLE001
            oracle_error = f"{type(exc).__name__}: {exc}"[:500]
        diffs: list[str] = []
        if candidate_error is None and oracle_error is None:
            try:
                if callable(getattr(adapter, "compare", None)):
                    custom = adapter.compare(candidate_obs, oracle_obs)
                    diffs = [str(item) for item in (custom or [])]
                else:
                    diffs = deep_diff(normalise(candidate_obs), normalise(oracle_obs))
            except Exception as exc:  # noqa: BLE001
                diffs = [f"compare failed: {type(exc).__name__}: {exc}"[:500]]
        ok = candidate_error is None and oracle_error is None and not diffs
        results.append({
            "id": cid,
            "ok": ok,
            "candidate_error": candidate_error,
            "oracle_error": oracle_error,
            "differences": diffs[:args.max_diffs],
            "difference_count": len(diffs),
        })
    matched = sum(1 for item in results if item["ok"])
    errors = sum(1 for item in results
                 if item["candidate_error"] or item["oracle_error"])
    mismatched = len(results) - matched - errors
    reasons = []
    if not results:
        reasons.append("no cases were produced or selected")
    if mismatched:
        reasons.append(f"{mismatched} case(s) differ")
    if errors:
        reasons.append(f"{errors} case(s) raised an error")
    passed = not reasons
    report = {
        "tool": "factory-oracle",
        "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "candidate_url": redact_url(args.candidate_url),
        "oracle_url": redact_url(args.oracle_url) if args.oracle_url else None,
        "adapter": args.adapter,
        "summary": {
            "total": len(results),
            "matched": matched,
            "mismatched": mismatched,
            "errors": errors,
            "passed": passed,
            "reasons": reasons,
        },
        "cases": results,
    }
    if args.out:
        out_path = Path(args.out).expanduser()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        for item in results:
            if item["ok"]:
                print(f"case {item['id']}: match")
            else:
                detail = (item["candidate_error"] or item["oracle_error"]
                          or f"{item['difference_count']} difference(s)")
                print(f"case {item['id']}: MISMATCH — {detail}")
        print(f"oracle gate: {'PASS' if passed else 'FAIL'} — "
              f"{matched}/{len(results)} matched, {mismatched} mismatched, {errors} error(s)")
        for reason in reasons:
            print(f"  - {reason}")
        print(f"report: {out_path}")
    else:
        print(json.dumps(report, indent=2))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
