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
