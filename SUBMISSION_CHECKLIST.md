# Submission checklist

Rules of the submitted run: **one dispatch per stage is the only human input**; no steering,
approvals, clarification answers, debugging hints or reruns from dispatch until the
coordinator's final report. Everything below is either before the clock starts, or the
operator's post-run export/verification work. Local git only until you push the result
yourself.

**Deadline: Tue 22 Dec 2026 17:00 UTC (6:00 PM WAT) — extended 24 hours by Starfield Labs on 21 Dec 2026.**

---

## A. Before the clock starts (setup)

### 1. Factory pre-flight (this repo, local)

- [ ] Run the mandate genericity check and confirm exit 0:
      `python3 tools/mandate_check.py --challenge-root /path/to/starfield-buildathon-2026 --track exposure`
- [ ] Run the credential scan and confirm exit 0:
      `python3 tools/credential_scan.py`
- [ ] Confirm `mandates/verifier.md` names the exact model id the verifier
      seat actually runs (currently `deepseek-flash`, DeepSeek API), and that every mandate's
      `Harness:`, `Model:` and `Provider:` lines match the configured seats.
- [ ] Confirm `stage-1/` … `stage-4/` contain only `.gitkeep` (no service code authored
      outside the BAND room).
- [ ] Confirm no `.env`, key, token, keypair or credential file is anywhere in the tree
      (`.gitignore` covers `.env*`, `*.key`, `*.pem`, `keypairs/`, `__pycache__/`, `.venv/`,
      `node_modules/`).
- [ ] Confirm `room.json` and `usage.json` do not exist yet.

### 2. Fresh BAND room

- [ ] Band Desktop 0.4.10+ signed in; create a **fresh room** (never reuse a practice room).
- [ ] Create **four seats** with display names exactly `lead`, `builder`, `verifier`,
      `scout` (lowercase slugs match `mandates/<seat>.md`; three or more required).
- [ ] Each seat has its own identity, harness (`OpenCode`), exact model, and provider key
      entered in that seat's own settings, matching the `Harness:`, `Model:` and
      `Provider:` lines in `mandates/<seat>.md`.
- [ ] Seat standing instructions are the generic mandate text only; no track detail in any
      seat profile, skill or global file.
- [ ] Add every configured seat to the room before the first handoff; confirm a direct
      `@handle` message reaches each seat and each seat can reply.

### 3. Fresh result repository

- [ ] Create a **fresh result repository** at an absolute WSL path (e.g.
      `/home/<user>/band-work/result`) — on the WSL filesystem, not `/mnt/c`. A separate
      `checks/` folder beside it (e.g. `../band-work/checks`) holds harness runs.
- [ ] Copy only the factory skeleton into it: `README.md`, `FACTORY.md`, `LICENSE`,
      `.gitignore`, `mandates/`, `tools/`, `docs/`, `SUBMISSION_CHECKLIST.md`, and the four
      empty `stage-N/.gitkeep` folders. Do **not** copy `room.json`/`usage.json`.
- [ ] `git -C <RESULT_REPO> init -b main`; set per-seat git `user.name`/`user.email` so
      commits trace to seats; make the skeleton commit only — never author code under
      `stage-N/`.
- [ ] Confirm each seat's working directory resolves to that absolute result-repo path
      (seats may not resolve `../`), and test `git -C <RESULT_REPO> status`.
- [ ] Docker daemon reachable from WSL (`docker --version`); kickoff checkout cloned on WSL
      with venv + `pip install -r harness/requirements.txt` + `python -m playwright install
      chromium`. Time one `harness run --mode isolated` early (the first isolated run
      installs the runner browser image and is slower).

### 4. Empty agent memory

- [ ] Clear saved/shared memory for all four seats and any carried-over practice-run
      memory.
- [ ] Confirm no global `CLAUDE.md`, `AGENTS.md`, skill, or instruction file outside
      `mandates/` carries track detail or prior-run hints.

### 5. Dispatch

- [ ] Dispatch each stage specification **in order**, with zero other input: paste the
      complete stage spec + task, workspace root, spec file paths, result repo absolute path,
      and the instruction to copy the previous stage folder forward and extend it.
      (Alternative allowed by the guide: one dispatch naming all four spec files, using the
      prompt in `FACTORY.md` §10 — the lead opens each spec only when its stage starts.)
- [ ] Confirm the dispatch includes no design choice, no verdict, and nothing from a later
      stage.
- [ ] After dispatch: **send nothing** until the coordinator's final report. No "looks good,
      continue", no approvals, no clarifications, no log pastes, no second dispatch of the
      same stage (a rerun).
- [ ] Confirm every delegated handoff in the room carries the complete task/spec text (not
      just a message id), and the lead retries any handoff reported as naming an absent seat.

---

## B. During the run

- [ ] Lead opens each stage's spec only after the previous stage is released and copied
      forward; no stage folder changes once the next spec is open.
