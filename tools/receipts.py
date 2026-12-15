#!/usr/bin/env python3
"""Requirement-ledger and handoff/receipt packet helpers.

Packets are JSON objects with `kind` = "work_order" or "receipt", posted as
fenced JSON in room messages and saved beside the ledger.

Work order fields: kind, id, from, to, requirement_ids, spec_refs, surface,
acceptance ([{probe, command}, ...]), base_rev, optional must_not_regress.

Receipt fields: kind, id, work_order, rev, command, exit_code, output_sha256,
verdict ("accept" | "reject"), requirement_rows ({row_id: "pass" | "fail"}).
A reject receipt must have a non-zero exit_code and name a failing row. A
receipt whose `rev` is not the candidate revision is stale.

Ledger: a Markdown table with columns `id | stage | requirement | spec_ref`.

Commands:
    python tools/receipts.py init-ledger --out factory/requirements-ledger.md
    python tools/receipts.py validate --packets packets.json [--candidate-rev REV]
    python tools/receipts.py gate --ledger LEDGER --packets PACKETS... \\
        --stage 1 --rev REV [--out evidence.md]

`validate` checks packet shape. `gate` checks G1 coverage: every ledger row for
the stage has a passing accept receipt against `--rev`, and prints the
evidence table. Exit status: 0 ok, 1 validation/gate failure, 2 usage error.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
LEDGER_TEMPLATE = """# Requirements ledger

One row per testable statement, each citing the specification section it came
from. This table is the only work queue; decisions and blockers are recorded
beside it.

