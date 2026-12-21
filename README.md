# Dark Factory — hunters

**Team:** hunters (solo — Agoro Oluwatimilehin)
**Track:** exposure
**Event:** Starfield × BAND: Dark Factory
**Submitted run:** Run 2 — Band room `hunters-exposure-run2` (`342a4024-2e77-46cd-a2f6-e8aee9211cde`)

A reusable four-seat software factory (`lead`, `builder`, `verifier`, `scout`) running in
Band Desktop on OpenCode + `DeepSeek-V4.1-Flash-1214` (API ID: `deepseek-flash`). All four stages (`stage-1/` through `stage-4/`)
were built, verified, repaired, and tagged solely by the four Band seats inside the room.

> **Post-run documentation note:** `README.md` and `FACTORY.md` were updated after the
> submitted run to record measured room, benchmark, and OpenCode usage figures. No files
> inside `stage-1/`–`stage-4/`, `mandates/`, or `room.json` were modified after the run.

## Submitted run at a glance

| Stage | Released commit | Tag | Isolated harness (`--mode isolated`) | Full-scale load (verifier C4) | Policy benchmark |
|---|---|---|---|---|---|
| 1 | `493479b` (released `f64b097`) | `stage-1` | PASS — claims stage 1 | 7,700 req, 0 errors, max normal 0.302 s | `world_1` proxy **46.4 / 100** (seeds 1–3; slowest 0.070 s) |
| 2 | `ed924cf` (released `4fbe72c`) | `stage-2` | PASS — claims stage 2 | 17,864 req × 3 runs, 0 errors, max normal 0.325 s | `world_2` proxy **48.7 / 100** (seeds 1–3; slowest 0.129 s) |
| 3 | `1ac9a2c` (released `eac3ce7`) | `stage-3` | PASS — claims stage 3 | 15,547 req × 3 runs, 0 errors, max normal 0.393 s | `world_3` candidate 0 errors (0.146–0.173 s); beats verifier S3 baseline on 4/4 seeds |
| 4 | `203ff9c` (released `54e7de0`) | `stage-4` | PASS — claims stage 4 | 15,653 req × 4 runs, 0 errors, max normal 0.426 s (0.328 s fresh) | `world_4` candidate seed 1: 0 errors (0.317 s); beats verifier S4 baseline on 4/4 seeds |

- **Total OpenCode spend (estimated):** **$3.30** (`$3.300958` catalog estimate across 2,208 `DeepSeek-V4.1-Flash-1214` (API ID: `deepseek-flash`) steps and 496.1M total tokens, 98.6% cache-read).
- **Room trace (`room.json`):** 14.7 MB unmodified Band full-session export, **8,801 messages**, reciprocal `@handle` collaboration across five seat pairs, three real verifier-rejected candidates repaired by `builder` (`5b1882d` → `493479b`, `01339a7`/`f2975d8` → `ed924cf`, `e02c63c` → `203ff9c`).
- **Offline gates:** `python -m harness check --track exposure` PASS (`ok — gates 1, 2 and the mandate part of gate 4 pass`), `mandate_check.py` PASS (4 files, 0 problems), `credential_scan.py` PASS (35 files, 0 problems).

> **Combined spend note:** **$3.3010** is the OpenCode-logged cost for the submitted Run 2 (`hunters-exposure-run2`) alone; an earlier exploratory Run 1 (`hunters-exposure-run`, retired and not submitted) logged **$2.8501**, for **$6.1511** combined across both runs.

## Factory iteration (Run 1 → Run 2)

After an earlier Run 1 completed all four stages for ~$2.85 but tied the starting policy on
Stage 2 (`0/100`) and timed out past the 1 s `POST /plans` ceiling on Stages 3 and 4, we
upgraded the generic mandates (`3767fa0`, still 0 track terms) to require full-scale latency
gates (< 0.5 s normal / < 5 s reset-import) and beating the spec's starting policy on every
stage, then launched a fresh Band room (`hunters-exposure-run2`) with empty memory. That
single generic factory upgrade lifted Stage 2 from `0/100` to `48.7/100`, eliminated all
> 1 s timeouts on Stages 3 and 4, and caught three real defects before release.

