# Dark Factory — `hunters`

Team: **hunters** (solo — Agoro Oluwatimilehin)
Track: **exposure**

> **Submitted run (Run 2):** Band room `hunters-exposure-run2` (`342a4024-2e77-46cd-a2f6-e8aee9211cde`),
> HEAD `54e7de0`, tags `stage-1` (`493479b`), `stage-2` (`ed924cf`), `stage-3` (`1ac9a2c`),
> and `stage-4` (`203ff9c`). All measured figures below were filled in after the submitted run
> from `room.json`, `RELEASES.md`, OpenCode's local SQLite store, and post-run benchmarks.
> No files inside `stage-1/`–`stage-4/`, `mandates/`, or `room.json` were modified after the run.

---

## 1. What the factory is

A four-seat band in Band Desktop — `lead`, `builder`, `verifier`, `scout` — working in one
room against one result repository. One **requirement ledger** is the only work queue. The
**lead** turns the dispatched specification into numbered requirements, splits them into
work orders, and releases a stage only when the **verifier** posts evidence against the
candidate revision. The **scout** briefs traps and external-standard departures before
code exists. The **builder** implements one work order at a time and commits it. The
verifier runs independent, spec-derived probes, the shipped suites, an isolated clean-start
run, anti-fit checks and a local fitness run, and answers with a typed receipt.

Every release is gated by the ledger, the receipt and the seven gates in §5. After the one
dispatch, the human sends nothing: ambiguities are resolved inside the band from the written
specification and recorded in the ledger. All four seats run on hosted APIs, so no seat
competes with the harness for local CPU or memory.

## 2. Seats

| Seat | Harness | Model | Provider | Owns | Avg tokens / stage | Avg step-time / stage |
|---|---|---|---|---|---|---|
| `lead` | OpenCode | DeepSeek-V4.1-Flash-1214 (`deepseek-flash`) | DeepSeek API (hosted) | Intake, requirement ledger, work orders, release decision, final report. Writes no service code. | 16.0M (64.2M total) | 11.8 min (47.1 min total) |
| `builder` | OpenCode | DeepSeek-V4.1-Flash-1214 (`deepseek-flash`) | DeepSeek API (hosted) | One work order at a time, the commit, the implementation note | 77.7M (310.9M total) | 62.8 min (251.1 min total) |
| `verifier` | OpenCode | DeepSeek-V4.1-Flash-1214 (`deepseek-flash`) | DeepSeek API (hosted) | Independent verification, spec-derived probes, isolated run, receipt; never edits implementation or history | 23.0M (91.8M total) | 49.5 min (198.1 min total) |
| `scout` | OpenCode | DeepSeek-V4.1-Flash-1214 (`deepseek-flash`) | DeepSeek API (hosted) | Trap brief, external-standard delta, probe design before code exists | 7.3M (29.2M total) | 5.3 min (21.1 min total) |

Design rules behind the roster:

- **No local model.** All seats run hosted APIs, so a generating seat does not compete with
  `harness run` for the 4-core CPU and cannot fail a check on timing alone.
- **Four seats, one coordinator.** Ownership is split by surface; the lead coordinates and
  does not implement, and the verifier never edits the implementation. No single seat
  carries the work.
- **Verifier independent of the builder.** The verifier re-runs every command itself from a
  clean checkout and never edits the implementation. It first ran on a Groq-hosted model, but
  the account's Groq on-demand tier caps requests at 8,000 tokens per minute, below the
  seat's own prompt size, so the verifier moved to a DeepSeek-hosted model, which the guide allows.
  Before the submitted run every seat, including the verifier, was set to `deepseek-flash`,
  which costs less per token than `deepseek-v4-pro`.
- **`usage.json` and the OpenCode seats.** `harness usage` reads only Claude Code and Codex
  session logs. All four seats run OpenCode, so none of them appears in `usage.json`; the
  guide permits this provided each seat's model, token count, time and spend are reported
  in `FACTORY.md` (§8). Each mandate names the exact model the seat runs, and the seat's
  provider is recorded on the `Provider:` line.