| id | stage | requirement | spec_ref |
|---|---|---|---|
"""


class PacketError(ValueError):
    """Raised when a packet or ledger file cannot be parsed."""


def nonempty_str(value) -> bool:
    return isinstance(value, str) and value.strip() != ""


def validate_work_order(packet: dict) -> list[str]:
    errors: list[str] = []
    if packet.get("kind") != "work_order":
        return ["kind must be 'work_order'"]
    for key in ("id", "from", "to"):
        if not nonempty_str(packet.get(key)):
            errors.append(f"{key} must be a non-empty string")
    req = packet.get("requirement_ids")
    if not isinstance(req, list) or not req or not all(nonempty_str(x) for x in req):
        errors.append("requirement_ids must be a non-empty list of requirement row ids "
                      "(a work order without requirement_ids is returned unbuilt)")
    refs = packet.get("spec_refs")
    if not isinstance(refs, list) or not refs or not all(nonempty_str(x) for x in refs):
        errors.append("spec_refs must be a non-empty list of specification references")
    surface = packet.get("surface")
    if not isinstance(surface, list) or not surface or not all(nonempty_str(x) for x in surface):
        errors.append("surface must be a non-empty list of repository paths")
    acceptance = packet.get("acceptance")
    if not isinstance(acceptance, list) or not acceptance:
        errors.append("acceptance must be a non-empty list of {probe, command} objects")
    else:
        for index, entry in enumerate(acceptance):
            if (not isinstance(entry, dict) or not nonempty_str(entry.get("probe"))
                    or not nonempty_str(entry.get("command"))):
                errors.append(f"acceptance[{index}] must contain non-empty 'probe' and 'command'")
    if not nonempty_str(packet.get("base_rev")):
        errors.append("base_rev must be a non-empty string")
    if "must_not_regress" in packet:
        rows = packet["must_not_regress"]
        if not isinstance(rows, list) or not all(nonempty_str(x) for x in rows):
            errors.append("must_not_regress must be a list of requirement row ids")
    return errors


def validate_receipt(packet: dict, candidate_rev: str | None = None) -> list[str]:
    errors: list[str] = []
    if packet.get("kind") != "receipt":
        return ["kind must be 'receipt'"]
    for key in ("id", "work_order", "rev", "command"):
        if not nonempty_str(packet.get(key)):
            errors.append(f"{key} must be a non-empty string")
    exit_code = packet.get("exit_code")
    if not isinstance(exit_code, int) or isinstance(exit_code, bool):
        errors.append("exit_code must be an integer")
    digest = packet.get("output_sha256")
    if not isinstance(digest, str) or not SHA256_RE.match(digest):
        errors.append("output_sha256 must be a 64-character lowercase hex digest")
    verdict = packet.get("verdict")
    if verdict not in ("accept", "reject"):
        errors.append("verdict must be 'accept' or 'reject'")
    rows = packet.get("requirement_rows")
    if not isinstance(rows, dict) or not rows:
        errors.append("requirement_rows must be a non-empty object of row id -> pass|fail")
    else:
        for row_id, status in rows.items():
            if not nonempty_str(row_id) or status not in ("pass", "fail"):
                errors.append(f"requirement_rows[{row_id!r}] must be 'pass' or 'fail'")
    if not errors:
        if verdict == "reject":
            if exit_code == 0:
                errors.append("a reject receipt must carry a non-zero exit_code")
            if not any(status == "fail" for status in rows.values()):
                errors.append("a reject receipt must name at least one requirement row as 'fail'")
        if verdict == "accept" and any(status != "pass" for status in rows.values()):
            errors.append("an accept receipt cannot mark any requirement row as 'fail'")
    if (candidate_rev and nonempty_str(packet.get("rev"))
            and packet.get("rev") != candidate_rev):
        errors.append(f"stale receipt: rev {packet.get('rev')!r} != candidate revision "
                      f"{candidate_rev!r}")
    return errors


def _flatten(document):
    if isinstance(document, list):
        out = []
        for item in document:
            out.extend(_flatten(item))
        return out
    return [document] if isinstance(document, dict) else []


def packets_from_text(text: str) -> list[dict]:
    stripped = text.strip()
    if not stripped:
        return []
    try:
        document = json.loads(stripped)
    except json.JSONDecodeError:
        document = None
    if document is not None:
        return _flatten(document)
    out: list[dict] = []
    lines_ok = True
    for line in stripped.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.extend(_flatten(json.loads(line)))
        except json.JSONDecodeError:
            lines_ok = False
            break
    if lines_ok and out:
        return out
    out = []
    for block in re.findall(r"```(?:json)?\s*(.*?)```", text, flags=re.S):
        try:
            out.extend(_flatten(json.loads(block)))
        except json.JSONDecodeError:
            continue
    return out


def load_packets(paths: list[str]) -> tuple[list[dict], list[str]]:
    packets: list[dict] = []
    errors: list[str] = []
    for raw in paths:
        path = Path(raw).expanduser()
        if not path.exists():
            errors.append(f"{path}: not found")
            continue
        candidates = []
        if path.is_dir():
            for child in sorted(path.iterdir()):
                if child.is_file() and child.suffix.lower() in (".json", ".jsonl", ".md", ".txt"):
                    candidates.append(child)
        else:
            candidates.append(path)
        for candidate in candidates:
            try:
                text = candidate.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                errors.append(f"{candidate}: {exc}")
                continue
            found = [p for p in packets_from_text(text)
                     if isinstance(p, dict) and p.get("kind") in ("work_order", "receipt")]
            if not found:
                errors.append(f"{candidate}: no work_order or receipt packets found")
            packets.extend(found)
    return packets, errors


def _split_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip().replace("\\|", "|")
            for cell in re.split(r"(?<!\\)\|", stripped)]


def _norm_header(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.strip().lower()).strip("_")


def parse_ledger(text: str) -> list[dict]:
    lines = text.splitlines()
    rows: list[dict] = []
    found = False
    index = 0
    while index < len(lines):
        line = lines[index].strip()
        if (line.startswith("|") and index + 1 < len(lines)
                and re.match(r"^\s*\|?[\s:|-]+\|?\s*$", lines[index + 1])
                and "-" in lines[index + 1]):
            headers = [_norm_header(h) for h in _split_row(line)]
            if "spec_section" in headers and "spec_ref" not in headers:
                headers = ["spec_ref" if h == "spec_section" else h for h in headers]
            if {"id", "stage", "requirement", "spec_ref"} <= set(headers):
                found = True
                cursor = index + 2
                while cursor < len(lines) and lines[cursor].strip().startswith("|"):
                    cells = _split_row(lines[cursor])
                    if len(cells) != len(headers):
                        raise PacketError(
                            f"ledger row {cursor + 1}: expected {len(headers)} columns, "
                            f"got {len(cells)}")
                    rows.append(dict(zip(headers, cells)))
                    cursor += 1
                index = cursor
                continue
        index += 1
    if not found:
        raise PacketError(
            "ledger: no Markdown table with id, stage, requirement, spec_ref columns found")
    return rows


def cmd_init_ledger(args) -> int:
    path = Path(args.out).expanduser()
    if path.exists() and not args.force:
        print(f"init-ledger: {path} already exists; pass --force to overwrite", file=sys.stderr)
        return 1
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(LEDGER_TEMPLATE, encoding="utf-8")
    print(f"wrote ledger template: {path}")
    return 0


def cmd_validate(args) -> int:
    packets, load_errors = load_packets(args.packets)
    errors = list(load_errors)
    valid = 0
    for index, packet in enumerate(packets):
        label = packet.get("id") or f"packet[{index}]"
        if packet.get("kind") == "work_order":
            packet_errors = validate_work_order(packet)
        else:
            packet_errors = validate_receipt(packet, candidate_rev=args.candidate_rev)
        if packet_errors:
            errors.extend(f"{label}: {error}" for error in packet_errors)
        else:
            valid += 1
            print(f"valid {packet['kind']}: {label}")
    for error in load_errors:
        print(error)
    for error in errors[len(load_errors):]:
        print(error)
    if errors:
        print(f"packets check: FAILED — {len(errors)} problem(s), {valid} valid packet(s)")
        return 1
    print(f"packets check: OK — {valid} valid packet(s), 0 problem(s)")
    return 0


def _evidence_table(rows: list[dict], evidence: dict[str, dict]) -> str:
    lines = [
        "| requirement | spec_ref | status | receipt | rev | command | exit_code | output_sha256 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for row in rows:
        row_id = row.get("id", "")
        entry = evidence.get(row_id)
        requirement = row.get("requirement", "").replace("|", "\\|")
        spec_ref = row.get("spec_ref", "").replace("|", "\\|")
        if entry:
            command = entry["command"].replace("|", "\\|")
            lines.append(
                f"| {row_id}: {requirement} | {spec_ref} | pass | {entry['id']} | "
                f"{entry['rev']} | `{command}` | {entry['exit_code']} | "
                f"{entry['output_sha256']} |")
        else:
            lines.append(f"| {row_id}: {requirement} | {spec_ref} | MISSING | — | — | — | — | — |")
    return "\n".join(lines)


def cmd_gate(args) -> int:
    stage = str(args.stage)
    rev = args.rev
    problems: list[str] = []
    try:
        rows = parse_ledger(Path(args.ledger).expanduser().read_text(encoding="utf-8"))
    except (OSError, PacketError) as exc:
        print(f"gate: {exc}", file=sys.stderr)
        return 1
    seen_ids: set[str] = set()
    for row in rows:
        row_id = row.get("id", "")
        if not nonempty_str(row_id):
            problems.append("ledger: a row has no id")
            continue
        if row_id in seen_ids:
            problems.append(f"ledger: duplicate row id {row_id}")
        seen_ids.add(row_id)
        if not nonempty_str(row.get("requirement")) or not nonempty_str(row.get("spec_ref")):
            problems.append(f"ledger: row {row_id} needs requirement and spec_ref text")
        if not nonempty_str(row.get("stage")):
            problems.append(f"ledger: row {row_id} has no stage")
    stage_rows = [row for row in rows if str(row.get("stage", "")).strip() == stage]
    if not stage_rows:
        problems.append(f"ledger has no rows for stage {stage}")

    packets, load_errors = load_packets(args.packets)
    problems.extend(load_errors)
    receipts = [p for p in packets if p.get("kind") == "receipt"]
    evidence: dict[str, dict] = {}
    stale: dict[str, list[str]] = {}
    for receipt in receipts:
        label = receipt.get("id") or "receipt"
        receipt_errors = validate_receipt(receipt)
        if receipt_errors:
            problems.extend(f"{label}: {error}" for error in receipt_errors)
            continue
        rows_map = receipt["requirement_rows"]
        if receipt["rev"] != rev:
            if receipt["verdict"] == "accept":
                for row_id, status in rows_map.items():
                    if status == "pass":
                        stale.setdefault(row_id, []).append(receipt["rev"])
            continue
        if receipt["verdict"] != "accept":
            continue
        for row_id, status in rows_map.items():
            if status == "pass" and row_id not in evidence:
                evidence[row_id] = {
                    "id": receipt["id"],
                    "rev": receipt["rev"],
                    "command": receipt["command"],
                    "exit_code": receipt["exit_code"],
                    "output_sha256": receipt["output_sha256"],
                }
    missing = []
    for row in stage_rows:
        row_id = row.get("id", "")
        if row_id not in evidence:
            missing.append(row_id)
            if stale.get(row_id):
                problems.append(
                    f"row {row_id}: only stale accept receipt(s) at rev "
                    f"{', '.join(sorted(set(stale[row_id])))}; candidate is {rev}")
            else:
                problems.append(
                    f"row {row_id}: no passing accept receipt at candidate revision {rev}")
    table = _evidence_table(stage_rows, evidence)
    if args.out:
        out_path = Path(args.out).expanduser()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(table + "\n", encoding="utf-8")
    else:
        print(table)
    if problems:
        for problem in problems:
            print(problem)
        print(f"release gate stage {stage} at {rev}: FAILED — "
              f"{len(stage_rows) - len(missing)}/{len(stage_rows)} row(s) evidenced, "
              f"{len(problems)} problem(s)")
        return 1
    print(f"release gate stage {stage} at {rev}: PASS — "
          f"{len(stage_rows)}/{len(stage_rows)} row(s) evidenced")
    if args.out:
        print(f"evidence table: {Path(args.out).expanduser()}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Requirement ledger and packet helpers")
    sub = parser.add_subparsers(dest="command", required=True)

    init = sub.add_parser("init-ledger", help="write an empty ledger table template")
    init.add_argument("--out", required=True, help="ledger Markdown path")
    init.add_argument("--force", action="store_true", help="overwrite an existing file")
    init.set_defaults(func=cmd_init_ledger)

    validate = sub.add_parser("validate", help="validate work_order / receipt packets")
    validate.add_argument("--packets", nargs="+", required=True,
                          help="JSON, JSONL, Markdown or text files/directories")
    validate.add_argument("--candidate-rev", default=None,
                          help="flag receipts whose rev is not this revision")
    validate.set_defaults(func=cmd_validate)

    gate = sub.add_parser("gate", help="check G1 coverage for one stage and one revision")
    gate.add_argument("--ledger", required=True)
    gate.add_argument("--packets", nargs="+", required=True)
    gate.add_argument("--stage", required=True)
    gate.add_argument("--rev", required=True)
    gate.add_argument("--out", default=None, help="write the evidence table here")
    gate.set_defaults(func=cmd_gate)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
