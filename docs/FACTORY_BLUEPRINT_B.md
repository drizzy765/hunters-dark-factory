# Dark Factory — factory blueprint, Part B (comparison, run plan, traps, setup, deliverables)

Companion to Part A. All track facts come from the four `stage-N.md` files and `harness/check.py`; the
scores in §5 are judgement, labelled as such, not measurements.

---

## 5. Scored comparison of candidate factories (1 = worst, 10 = best; judgement)

Criteria carry the rubric weights in the label. "Genericity" is scored *risk-adjusted*: 10 = no
disqualification surface.

| Candidate | Exposure 30% | App 20% | Teamwork 25% | Genericity 25% | Offline reliability | Speed (tie-break) | Video wow | Total /70 |
|---|---|---|---|---|---|---|---|---|
| A. Toy template as shipped (coordinator / implementer / reviewer, no ledger, no probes) | 4 | 3 | 5 | 8 | 5 | 6 | 3 | **34** |
| B. Flat 5-seat swarm, every seat codes, no coordinator | 3 | 3 | 4 | 7 | 4 | 4 | 5 | **30** |
| C. Two parallel builders + one reviewer, shared repo, no ledger | 4 | 4 | 6 | 7 | 5 | 7 | 4 | **37** |
| D. Six-seat specialist band, parallel builders, per-stage rooms | 6 | 5 | 7 | 6 | 6 | 3 | 6 | **39** |
| E. **Four-seat ledger band + differential oracle + local fitness gate** (this design) | 8 | 7 | 8 | 9 | 8 | 8 | 9 | **57** |

Why each score moved (one line each):

- **A** — the toy mandates (read in full) have no ledger, no probe seat and no release evidence; a green
  shipped run is the only signal, and the guide says that is not evidence of a stage.
- **B** — no coordinator means no release gate and no ownership boundary; parallel edits to one repo
  collide, and "one seat carrying the work" is what gets read from the log.
- **C** — parallel builders without a ledger race each other on the same files and nobody owns coverage.
- **D** — per-stage rooms multiply the gate-1 surface (a mandate per seat per room) and per-stage pauses
  inflate the tie-break clock; extra seats do not add score (seat count is explicitly not scored).
- **E** — every release is gated on requirement coverage, adversarial invariants, isolated start and a
  local fitness score; the video has something no other team will show (a score moving in the room).

---

## 6. Stage-by-stage run plan with zero human input

**Setup before the clock starts (the only human work):**

1. Fresh room in Band Desktop; four seats created with the display names `lead`, `builder`, `verifier`,
   `scout`; each created with its own identity and its own model.