Per-seat mandates live in `mandates/<seat>.md`, start with `Harness:`, `Model:` and
`Provider:` lines, and contain no track vocabulary.

## 3. The requirement ledger

`factory/requirements-ledger.md` is the only work queue. It is a Markdown table with one
row per testable statement in the dispatched specification:

| id | stage | requirement | spec_ref |
|---|---|---|---|
| R-s1-001 | 1 | `<complete testable statement>` | `<spec section>` |

- Every row cites the specification section it came from — never a shipped sample test.
- The lead records decisions and blockers beside the table.
- `tools/receipts.py init-ledger` writes the template; `tools/receipts.py gate` checks that
  every row for a stage has a passing accept receipt on the candidate revision.
- Row ids follow `R-s<stage>-<number>`; work order and receipt ids follow `WO-s<stage>-<n>`
  and `RC-s<stage>-<n>`.

## 4. The loop and the handoff/receipt schema

Per stage (the next spec is opened only after the previous stage is released and its folder
copied forward with any inner `.git` removed):

1. **Lead** reads only the current stage specification and writes the ledger rows.
2. **Lead → Scout**: trap brief request with the row ids and cited sections; scout posts the
   brief in one message before any code exists.
3. **Lead → Builder**: work orders, one surface at a time, each carrying the complete task
   and requirement text, absolute paths, granted surface, acceptance checks and base
   revision. Builder commits and posts the revision hash.
4. **Lead → Verifier**: review request with work order id, candidate revision and the
   acceptance command. Verifier reproduces everything from a clean checkout and runs the
   gates in §5.
5. **Verifier → Lead and Builder**: an accept or reject receipt. A rejection names the row,
   command, exit code and expected-versus-actual. The builder reproduces, fixes, commits a
   new revision; the verifier re-runs the failed probe first, then the full set.
6. **Lead**: on every row passing at the candidate revision and no earlier regression,
   posts the release note naming the released revision, tags the stage, copies the folder
   forward to the next stage and deletes any `.git` inside it.

Stop rules written into `mandates/lead.md`: two failed repair rounds on the same row →
record the blocker with evidence, treat the last released revision as the chain end, write
it in the final report. A later stage is never opened while an earlier stage is unreleased.

Packets are posted as fenced JSON in text messages (only text messages from a seat count in
the room log) and saved beside the ledger.

**Work order** (`kind: "work_order"`):

```json
{
  "kind": "work_order",
  "id": "WO-s2-004",
  "from": "lead",
  "to": "builder",
  "requirement_ids": ["R-s2-017", "R-s2-018"],
  "spec_refs": ["s2:<section> rule 3", "s2:<section> rule 4"],
  "surface": ["stage-2/<path-a>", "stage-2/<path-b>"],
  "acceptance": [
    {"probe": "P-004", "command": "<command that counts as evidence>"}
  ],
  "base_rev": "<revision hash>",
  "must_not_regress": ["R-s1-003"]
}
```

**Receipt** (`kind: "receipt"`):

```json
{
  "kind": "receipt",
  "id": "RC-s2-011",
  "work_order": "WO-s2-004",
  "rev": "<candidate revision hash>",
  "command": "<same acceptance command>",
  "exit_code": 0,
  "output_sha256": "<64-character lowercase hex sha256 of the output>",
  "verdict": "accept",
  "requirement_rows": {"R-s2-017": "pass", "R-s2-018": "pass"}
}
```

Rules enforced by the mandates and checked by `tools/receipts.py`:

- a receipt whose `rev` is not the candidate revision is **stale** — the lead refuses
  release;
- a **reject** receipt must name a failing requirement row and carry a non-zero `exit_code`;
  an accept receipt cannot mark any row as fail;
- a work order without `requirement_ids` is returned unbuilt;
- a receipt must carry the command, exit code, revision and output digest.