- [ ] Each stage is built in its own folder `stage-N/` with its own `Dockerfile`, `RUN.md`
      and source; if a copied folder holds `.git`, it is deleted before commit.
- [ ] Verifier runs each stage's final check in **isolated mode**:
      `python3 tools/run_stage.py --track exposure --repo <RESULT_REPO> --stage N`
      (defaults to `--mode isolated`; a fresh `--out` directory per run; never hand-edit
      harness output).
- [ ] Stage acceptance evidence passes gates G1–G7 (ledger coverage via
      `tools/receipts.py`, claimed stage `N` with the next-stage overshoot failing as
      intended, isolated clean start, probes, anti-fit, local fitness via `tools/sparring.py`,
      cleanliness); rejections come back through the room and the fix lands in a new commit.
- [ ] If no stage-1 output is released, the chain ends at the last released folder; submit
      only the folders actually completed.
- [ ] Do not hand-edit or delete `room.json`/`usage.json` at any point; they do not exist yet.

---

## C. After the run (operator exports, measured docs, verification)

### 6. Export `room.json` unchanged

- [ ] In Band Desktop open the submitted room → `⋮` → **Open in Band** (Band console).
- [ ] In the console: room `⋮` → **Download → Download full session** (never **Download
      filtered**).
- [ ] Save the file **unchanged** as `room.json` at the root of the result repository
      (`mv ~/Downloads/<Room>.json <RESULT_REPO>/room.json`). Do not edit it.
- [ ] If `harness check` reports a credential in `room.json`, rotate the credential and
      replace only that value with `[REDACTED]` (the guide's rule); otherwise leave it
      untouched. Skim it for anything private automatic redaction would not catch.
- [ ] Do not commit `room-N.json` files alongside `room.json`.

### 7. Export `usage.json`

- [ ] From the kickoff checkout run the guide's command (the subcommand requires `--out`;
      do not redirect stdout into `usage.json`):
      `python -m harness usage <WORKSPACE> --out <RESULT_REPO>/usage.json`
- [ ] Read the listed sessions; leave out any session that touched the workspace but was not
      a seat's with `--exclude <session-id>` and rerun.
- [ ] Commit `usage.json`.
- [ ] Remember: `harness usage` reads only Claude Code and Codex logs. The four OpenCode
      seats (DeepSeek) will not appear — record their model, tokens, time and
      spend in `FACTORY.md` §8 from the provider usage records.

### 8. Fill in the factory document with measured results

- [ ] Replace every `TBD after real run` in `FACTORY.md` with measured values from the
      submitted run: per-seat tokens/cost/wall-clock (including DeepSeek seats not in
      `usage.json`), per-stage cost/time, the worked example, the real rejection and its
      fix, known-weakness evidence, fitness scores and the `usage.json` confirmation.
- [ ] Do not invent, estimate or round up any figure; if something was not measured, say so.
- [ ] Confirm `README.md` and `FACTORY.md` are final, not placeholders.

### 9. `harness check` on a fresh clone

- [ ] Push the result repository to a public GitHub repository yourself (the submission
      requires it).
- [ ] Clone it somewhere new (`git clone <url> <fresh-clone>`).
- [ ] From the kickoff checkout run:
      `python -m harness check <fresh-clone> --track exposure`
      Expect `ok — gates 1, 2 and the mandate part of gate 4 pass.`
- [ ] Run `python -m harness run --track exposure --repo <fresh-clone> --all --mode isolated`
      once and confirm the stage chain from `stage-1/` upward.
- [ ] Follow each stage's `RUN.md` by hand in a clean environment and exercise the UI (no
      offline check covers this; `stage-1/` is gate 3).
- [ ] Read `room.json` and confirm the reciprocal `@handle` exchange between two of your
      seats is present, and that git history was not amended, rebased or squashed.
- [ ] Re-read every mandate and ask whether a team building something else could use it.
- [ ] Skim the repository for anything private; rotate any credential found (deleting the
      line does not unpublish what was pushed).

### 10. Video (5 minutes maximum)

- [ ] Record in Band Desktop or Band console: **the room**, at least one real handoff
      between seats, and **the result** it produced (service/dashboard/harness report).
- [ ] Total length ≤ 5:00; follow `docs/video-plan.md`; real run only, no manufactured
      conflict, no slideshow-only.

### 11. Presentation PDF

- [ ] Follow `docs/pdf-outline.md`: architecture, ledger/receipt schema, gates and what
      each caught, trap examples, costs and time, the failure that mattered, what to change
      next, honest score estimate and source.
- [ ] Every number matches `FACTORY.md` and the submitted run.

### 12. Submit

- [ ] Submit through the announced submission channel: **public repository URL**,
      **presentation PDF**, **video**.
- [ ] Do this **before Mon 21 Dec 2026 17:00 UTC (6:00 PM WAT)**.
- [ ] Keep the submission receipt.
