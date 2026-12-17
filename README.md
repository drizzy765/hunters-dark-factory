# Dark Factory — hunters

**Team:** hunters (solo — Agoro Oluwatimilehin)
**Track:** exposure
**Event:** Starfield × BAND: Dark Factory

A reusable four-seat software factory for BAND Desktop and the submission-repository
skeleton for the submitted run. The BAND seats carry the implementation; this repository
holds the factory definition (mandates, ledger/receipt helpers, gates and docs) and stays
free of service code.

## Status of this skeleton

- `stage-1/`, `stage-2/`, `stage-3/`, `stage-4/` contain only `.gitkeep`. They are filled
  only by the BAND seats during the submitted run.
- `room.json` and `usage.json` are **added after the submitted run**. Neither is created
  in this skeleton.
- Every number that will come from the real run is written **TBD after real run** in
  `FACTORY.md`; nothing is invented.
- There is no Exposure service code in this repository. `tools/` holds generic factory
  tooling only.

## How to read this repository

| Path | What it is |
|---|---|
| `README.md` | This file: team, track, layout, how to reproduce |
| `FACTORY.md` | The factory: seats, ledger, handoff/receipt schema, the 7 release gates, differential spec oracle, local fitness sparring baseline, recovery, costs (TBD), stand-up guide |
| `LICENSE` | MIT — Agoro Oluwatimilehin |
| `mandates/` | One generic mandate per seat: `lead.md`, `builder.md`, `verifier.md`, `scout.md`. Each starts with `Harness:` and `Model:` lines and has `## Owns`, `## Picks up work`, `## Passes work on`, `## Says no when`. No track vocabulary. |
| `tools/` | Generic factory tooling: `mandate_check.py`, `credential_scan.py`, `receipts.py`, `run_stage.py`, `sparring.py`, `oracle.py`; contracts in `tools/README.md` |
| `docs/` | Original blueprints (`FACTORY_BLUEPRINT_A.md`, `FACTORY_BLUEPRINT_B.md`), `video-plan.md`, `pdf-outline.md`, `research-part-c.md` (placeholder), `BLUEPRINT_CHANGES.md` |
| `stage-1/` … `stage-4/` | Empty skeleton (`.gitkeep` only); the band's stage service folders during the submitted run |
| `SUBMISSION_CHECKLIST.md` | Ordered pre-flight, run and submission checklist |
| `.gitignore` | `.env*`, `*.key`, `*.pem`, `keypairs/`, `__pycache__/`, `.venv/`, `node_modules/`, check outputs |
| `room.json`, `usage.json` | **Added after the submitted run** — full-session Band download saved unchanged, and harness usage export |

Suggested reading order: `README.md` → `FACTORY.md` → `mandates/*.md` → `tools/README.md` →
`docs/video-plan.md` and `docs/pdf-outline.md` → `SUBMISSION_CHECKLIST.md`. The blueprints
in `docs/` are the design record; `docs/BLUEPRINT_CHANGES.md` lists what changed to keep
the mandates generic and the repository legal.

## How to reproduce

### Prerequisites

Python 3.12+, Git, a running Docker daemon (WSL2 on Windows), Band Desktop 0.4.10+, the
kickoff checkout `starfield-buildathon-2026/`, and the team's own model-provider access
(credentials live outside this repository).

### 1. Validate the factory skeleton

```sh
python3 tools/mandate_check.py --challenge-root /path/to/starfield-buildathon-2026 --track exposure
python3 tools/credential_scan.py
```

`mandate_check.py` runs the harness's own vocabulary scan over `mandates/`; the credential
scanner applies the harness's credential regexes to every text file in the repository.

### 2. Prepare the submitted run

Follow `SUBMISSION_CHECKLIST.md`. In short: create a fresh BAND room with four seats named
`lead`, `builder`, `verifier` and `scout` (matching the mandate filenames), and confirm every
mandate's `Harness:`, `Model:` and `Provider:` lines match the seats you configure; start
with empty agent memory;
create a fresh result repository at an absolute WSL path; dispatch each stage spec in order
with zero other human input; and never touch the room with steering, approvals or reruns.

### 3. Check stages in isolated mode

```sh
python3 tools/run_stage.py --track exposure --repo /abs/path/result --stage 1
```

`run_stage.py` wraps `python -m harness run --mode isolated` (the default), gives every
run a fresh output directory, and never edits harness output. The verifier seat uses the
same wrappers with adapters kept beside the factory (see `tools/README.md`):

```sh
python3 tools/receipts.py gate --ledger factory/requirements-ledger.md \
  --packets factory/packets.json --stage 1 --rev <candidate-rev>
python3 tools/oracle.py --candidate-url <candidate> --oracle-url <oracle> \
  --adapter factory/adapters/probes.py --out checks/oracle.json
python3 tools/sparring.py --candidate-url <candidate> --baseline-url <baseline> \
  --adapter factory/adapters/fitness.py --seeds <seed-list> --out checks/sparring.json
```

### 4. Finish and submit

1. Download the full BAND session unchanged as `room.json` at the repository root.
2. From the kickoff checkout, export usage:
   `python -m harness usage <WORKSPACE> --out <RESULT_REPO>/usage.json`.
   `harness usage` reads only Claude Code and Codex logs; the four OpenCode seats (DeepSeek) will not appear in `usage.json`, so their model, tokens, time and spend must
   be filled into `FACTORY.md` from the providers' usage records.
3. Replace every **TBD after real run** in `FACTORY.md` with measured figures and real
   evidence from the submitted run.
4. Push the repository, clone it somewhere fresh, and run
   `python -m harness check <clone> --track exposure` from the kickoff checkout; it must
   report `ok`.
5. Record the video (≤ 5 minutes: the room, a handoff, the result — see
   `docs/video-plan.md`), prepare the PDF (`docs/pdf-outline.md`), and submit by
   **Mon 21 Dec 2026 17:00 UTC (6:00 PM WAT)**.

## License

MIT — see `LICENSE`.