**Worked example from this run (Stage 4):** `lead` dispatched WO-4-1 (`S4-01..S4-19`) →
`builder` committed `e02c63c` → `verifier` posted a **REJECT** receipt citing S1-41/S4-18
(non-strict `zlib.decompress` accepted tampered exports with trailing bytes) and loaded-host
C4 normal latency (0.717/0.797 s) → `lead` issued WO-4-2 → `builder` committed `203ff9c`
(strict zlib/base64 validation + read/scan caching, `stage-4/app.py` only) → `verifier`
posted **PASS** (`receipt-203ff9c.md`: 150/150 verifier + 33/33 scout probes, 4 full-scale
15,653-request runs with 0 errors and max 0.328 s fresh / 0.426 s repeated, 4/4 seeds
beating S4-19 baseline) → `lead` tagged `stage-4` at `203ff9c` and updated `RELEASES.md`
at `54e7de0`.

## 5. The seven release gates

The verifier runs them; the lead refuses release without them.

| Gate | Check | Generic mechanism |
|---|---|---|
| **G1 coverage** | Every requirement row for the stage has a passing accept receipt on the candidate revision | `tools/receipts.py gate` over the requirement ledger and saved packets; ledger rows cite spec sections |
| **G2 shipped + overshoot** | The claimed stage passes its shipped suites and the next stage's suite fails as intended | `tools/run_stage.py` / `python -m harness run`; verifier parses `report.json` for `claimed stage: N` and no overshoot |
| **G3 clean start** | Isolated-mode run is green (no outbound network), under the harness's resource limits (2 vCPU / 3 GiB), from a fresh clone | `tools/run_stage.py --mode isolated` (default) |
| **G4 invariants** | Probe families: replay equality, validation-order matrix, boundary values, ordering, restart survival, concurrent burst, latency ceiling below 300 ms p99 | Verifier probes; `tools/oracle.py` differential runs against a reference URL or in-process spec oracle |
| **G5 anti-fit** | No literal, seed, id or fixture copied from the supplied samples into the implementation; ledger rows cite spec sections, never sample tests | Static scan + ledger provenance review by verifier/scout |
| **G6 fitness** | Local simulation using the specification's own loss function: candidate beats the starting-policy baseline on ≥ 2 seeds and does not regress against the previous stage | `tools/sparring.py` with a runtime adapter and scorer derived from the spec |
| **G7 cleanliness** | Credential scan clean; no `.git` inside stage folders; `room.json` unchanged and unedited; mandates vocabulary-clean | `tools/credential_scan.py`, `tools/mandate_check.py`, `python -m harness check` |

## 6. Differential spec oracle and local fitness sparring baseline

Both runners are generic harnesses that take any service URL and load their scenarios from
an adapter written at run time by the band from the specification and the shipped simulator.
Adapters live beside the factory (for example `factory/adapters/`), never inside a stage
folder, and are not service code. Contracts are in `tools/README.md`.

- **Differential spec oracle (`tools/oracle.py`).** Runs the same adapter-defined cases
  against the candidate URL and either a second oracle service URL or an in-process
  `oracle(case)` derived independently from the specification text. It compares
  observations with a deep structural diff (or an adapter `compare`), records every
  difference per case, and exits non-zero on any mismatch or error. It is the generic
  engine behind G4 probe families: validation-order matrices, boundary values, replay and
  restart equality, ordering, and independent numeric re-derivation.