2. Fresh result repo at an absolute path, e.g. `/home/<user>/band-work/result`, initialised on `main`.
3. `mandates/` committed to the result repo, one file per seat, each starting with `Harness:` and `Model:`.
4. Empty agent memory: no saved memory, no global instruction file outside the mandates carrying track detail.
5. One dispatch message to `lead` in the room: workspace root, clone path, spec file paths, result repo
   path, the instruction to open each stage's spec only when its stage starts, and nothing else.
   (This is the guide's "Example prompt for your lead seat", verbatim, with the paths filled in.)

**Per-stage loop (the lead's only human-visible input was the dispatch):**

| Step | Owner | Action | Exit condition |
|---|---|---|---|
| 1 | lead | reads only the current stage spec, writes ledger rows R-sN-001… | every testable statement has a row |
| 2 | lead → scout | trap brief request for those rows | brief posted in one message, each trap tied to a row |
| 3 | lead → builder | work orders, one surface at a time | builder commits and posts the revision hash |
| 4 | lead → verifier | review request with revision + acceptance command | receipt posted (accept or reject with evidence) |
| 5 | verifier | runs shipped suite for stage N, the next-stage overshoot check, the probe set, isolated start, static anti-fit scan, local fitness run | all gates in §4 pass on one revision |
| 6 | lead | release: tag `stage-N-done`, post the release note to the room | no earlier stage regressed |
| 7 | lead | copy the released folder forward to `stage-(N+1)/`, delete any `.git` inside it, then open the next spec | the next spec is opened only after step 6 |

**Stop rules written into the lead mandate (so no human is needed):**
- Two failed repair rounds on the same requirement row → lead records the blocker, ships the previous
  released folder as the chain end, and writes the blocker into the final report.
- A later stage cannot be opened if the earlier one was not released: the chain scores nothing above it.

**Anti-rerun discipline (the guide calls a second dispatch of the same stage a rerun):**
- The operator touches the room exactly once. No "looks good, continue", no second prompt, no log pasted
  into the room. Everything the band learns about a failure comes from its own probe output.

**Timing budget** (tie-break = first-to-last seat message): target ≤ 12 min per stage of wall clock,
4 stages ≤ 50 min, because the local harness run in isolated mode is the slowest step and it is run once
per candidate revision, not per probe.

---

## 7. Spec traps most likely to zero a quarter, and the generic guard for each

The guard column names the mechanism in Part A that catches it **without the trap ever being written in a
mandate**. "Ledger" = G1 coverage; "probe" = G4 invariant probe; "delta" = scout's external-standard delta;
"fitness" = G6 local quarter simulation; "static" = G5 anti-fit / G7 cleanliness.

### Stage 1

| # | Trap | Guard |
|---|---|---|
| 1 | Validation order: token → caller permission → path ids → body → repeated idempotency key → `stale_time` → state. A service that validates body before path, or returns 404 before 403, answers the wrong code | probe: order-of-checks matrix, one request per pair of violations |
| 2 | Idempotency keys are scoped to the caller, survive token rotation, replay a refusal too, are recognised before `stale_time`, and survive a restart | probe: replay-equal probe (`world_1.replay_last` does exactly this) |
| 3 | Rule 4 is enforced by the simulator as a hard `WorldError`: a plan using fewer slots than allowed while a legal closing upgrade exists zeroes the quarter | fitness (the simulator raises on it) + probe that sweeps slot counts |
| 4 | "At most one upgrade per deployment and package", "only packages the deployment runs", "only released, not yanked, strictly newer", "only on a windowed day" | probe: plan legality sweeper |
| 5 | An exposure can open by advisory publication for a deployment scanned earlier; `opened_day` is the day rule 2 starts to hold, not the scan day | probe: publication-before-scan ordering case |
| 6 | `fix_by` bands (severity ≥90 → +7, 70–89 → +30, 40–69 → +90, <40 → +180) and `overdue` strictly greater | probe: boundary value at each band edge |
| 7 | Exposure `version` is the scan's text; a plan changes nothing the deployment runs until the team carries it out | probe: plan-then-scan ordering |
| 8 | Pagination: `after` is `<deployment_id>/<advisory_id>`, order is deployment then advisory, `limit` 1..500 default 100, `has_more` | probe: cursor walk must reconstruct the full list exactly |
| 9 | Token rotation: old token becomes unknown, a token any caller held is `409 token_taken`, the response never repeats the token | probe: rotation matrix |
| 10 | State transfer round-trip must reproduce every earlier completed response | probe: export → import → replay-all-responses equality |

### Stage 2

| # | Trap | Guard |
|---|---|---|
| 11 | Same package name in two ecosystems is two packages; records carry `ecosystem`; without it a package is `plain` | ledger row per record type + probe on a duplicate-name fixture |
| 12 | "Same version" is defined by the ecosystem's order, not by text: records keep the text the request wrote, the answer names the release as released | delta + probe: text-vs-equivalence pair (`2.0` and `2.0.0` are the same heron version) |
| 13 | `wren` is SemVer: build metadata ignored for precedence and equality, numeric versus alphanumeric pre-release identifiers, shorter pre-release is older | delta (SemVer 2.0.11) + probe: generated random version pairs against an independent comparator |
| 14 | `heron` is PEP 440-like: epoch first, release zero-filled to equal length, `dev < a < b < rc < final < post`, at most one suffix | delta (PEP 440) + probe: zero-fill and epoch domination cases |
| 15 | `crane` is dpkg-like but **the spec's character order is not dpkg's**: the spec puts the end of a run before any letter, letters before `.`, `.` before `+`; a seat that imports the real dpkg algorithm gets the punctuation order wrong | delta (state the departure, the spec wins) + probe: punctuation pairs |
| 16 | Slots: for the three non-plain ecosystems, all upgrades of one package to the same version on any number of deployments take **one** slot together; every `plain` upgrade takes its own slot | probe: slot cost function unit-checked against the sim's own cost rule |
| 17 | Yanked releases: not allowed as an upgrade target, but a scan may still report one; yank answers with the release's own text | probe: yank-then-plan case |
| 18 | Freezes `from..until` inclusive suppress upgrades whatever the windows; a team may freeze only its own deployments | probe: freeze boundary (day == from, day == until) |
| 19 | Dashboard: exact `data-testid`s, nothing rendered before `dashboard-open` succeeds, error state hides the fleet, first 50 rows in `GET /exposures` order, ids embed `/`, page loads nothing from another host | static + probe: HTML/JS scan for external URLs; browser walk of all states |

### Stage 3

| # | Trap | Guard |
|---|---|---|
| 20 | Requirements hold only for packages the deployment actually runs; `via` is the set of top-level packages that reach the vulnerable one, ordered by package name, no repeats, empty when none reaches | probe: graph fixture (chain, diamond, orphan) |
| 21 | Rule 3's third sentence (joint requirements) and rule 4's "set of upgrades for one deployment" make planning a per-deployment feasibility search, not a greedy one-by-one walk | probe: brute-force feasibility oracle for ≤4 packages compared against the planner's answer |
| 22 | `as_of` snapshots: exposures open at end of that day with the `version` and `via` they had then; `exploited`/`overdue` relative to `as_of`; weights on that day; `as_of` validated after `limit` and `after` | probe: replay the event log to that day and compare every field |
| 23 | Over-exposure is zero-loss: a plan that closes an exposure on a deployment outside its windows, or an upgrade whose requirement is broken by another upgrade | fitness (simulator raises) |

### Stage 4

| # | Trap | Guard |
|---|---|---|
| 24 | Amendments apply **from the amendment's day**, not retroactively; `withdrawn` makes the advisory cover nothing from the withdrawal day; amending/flagging a withdrawn advisory is `409 withdrawn` | probe: bitemporal fixture with amend-then-read-the-past |
| 25 | Stage 4 restates rule 5: `fix_by` is `opened_day` plus the band for the advisory's severity **on the day read** — so at stage 4 it does change with an amendment, contradicting the plain reading of stage 1. The spec wins | delta/ledger: row written from the stage-4 text, an explicit ledger note that it supersedes the earlier wording |
| 26 | Late scans: a scan may be up to 14 days below the highest accepted day, otherwise `409 stale_time`; `last_scan_day` is the highest scan day, not the last accepted; a late scan changes the past **and** what `known` shows | probe: late-scan inside and outside the 14-day window, both read modes |
| 27 | `known` is transaction time: day `as_of` as it was known at end of day `known`, "as if the only requests made were those accepted before it first accepted a request with a day greater than `known`" | probe: the exact as-if replay, comparing known-view against a replayed service instance |
| 28 | `exploited since`: `0 ≤ since ≤ day`, `since < published_day` is `409 before_publication`, `exploited_day` becomes `since` | probe: boundary fixture |
| 29 | Accepted risk: `until ≥ day`, unknown advisory or no open exposure is `409 not_exposed`, an accepted exposure is not overdue, has weight 0, and rule 4 does not count it on the plan's day; `accepted_until` is the highest `until` covering the day read | probe: acceptance window boundary + overlap of two acceptances |
| 30 | A failed upgrade leaves the deployment running the old version, and the scanner reports a change only when there is one | probe: simulated team failure |
| 31 | Import from the previous stage: a scan dated before the recorded highest day is `409 stale_time`; `known` must be at least that day | probe: import-then-backdated-scan |

**The one-line rule behind all 31:** the hidden suite tests the specification, so a requirement row without
a probe is an untested scoring unit. The factory's only defence that does not depend on luck is G1 coverage
(G1 gates release on every row having a passing, spec-cited probe).

---

## 8. WSL2 + Docker + BAND Desktop setup checklist

1. WSL2 Ubuntu, Python 3.12, `python -m playwright install --with-deps chromium` (the guide says the
   isolated run installs the browser inside Docker; the first isolated run is slower — time it early).
2. Docker Desktop with WSL2 integration; confirm `docker --version` from inside the distro.
3. `git config` name/email per seat so commits trace to seats.
4. Kickoff repo cloned on the WSL filesystem (not `/mnt/c` — inotify and file locking are slow there),
   venv created inside it, `pip install -r harness/requirements.txt`.
5. Band Desktop 0.4.10+; four seats, each with its own provider key entered in the seat's own settings;
   confirm direct `@handle` messages reach each seat and each seat replies.
6. Result repo at an absolute WSL path; confirm each seat's working directory is that path (a seat in a
   sandbox that cannot resolve `../` will create its own invisible repo).
7. Time a full `harness run --mode isolated` before the rehearsal day; if it exceeds ~4 min on the i5,
   drop the ambition to stage 3 and protect stages 1–3.
8. Rehearse on `toy` first: the toy ships its whole suite, so it proves the loop (3 of 4 toy specs) without
   proving the hidden-suite defence.

---

## 9. Deliverables

### FACTORY.md outline (the "Reusable" quarter of Factory 25%)

1. What the factory is: four seats, one ledger, one release gate.
2. Seat table: name, harness, model, provider, what it owns, average tokens and wall-clock per stage.
3. The loop: ledger → work order → commit → receipt → release; one worked example from this run.
4. Design decisions and why: why a ledger exists, why the reviewer never edits code, why the verifier runs
   a different model family from the builder, why the scout runs before code.
5. What it cost: tokens, dollars and minutes per stage, measured; which seat was the expensive one.
6. What failed and what the factory did about it: a real rejection from the room, the change it caused.
7. What the factory cannot do: the known weaknesses, with the evidence that proves they are known.
8. Stand-it-up instructions for another team: the seven files to copy and the one dispatch message.

### Video, ≤ 5 minutes

| Time | Shot |
|---|---|
| 0:00–0:30 | The room with four seats, one ledger file open beside it; state the claim: one dispatch, zero steering |
| 0:30–1:30 | The dispatch message being sent once, then hands off the keyboard completely |
| 1:30–2:30 | The scout's trap brief arriving, then the builder's commit hash, then the verifier's reject receipt with a failing probe |
| 2:30–3:30 | The fix landing, the receipt turning accept, the release note |
| 3:30–4:30 | The local fitness run: score before and after against the spec's own starting policy |
| 4:30–5:00 | The dashboard from the stage-2 build, and the last line: what shipped and what did not |

The guide is explicit that the video shows the factory working, not a slideshow about it.

### Presentation PDF outline

1. One-page architecture of the band; 2. The ledger and receipt schema; 3. Gates and what each caught;
4. Trap table with the one example per stage; 5. Costs and time; 6. The failure that mattered;
7. What we would change with another week; 8. Honest score estimate and where it comes from.