## Run integrity & transparency

- **`usage.json` and OpenCode spend:** No seat appears in `usage.json` because `harness usage` reads Claude Code and Codex logs only (an unrelated pre-run Dec 17 session, `7d6b767b-c503-4e3f-a6b0-ac17340fc85d`, was excluded via `--exclude`). All four seats ran on OpenCode (`DeepSeek-V4.1-Flash-1214`, API ID: `deepseek-flash`), with measured spend of **$3.3010** across 39 sessions / 2,208 steps / 496.1M tokens documented in `FACTORY.md §8`.
- **Two host-reboot resumption messages in `room.json`:** After the initial dispatch (`2026-12-19T14:47:36Z`), two human messages appear in `room.json` following host/runtime restarts — `2026-12-19T18:47:55Z` (`"...Your runtime restarted — please finish and post your Stage 1 receipt for 5b1882d"`) and `2026-12-19T22:12:43Z` (`"...Your runtime restarted — please proceed with lead's Stage 3 Trap Brief request"`). Both were restart resumption prompts only, with no task steering, code hints, or design input.
- **Git commit authorship vs. room trace:** Every commit is authored by the host machine's git identity (`drizzy765` / `Agoro Oluwatimilehin`) because the four OpenCode seats executed git commands on the shared host checkout. Seat provenance traces directly into `room.json`, where `builder`, `verifier`, and `lead` cite exact commit hashes alongside full receipts (e.g., `203ff9c` appears in 102 room messages).
- **Delivery time vs. active model time:** Measured per the guide's rule (first seat message `2026-12-19T15:06:44Z` to last seat message `2026-12-20T06:47:32Z`), total delivery span is **15 h 41 m**. Active OpenCode wall-clock window was **9 h 51 m** (591 min; cumulative seat step-time **8 h 37 m**).

## Repository layout

| Path | What it is |
|---|---|
| `README.md` | This overview: Run 2 results, layout, verification commands |
| `FACTORY.md` | Full factory design, seats, 7 release gates, Run 2 rejections/repairs, measured costs, and known weaknesses |
| `RELEASES.md` | Per-stage release notes and verifier receipt summaries written by `lead` during the run |
| `mandates/` | Four generic seat mandates (`lead.md`, `builder.md`, `verifier.md`, `scout.md`); 0 Exposure vocabulary |
| `stage-1/` … `stage-4/` | Complete, self-contained Dockerized services (`app.py`, `Dockerfile`, `RUN.md`) authored solely by the Band seats |
| `room.json` | Unmodified full-session Band export for `hunters-exposure-run2` (added after the run) |
| `usage.json` | Output of `python -m harness usage` (0 Claude/Codex seat sessions; all four seats ran OpenCode, see `FACTORY.md §8`) |
| `tools/` | Generic factory helpers (`mandate_check.py`, `credential_scan.py`, `receipts.py`, `run_stage.py`, `sparring.py`, `oracle.py`) |
| `docs/` | Factory blueprints, changes log, and deliverable outlines |
| `SUBMISSION_CHECKLIST.md` | Ordered pre-flight, run, and submission checklist |
| `LICENSE` | MIT — Agoro Oluwatimilehin |

## How to verify this submission

From the `starfield-buildathon-2026` kickoff checkout (with Docker running):

```sh
# 1. Offline gates (mandates, room.json, credentials)
python -m harness check /path/to/hunters-dark-factory --track exposure

# 2. Isolated clean-container checks across all four stages and upgrade paths
python -m harness run --track exposure --repo /path/to/hunters-dark-factory --all --mode isolated

# 3. Standalone generic mandate & credential scans
python3 tools/mandate_check.py --challenge-root /path/to/starfield-buildathon-2026 --track exposure
python3 tools/credential_scan.py
```

To run the final Stage 4 service and inspect the live dashboard directly, follow `stage-4/RUN.md`.

## License

MIT — see `LICENSE`.