- **Local fitness sparring baseline (`tools/sparring.py`).** Plays each seeded scenario
  against the candidate URL and a baseline URL (the specification's starting policy) with
  the same scenario object, records real losses and elapsed times, scores with the
  adapter's spec-derived scorer (default: relative improvement clamped to 0..100), and
  gates on beating the baseline on at least `--min-winning-seeds` (default 2) and not
  regressing against a previous report. Held quarters are not in the package, so local simulation is a proxy for the Exposure
  score. Measured Run 2 local results:
  - **World proxy (`world_1`, `world_2`, seeds 1–3):** Stage 1 scored **46.4 / 100**
    (42.0 / 48.5 / 48.8, slowest request 0.070 s, 0 errors); Stage 2 scored **48.7 / 100**
    (44.4 / 46.6 / 55.1, slowest request 0.129 s, 0 errors — up from `0 / 100` in Run 1).
  - **World candidate runs (`world_3`, `world_4`):** Stage 3 finished seeds 1–3 with 0 errors
    and slowest requests of 0.146 / 0.152 / 0.173 s; Stage 4 finished seed 1 with 0 errors
    and slowest request 0.317 s (seeds 2–3 hit the 175 s script cap, and the full
    200-deployment Python starting-policy baselines stalled, so no single weighted overall
    proxy number was computed).
  - **Verifier `quarter_bench` on `203ff9c` (4 seeds each):** candidate beat the independent
    starting policy on 4/4 seeds at Stage 2 (315,752 / 223,309 / 587,479 / 265,948 vs
    533,056 / 404,536 / 1,290,268 / 512,852), Stage 3 (1,383,910 / 3,385,565 / 2,944,790 /
    2,938,105 vs 1,476,850 / 3,541,030 / 3,077,490 / 3,086,210), and Stage 4 (1,457,255 /
    3,291,860 / 2,923,175 / 2,821,305 vs 1,517,145 / 3,429,995 / 3,001,240 / 3,070,240).
  - **Official `held.quarter_score` arithmetic on verifier seed pairs:** Applying the
    official `held.quarter_score` formula to the verifier's four local `quarter_bench`
    seed pairs above yields **Stage 2 ≈ 47.0**, **Stage 3 ≈ 5.0**, and **Stage 4 ≈ 4.7**
    (weighted 1/2/3/4 across stages ≈ **17.4 / 100**), because Stages 3 and 4 beat the
    starting policy by ~4–6% on those local seeds. The `world_1` (46.4) and `world_2`
    (48.7) proxy figures apply to Stages 1–2 only; held-out judge quarters remain unknown.

## 7. How bad work is caught and recovered

**Caught by:**

- **G1 coverage** — an uncovered or stale ledger row blocks release (`receipts.py gate`).
- **Verifier receipts** — a reject names the failing row, command, exit code and
  expected-versus-actual lines; the verifier never edits the implementation, so the fix
  must come back through the builder and the room.
- **Independent build and start check** — a candidate that cannot build or start from its
  own instructions, or needs outbound network, is not reviewed until it starts clean.
- **Anti-fit (G5)** — a supplied sample copied into the implementation is rejected and
  recorded; the builder also stops if an order would need a value taken from a sample
  rather than the spec.
- **Builder's own contract** — conflicting orders return a conflict note instead of
  silently changing accepted behaviour; blocked orders return the blocker and evidence.
- **Overshoot check (G2)** — a stage folder that passes the next stage's whole suite claims
  nothing, so a pre-built later-stage answer is caught.
- **Stop rule** — two failed repair rounds on the same row end the stage chain rather than
  looping indefinitely.
- **G7 cleanliness** — credential scan, mandate vocabulary scan, `.git` inside stage
  folders and `room.json` integrity are checked before submission.

**Recovery loop:** reject receipt with evidence → builder reproduces the failure, fixes the
implementation, commits one new revision and posts the hash → verifier re-runs the failed
probe first and then the full set → new receipt at the new revision. Accepted work is posted
once with its evidence table. If the stop rule fires, the lead records the blocker and
evidence, treats the last released folder as the chain end, and states it in the final
report.

**Real rejections from the Run 2 room and the changes they caused:**
1. **Stage 1 (`5b1882d` → `493479b`):** `verifier` rejected `5b1882d` on S1-03/S1-45 after
   full-scale load testing showed `GET /_test/export` taking 6.332 s, concurrent scans hitting
   1.162 s, and `POST /_test/import` timing out at 15.143 s. `builder` repaired `stage-1/app.py`
   at `493479b` with cached export fragments, indexed state, and compact v3 export/import,
   bringing max normal latency down to 0.302 s and import down to 1.553 s across 7,700 requests.
2. **Stage 2 (`01339a7` → `f2975d8` → `ed924cf`):** `verifier` rejected `01339a7` on
   full-scale export latency (1.053 s) and then rejected the first fix (`f2975d8`) after a
   fresh load run caught an intermittent 0.651 s scan tail (> 0.5 s gate). `builder` traced the
   tail spike to SQLite WAL autocheckpoints and disabled WAL autocheckpoint at `ed924cf`,
   which then passed three consecutive 17,864-request runs with max normal latency 0.285–0.325 s.
3. **Stage 4 (`e02c63c` → `203ff9c`):** `verifier` rejected `e02c63c` on S1-41/S4-18 because
   `zlib.decompress` ignored trailing bytes and accepted tampered exports, plus loaded-host C4
   normal latency hit 0.717–0.797 s. `builder` shipped WO-4-2 at `203ff9c` with strict
   zlib/base64 validation across export and cached-idempotency payloads plus read/scan caching;
   tampered exports then returned 422 with state unchanged and four 15,653-request runs passed
   with 0 errors (max 0.328 s fresh / 0.426 s repeated).

## 8. What it cost (measured after the submitted run)

Per-seat spend, tokens, and cumulative model step-time read directly from OpenCode's local
SQLite store (`~/.local/share/opencode/opencode.db`, 39 sessions whose prompts reference
room `342a4024-2e77-46cd-a2f6-e8aee9211cde`). USD figures are OpenCode's catalog estimates,
not a DeepSeek billing invoice.

| Seat | Model | Provider | Sessions / Steps | Input (uncached + cache read) | Output (+ reasoning) | Cost (USD) | Cumulative step-time |
|---|---|---|---|---|---|---|---|
| `lead` | DeepSeek-V4.1-Flash-1214 (`deepseek-flash`) | DeepSeek API | 16 / 573 | 1,569,709 + 62,331,904 | 131,265 + 124,039 | $0.5756 | 47.1 min |
| `builder` | DeepSeek-V4.1-Flash-1214 (`deepseek-flash`) | DeepSeek API | 8 / 875 | 1,567,567 + 308,436,224 | 337,787 + 583,470 | $1.7132 | 251.1 min |
| `verifier` | DeepSeek-V4.1-Flash-1214 (`deepseek-flash`) | DeepSeek API | 10 / 558 | 1,278,999 + 90,115,328 | 193,675 + 226,251 | $0.7142 | 198.1 min |
| `scout` | DeepSeek-V4.1-Flash-1214 (`deepseek-flash`) | DeepSeek API | 5 / 202 | 631,829 + 28,413,568 | 101,085 + 95,514 | $0.2980 | 21.1 min |

Per-model totals across all seats and stages:

| Model | Provider | Seats | Steps | Total tokens (all types) | Cost (USD) | Active run wall-clock |
|---|---|---|---|---|---|---|
| DeepSeek-V4.1-Flash-1214 (`deepseek-flash`) | DeepSeek API | `lead`, `builder`, `verifier`, `scout` | 2,208 | 496,138,214 | $3.3010 | 591 min (9 h 51 m) |
| **Total** | | | **2,208** | **496,138,214** | **$3.3010** | **591 min (9 h 51 m)** |

Stage release milestones from git & `RELEASES.md` (OpenCode sessions span stages continuously,
so spend is reported per seat above rather than split artificially by stage):

| Stage | Released commit (tag) | Release commit | Notes |
|---|---|---|---|
| 1 | `493479b` (`stage-1`) | `f64b097` | 1 reject/repair (`5b1882d` → `493479b`); C4 max 0.302 s; `world_1` 46.4/100 |
| 2 | `ed924cf` (`stage-2`) | `4fbe72c` | 2 repairs (`01339a7` → `f2975d8` → `ed924cf`, WAL autocheckpoint); `world_2` 48.7/100 |
| 3 | `1ac9a2c` (`stage-3`) | `eac3ce7` | Accepted first pass; verifier 63+33+20 + scout 57/57; beats S3 baseline 4/4 seeds |
| 4 | `203ff9c` (`stage-4`) | `54e7de0` | 1 reject/repair (`e02c63c` → `203ff9c`, strict zlib + caching); beats S4 baseline 4/4 seeds |

How these were measured:

- **DeepSeek seats not in `usage.json`:** `harness usage` reads only Claude Code and Codex
  session logs, and every seat runs OpenCode (`DeepSeek-V4.1-Flash-1214`, API ID `deepseek-flash`), so `usage.json` does not
  capture these seats. All figures above come directly from OpenCode's local SQLite database
  (`~/.local/share/opencode/opencode.db`) matched to room `342a4024-2e77-46cd-a2f6-e8aee9211cde`.
- **Room trace & delivery window:** `room.json` (SHA-256 `b4181c79c94c5c2d27000be87bdb7b06db321bfafc765b9f95cac500b25b68fe`,
  14,706,791 bytes) contains **8,801 messages** spanning 19 Dec 2026 12:18:31 WAT to
  20 Dec 2026 07:47:32 WAT (lead 2,372, builder 3,110, verifier 2,332, scout 980, human 7:
  4 participant-added events + initial dispatch + 2 seat-restart nudges after a host reboot).
  Active model execution ran from **19 Dec 2026 16:06:45 WAT to 20 Dec 2026 01:57:42 WAT**
  (9 h 51 m wall-clock, including the ~22:38 WAT laptop reboot). Reciprocal `@handle` mentions
  occurred across five seat pairs (lead↔builder 59/42, lead↔scout 41/36, lead↔verifier 83/74,
  builder↔verifier 61/68, scout↔verifier 10/4).
- **Hardware:** no local model was used; all seats ran hosted DeepSeek API calls.
- **Most expensive seat:** `builder` ($1.7132 / 51.9% of total spend; 875 steps, 310.9M tokens).
- **Combined spend note:** **$3.3010** is the OpenCode-logged spend for the submitted Run 2 (`hunters-exposure-run2`) alone; an earlier exploratory Run 1 (`hunters-exposure-run`, retired and not submitted) logged **$2.8501**, for **$6.1511** combined across both runs.

## 9. What the factory cannot do (known weaknesses)

- **Held-back tests and held quarters are not in the package.** Only part of each stage's
  suite ships (the guide publishes the Exposure shares as 3% / 9% / 8% / 6%), and the graded
  quarters are held back. The ledger and spec-derived probes are the only defence; green
  shipped checks are not evidence of a stage. Evidence from this run: all 4 stages passed shipped isolated checks (`--all --mode isolated`), and verifier/scout wrote 183 independent probes on Stage 4 (150 verifier + 33 scout) that caught a tampered-export bug (`e02c63c`) not caught by the shipped suite.
- **Local fitness is a proxy.** `tools/sparring.py` optimises the specification's loss on
  local seeded quarters against the starting policy; it cannot guarantee the held-quarter
  Exposure score. Evidence: Run 2 scored 46.4/100 on `world_1` and 48.7/100 on `world_2` (up from 0/100 in Run 1), and beat the verifier's local baselines on 4/4 seeds at Stages 2, 3, and 4, while full `world_3`/`world_4` baseline runs stalled in Python.
- **Adapters are written during the run.** `oracle.py` and `sparring.py` are only as good as
  the adapter derived from the spec and simulator at run time; a wrong adapter creates a
  blind spot. Mitigation: scout and verifier derive checks independently and the spec wins
  any disagreement. Evidence: `scout` and `verifier` maintained separate probe suites (e.g., 57 independent scout probes on Stage 3, 33 on Stage 4) so blind spots in one suite did not mask failures.
- **OpenCode spend is not captured by `harness usage`.** It depends on reading provider
  usage records after the run; a missed export would leave §8 incomplete. Mitigation:
  record per-seat usage after each stage. Evidence: all 39 OpenCode sessions for room `342a4024-2e77-46cd-a2f6-e8aee9211cde` were exported from `~/.local/share/opencode/opencode.db` and recorded in §8 ($3.3010 across 2,208 steps).
- **Specification ambiguity is resolved inside the band.** Decisions are recorded in the
  ledger with reasons, but judges may have read an ambiguous sentence differently.
  Evidence: all stage requirement rows (S1-01..S1-45, S2-01..S2-30, S3-01..S3-17, S4-01..S4-19) were tracked in the ledger and verified against the written specs with zero human clarification messages.
- **One coordinator, sequential work orders per surface.** This avoids parallel-edit
  collisions and keeps the room trace clean, at the cost of throughput; the single
  verifier is a bottleneck on multi-probe stages.
- **Hosted providers are a dependency.** A provider outage or rate limit stalls a seat; no
  local fallback model is used by design.
- **The offline harness check builds nothing.** Gate 3 is `harness run --repo`; a fresh-clone
  check and a manual `RUN.md` start remain mandatory submission steps (see
  `SUBMISSION_CHECKLIST.md`).

## 10. Stand it up for another team

**Seven files to copy** into a fresh result repository, plus the generic `tools/` directory
and `docs/` reference material:

1. `.gitignore`
2. `README.md`
3. `FACTORY.md`
4. `mandates/lead.md`
5. `mandates/builder.md`
6. `mandates/verifier.md`
7. `mandates/scout.md`

Setup before the clock starts:

1. WSL2 Ubuntu with Python 3.12+, Git, Docker Desktop integration, Band Desktop 0.4.10+,
   and the kickoff checkout on the WSL filesystem (not `/mnt/c`). Create a venv inside it,
   install `harness/requirements.txt`, install Playwright Chromium, and time one
   `harness run --mode isolated` early.
2. Band Desktop: create a fresh room with four seats whose display names are exactly
   `lead`, `builder`, `verifier`, `scout` (mandate filenames are matched by lowercase
   alphanumeric slug). Give each seat its own identity, model and provider key in its own
   settings, matching the `Harness:`, `Model:` and `Provider:` lines in its mandate file.
   Confirm direct `@handle` messages reach each seat and each replies.
3. Fresh result repository at an absolute WSL path (e.g. `/home/<user>/band-work/result`),
   `git init -b main`, per-seat git name/email, and confirm each seat's working directory is
   that absolute path. Commit only the factory skeleton; leave `stage-N/` code to the band.
4. Empty agent memory: no saved/shared memory, no global `CLAUDE.md`/`AGENTS.md`, and no
   skill or instruction outside `mandates/` carrying track detail. Any standing instruction
   is part of the mandate and obeys the same generic rules.
5. Dispatch once. Either dispatch each stage specification in order (complete spec and task,
   paths, result repo, instructions) with nothing sent between dispatches, or dispatch all
   four up front using the guide's example prompt below, which names the spec files so the
   lead opens each only when its stage starts. Never send approvals, hints, clarifications
   or reruns.

```text
You are the lead seat for our factory. Build all four stages, coordinating the other
seats and keeping every stage in its own complete, buildable folder.

Workspace root: <WORKSPACE>
Working folder: <WORKSPACE>/starfield-buildathon-2026
Track: exposure
Result repository: <WORKSPACE>/band-work/result

Build each stage from its own spec, starting from the previous stage's code. Do not
open a later stage's spec until the stage before it is complete, and do not change a stage
folder once the next spec is open. Keep every seat busy within the current stage.

Specs: <WORKSPACE>/starfield-buildathon-2026/challenges/exposure/spec/stage-1.md to stage-4.md
Folder layout in the result repository: stage-1/, stage-2/, stage-3/, stage-4/.
Read each spec only when its stage starts and build what it asks.
Keep earlier stages unchanged. Each service needs its own Dockerfile, RUN.md and source.

Save wall-clock time: run independent work in parallel, such as reviewing while checks
run. Avoid repeating work another seat has already verified. Run one check at a time,
since parallel checks overload the machine and time out.
```

After the run, follow `SUBMISSION_CHECKLIST.md`: isolated checks, download `room.json`
unchanged, export `usage.json`, fill in the real numbers in this file, run the offline check
on a fresh clone, record the ≤ 5 minute video, produce the PDF and submit.

## 11. References

- `docs/FACTORY_BLUEPRINT_A.md` — design + mandates + gates (original)
- `docs/FACTORY_BLUEPRINT_B.md` — comparison, run plan, trap guard map, deliverables (original)
- `docs/BLUEPRINT_CHANGES.md` — changes made for genericity/legality
- `docs/video-plan.md`, `docs/pdf-outline.md`, `docs/research-part-c.md`
- `tools/README.md` — tool and adapter contracts
- `SUBMISSION_CHECKLIST.md` — ordered submission checklist
