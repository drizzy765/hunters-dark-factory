# Release notes — Exposure (run 2, room 342a4024-2e77-46cd-a2f6-e8aee9211cde)

## Stage 1 — Exposure service

- **Released revision:** `493479b8764facefe20a4fdc27732fa2f74713fb` (tag `stage-1`)
- **Released folder:** `stage-1/` (`app.py`, `Dockerfile`, `RUN.md`)
- **Ledger rows:** S1-01..S1-45 all accepted against `493479b` (WO-2 repair of `5b1882d`).
- **Verifier receipt:** PASS in room `342a4024-2e77-46cd-a2f6-e8aee9211cde`
  (`factory/verifier-stage1/artifacts/receipt-493479b.md`). C1 build/start/health PASS;
  C2 isolated 8/8 PASS; C3 probes 63/63 PASS; C4 full-scale load PASS 7,700 requests,
  0 errors, max normal `GET /_test/export` 0.302 s (gate 0.5 s), max reset/import
  `POST /_test/import` 1.553 s (gate 5 s), rerun 0.429 s / 1.489 s; C5 quarter loss
  strictly below §14 baseline on seeds 1-4; no credential/secret; source in `stage-1/` only.
- **Repair history:** candidate `5b1882d` was REJECTED on S1-03/S1-45 (full-scale export
  6.332 s, concurrent scan 1.162 s, import timeout 15.143 s); repaired at `493479b`
  (stage-1/app.py only), then accepted.
- **Carried forward:** `stage-1/` files copied to `stage-2/` as the starting point for
  stage 2. `stage-1/` is frozen from this point.

## Stage 2 — Ecosystems, version orders, plans, yanks, freezes, dashboard

- **Released revision:** `ed924cfc9d384dab7d22cda2ed514ac438d62b58` (tag `stage-2`)
- **Released folder:** `stage-2/` (`app.py`, `Dockerfile`, `RUN.md`)
- **Ledger rows:** S2-01..S2-30 and regression S1-01..S1-45 all accepted against `ed924cf`
  (WO-5 repair of `f2975d8`; WO-4 export/state refactor of `01339a7`).
- **Verifier receipt:** PASS in room `342a4024-2e77-46cd-a2f6-e8aee9211cde`
  (`factory/verifier-stage2/artifacts/receipt-ed924cf.md`). C1 build/start/health +
  dashboard Playwright PASS; C2 isolated 8/8 and 12/12 PASS (stage 3 overshoot fails,
  claims stage 2); C3 stage-1 regression 63/63 + stage-2 probes 33/33 PASS including
  restart persistence, stage-1 v3 import/replay and dashboard live data; C4 three
  full-scale runs PASS 17,864 requests, 0 errors each, max normal/scan 0.3246 s / 0.2900 s
  / 0.2847 s (gate 0.5 s), max export 0.2909 s, max import 2.6376 s (gate 5 s); C5 quarter
  seeds 1-4 strictly below §14 baseline (327,298/217,849/540,031/211,897 vs
  533,056/404,536/1,290,268/512,852); C6 scope/secrets PASS.
- **Repair history:** `01339a7` REJECT on full-scale export latency (1.053 s); export/state
  refactor fixed it but a fresh run on `f2975d8` hit an intermittent plan-phase scan tail
  (0.651 s > 0.5 s gate); WO-5 disabled WAL autocheckpoint at `ed924cf`, verified across
  three full-scale runs with no tail spike.
- **Carried forward:** `stage-2/` files copied to `stage-3/` as the starting point for
  stage 3. `stage-2/` is frozen from this point.

## Stage 3 — Requirements, top-level via, dependency plans, as_of history, stage-2 import

- **Released revision:** `1ac9a2c28bc4e9375b68f11af85ad3f020ca8a55` (tag `stage-3`)
- **Released folder:** `stage-3/` (`app.py`, `RUN.md`, `Dockerfile`)
- **Ledger rows:** S3-01..S3-17 and regression S1-01..S1-45, S2-01..S2-30 all accepted
  against `1ac9a2c`.
- **Verifier receipt:** PASS, failing rows none
  (`factory/verifier-stage3/artifacts/receipt-1ac9a2c.md`). C1 build/start/health +
  Playwright dashboard with live stage-3 data (0 external requests, 0 console errors);
  C2 isolated harness stages 1,2,3 pass, stage 4 overshoot fails, claimed stage 3;
  C3 verifier stage-1 63/63, stage-2 33/33, stage-3 20/20, stage-2 checks incl. quarter
  and LOAD2 PASS, scout independent suite 57/57; C4 three full-scale runs 0 errors,
  15,547 req/run, max normal 0.335/0.276/0.393 s (gate 0.5 s), max reset/import
  1.222/0.950/1.224 s (gate 5 s); C5 plan quality strictly beats independent stage-3
  starting policy on seeds 1-4 (1,383,910/3,385,565/2,944,790/2,938,105 vs
  1,476,850/3,541,030/3,077,490/3,086,210); stage-2 scenario benchmark PASS; C6 scope
  only stage-3/app.py + stage-3/RUN.md, stage-1/2 unchanged, no credentials.
- **Carried forward:** `stage-3/` files copied to `stage-4/` as the starting point for
  stage 4. `stage-3/` is frozen from this point.

## Stage 4 — Amendments, withdrawals, late scans, known reads, accepted risk, stage-3 import

- **Released revision:** `203ff9c1633c6b3ab7be99600147023f4e23542a` (tag `stage-4`)
- **Released folder:** `stage-4/` (`app.py`, `RUN.md`, `Dockerfile`)
- **Ledger rows:** S4-01..S4-19 and regression S1-01..S1-45, S2-01..S2-30, S3-01..S3-17
  all accepted against `203ff9c` (WO-4-2 repair of `e02c63c`).
- **Verifier receipt:** PASS, failing rows none
  (`factory/verifier-stage4/artifacts/receipt-203ff9c.md`). C1 build/start/health +
  Playwright dashboard with live stage-4 data (risk 270, 1 exposure, 0 external requests,
  0 console errors); C2 isolated harness stages 1-4 pass, claimed 4; C3 verifier probes
  150/150 (stage-1 63, stage-2 33, stage-3 20, stage-4 34 incl. tamper probes), scout
  probes 33/33, tampered stage-2/3/4 exports and cached idempotency payloads rejected 422
  with state unchanged; C4 four full-scale runs 0 errors, 15,653 req/run, max normal
  0.4258/0.2631/0.3183 s repeated + 0.3284 s fresh container (gate 0.5 s), max
  reset/import 2.078/2.793/1.955/2.162 s (gate 5 s); C5 stage-4 policy strictly beats
  independent S4-19 starting policy on seeds 1-4 (1,457,255/1,517,145;
  3,291,860/3,429,995; 2,923,175/3,001,240; 2,821,305/3,070,240), stage-3 and stage-2
  benchmarks PASS; C6 scope only stage-4/app.py, stage-1/2/3 unchanged, credential scan
  clean, stage-4 round-trip and genuine stage-3 fixture import/replay PASS.
- **Repair history:** `e02c63c` REJECTED on S1-41/S4-18 (tampered export accepted due to
  non-strict zlib decode; `zlib.decompress` ignored trailing bytes) and C4 latency on a
  loaded host (0.717/0.797 s normal). WO-4-2 (`203ff9c`, stage-4/app.py only) added strict
  zlib/base64 validation for all export and cached-idempotency payloads and read/scan
  response caching; quiet-host C4 re-measurement passed.
- **Final stage:** stage 4 is the last stage of the Exposure run-2 chain; all requirement
  rows accepted, no blockers.
