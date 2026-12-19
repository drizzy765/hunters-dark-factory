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
