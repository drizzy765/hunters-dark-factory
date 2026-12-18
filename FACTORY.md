# Dark Factory — `hunters`

Team: **hunters** (solo — Agoro Oluwatimilehin)
Track: **exposure**

> All figures that come from the submitted run are marked **TBD after real run** in this
> skeleton. They are filled with measured values after the submitted run, alongside the
> real work order, commit, receipt and failure evidence.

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

| Seat | Harness | Model | Provider | Owns | Avg tokens / stage | Avg wall-clock / stage |
|---|---|---|---|---|---|---|
| `lead` | OpenCode | deepseek-flash | DeepSeek API (hosted) | Intake, requirement ledger, work orders, release decision, final report. Writes no service code. | TBD after real run | TBD after real run |
| `builder` | OpenCode | deepseek-flash | DeepSeek API (hosted) | One work order at a time, the commit, the implementation note | TBD after real run | TBD after real run |
| `verifier` | OpenCode | deepseek-flash | DeepSeek API (hosted) | Independent verification, spec-derived probes, isolated run, receipt; never edits implementation or history | TBD after real run | TBD after real run |
| `scout` | OpenCode | deepseek-flash | DeepSeek API (hosted) | Trap brief, external-standard delta, probe design before code exists | TBD after real run | TBD after real run |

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

**Worked example from this run:** TBD after real run — one real work order → commit →
receipt (reject or accept) → release note sequence with the actual revision hashes.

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
  regressing against a previous report. Held quarters are not in the package, so local
  simulation is a proxy for the Exposure score; the actual local scores from the run are
  TBD after real run.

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

**A real rejection from the room and the change it caused:** TBD after real run.

## 8. What it cost (measured after the submitted run)

Per-seat spend and time. These are **TBD after real run**; no figure is estimated or
invented.

| Seat | Model | Provider | Input tokens | Output tokens | Cost (USD) | Wall-clock (minutes) |
|---|---|---|---|---|---|---|
| `lead` | deepseek-flash | DeepSeek API | TBD after real run | TBD after real run | TBD after real run | TBD after real run |
| `builder` | deepseek-flash | DeepSeek API | TBD after real run | TBD after real run | TBD after real run | TBD after real run |
| `verifier` | deepseek-flash | DeepSeek API | TBD after real run | TBD after real run | TBD after real run | TBD after real run |
| `scout` | deepseek-flash | DeepSeek API | TBD after real run | TBD after real run | TBD after real run | TBD after real run |

Per-model totals across all seats and stages (all seats run on OpenCode, so `harness usage`
does not read their session logs; these come from the providers' usage records and room-log
timestamps):

| Model | Provider | Seats | Input tokens | Output tokens | Cost (USD) | Wall-clock (minutes) |
|---|---|---|---|---|---|---|
| deepseek-flash | DeepSeek API | `lead`, `builder`, `verifier`, `scout` | TBD after real run | TBD after real run | TBD after real run | TBD after real run |
| **Total** | | | TBD after real run | TBD after real run | TBD after real run | TBD after real run |

| Stage | Wall-clock (minutes) | Tokens (all seats) | Spend (USD) | Notes |
|---|---|---|---|---|
| 1 | TBD after real run | TBD after real run | TBD after real run | TBD after real run |
| 2 | TBD after real run | TBD after real run | TBD after real run | TBD after real run |
| 3 | TBD after real run | TBD after real run | TBD after real run | TBD after real run |
| 4 | TBD after real run | TBD after real run | TBD after real run | TBD after real run |

How these will be measured:

- **DeepSeek seats not in `usage.json`:** `harness usage` reads only Claude Code and
  Codex session logs, and every seat runs OpenCode. Per-seat and per-model tokens, time and
  spend are taken from the provider usage records (DeepSeek API usage for `lead`, `builder`,
  `verifier` and `scout`), and wall-clock from the first-to-last seat
  message timestamps in the room log per stage. These figures are reported here because
  the guide requires the report, even though the seats do not appear in `usage.json`.
  Confirmation of what
  `usage.json` actually contains after the run: TBD after real run.
- **Delivery time (tie-break):** first-to-last seat text message in the room; total
  wall-clock TBD after real run.
- **Hardware:** no local model is used, so there is no local hardware spend; all seats are
  hosted APIs.
- **Most expensive seat:** TBD after real run.

## 9. What the factory cannot do (known weaknesses)

- **Held-back tests and held quarters are not in the package.** Only part of each stage's
  suite ships (the guide publishes the Exposure shares as 3% / 9% / 8% / 6%), and the graded
  quarters are held back. The ledger and spec-derived probes are the only defence; green
  shipped checks are not evidence of a stage. Evidence from this run: TBD after real run.
- **Local fitness is a proxy.** `tools/sparring.py` optimises the specification's loss on
  local seeded quarters against the starting policy; it cannot guarantee the held-quarter
  Exposure score. Evidence: TBD after real run.
- **Adapters are written during the run.** `oracle.py` and `sparring.py` are only as good as
  the adapter derived from the spec and simulator at run time; a wrong adapter creates a
  blind spot. Mitigation: scout and verifier derive checks independently and the spec wins
  any disagreement. Evidence: TBD after real run.
- **OpenCode spend is not captured by `harness usage`.** It depends on reading provider
  usage records after the run; a missed export would leave §8 incomplete. Mitigation:
  record per-seat usage after each stage. Evidence: TBD after real run.
- **Specification ambiguity is resolved inside the band.** Decisions are recorded in the
  ledger with reasons, but judges may have read an ambiguous sentence differently.
  Evidence: TBD after real run.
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
