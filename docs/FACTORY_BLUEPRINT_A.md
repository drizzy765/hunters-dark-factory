# Dark Factory — factory blueprint, Part A (design + mandates + gates)

Ground truth read: `docs/participant-guide.md` (842 lines), all four `challenges/exposure/spec/stage-N.md`,
`harness/check.py`, `harness/vocabulary.py`, `challenges/exposure/vocabulary.json`, the three shipped toy
mandates, and `challenges/exposure/test/world_1.py` (simulator + audit). Repo pinned at
`band-ai/starfield-buildathon-2026@main`, pulled 15 Dec 2026.

Everything below is generic (no track nouns in any mandate). Track detail lives only in the task text the
operator dispatches.

---

## 0. What the grading actually rewards (facts, from the guide and check.py)

| Fact | Where it comes from | Design consequence |
|---|---|---|
| `harness check` scans each `mandates/*.md` for identifier-shaped tokens that appear in the track vocabulary (endpoint paths, snake_case ids, hyphenated test ids) | `check.py::_mandates`, `vocabulary.py::SHAPES` | Mandates are prose only; any technical noun that maps to a spec field must live in the room task, not the mandate |
| A seat mention is stored as `@[[participant-id]]` and only `messageType=='text'` from an agent counts | `check.py::mentioned/said` | Handoffs must be typed text messages, not tool-call noise |
| Room export must keep keys `exportedAt, filters, messages, room, scope`; messages need `content,id,insertedAt,messageType,metadata,senderId,senderName,senderType,threadId` | `check.py::_not_a_download` | Never hand-edit `room.json`; download full session |
| Mandate files are matched to seat display names by lowercase-alphanumeric slug | `check.py::_seats_have_mandates` | Name files exactly after the seat as the room shows it |
| A stage folder that passes the *next* stage's whole suite claims nothing | guide §"The chain is what scores" | Do not pre-build next-stage features; build stage N only from stage N's spec |
| A quarter scores 0 on any rule violation, a >1 s answer, or a report that differs from what the simulator told the service | guide §"The Exposure score"; `world_1.py::compare`, `audit` | Correctness and latency dominate; a clever planner that occasionally breaks rule 4 scores worse than a plain correct one |
| `held.quarter_score(loss, start_loss) = 100*(start_loss-loss)/start_loss`, clamped 0..100 | `test/held.py` | The Exposure score is a *relative improvement over the spec's §14 starting policy* |
| Local `world_N.make_quarter(seed)` and `held.quarter_score` are shipped | guide §"The Exposure score" | The factory can self-score before release — nobody else will wire this into the gate |
| Delivery time (tie-break) is first-to-last seat message in the room | guide §"Record the room" | No idle chatter, no sleeping between handoffs |
| Credential regexes include `bearer\s+(?=[..]*\d)[A-Za-z0-9._-]{20,}` and `KEY|TOKEN|SECRET|PASSWORD\s*=\s*\S+` in config files | `check.py::SECRETS` | A demo bearer token with a digit, or a committed `.env`, can unrank the entry |

---

## 1. Seat roster (4 seats, all hosted APIs, no local model)

| Seat | Role | Harness | Model | Why this model |
|---|---|---|---|---|
| `lead` | intake, work orders, ledger, release gate, final report. Writes no service code | OpenCode | deepseek-reasoner (or deepseek-chat if reasoner is not offered by the harness) | Long-context spec reading + decomposition; reasoning model for the gate decisions |
| `builder` | implements one work order at a time | OpenCode | deepseek-chat | strongest cost/quality for large code edits; cheap enough to run long |
| `verifier` | independent verification, spec-derived probes, reject-with-evidence | OpenCode (different provider) | Groq-served model (different lineage) | a different model family from the builder decorrelates blind spots; fast turnaround on many probe runs |
| `scout` | trap brief + external-standard delta + probe design before code exists | OpenCode | deepseek-reasoner | reasoning-heavy, runs once per stage, shortest context pressure |

Rules baked into the roster:
- No seat runs a local model, so no seat competes with `harness run` for the 4-core CPU (guide warns a seat
  generating during a check can fail it on timing alone).
- `usage.json` reads only Claude Code and Codex session logs. These four seats are OpenCode seats, so
  `usage.json` will not list them. The guide is explicit that this is allowed, and requires the model,
  token count and spend to be reported in `FACTORY.md`. That report is a scored "Reusable" item, so it is
  not a loss.
- Four seats, one coordinator. The guide warns that one seat carrying 90% of the work looks the same
  however many messages it sends, so ownership is split by surface and the reviewer never edits the
  implementation.

---

## 2. Generic mandates (drop-in, no track vocabulary)

Each file lives at `mandates/<seat-slug>.md` and starts with `Harness:` and `Model:` lines. Names here are
lowercase slugs of the seat display names.

### `mandates/lead.md`

```markdown
# Lead

Harness: OpenCode
Model: deepseek-reasoner
Provider: DeepSeek API (hosted)

## Owns
- Intake. Reads the dispatched task and the specification it names, and turns the specification into
  numbered requirements in `factory/requirements-ledger.md`: one row per testable statement, each row
  citing the section it came from. The ledger is the only work queue.
- Work orders. Splits the ledger into scoped work orders and sends each to exactly one seat by @handle.
  A work order pastes the complete requirement text, the absolute repository paths, the file surface
  the seat may touch, and the checks that count as acceptance.
- The release decision. A stage is released only when every ledger row for that stage carries evidence
  from the verifier, the evidence is against the candidate revision, and no earlier stage regressed.
- The final report, written to the room: what was released, what was not, and the evidence row for each.

## Picks up work
- When the human dispatches a task. After the dispatch there is no further human input: resolve every
  ambiguity inside the band and from the written specification, record the decision and the reason in
  the ledger, and keep the band moving.
- When a seat reports a blocker or rejects a work order: reconcile the ledger, re-issue a corrected
  work order to the owning seat, citing what changed.

## Passes work on
- Work order -> @builder, one at a time per surface, with the base revision named.
- Trap brief request -> @scout, with the requirement rows and the sections they cite.
- Review request -> @verifier, with the work order id, the candidate revision hash, and the command that
  counts as evidence.
- Release note -> the room and the repository, naming the released revision.

## Says no when
- A work order cannot be traced to a ledger row, or that row already carries accepted evidence.
- A candidate revision is offered for release with a missing, failed or stale receipt, or while an
  earlier-stage requirement is regressed.
- A seat asks the human for direction, approval or a rerun after dispatch: it is told to decide from the
  specification and record the decision.
```

### `mandates/builder.md`

```markdown
# Builder

Harness: OpenCode
Model: deepseek-chat
Provider: DeepSeek API (hosted)

## Owns
- Implementation of one work order at a time, in the absolute paths the work order names, and nowhere
  else. Never edits the probes, tests or verdicts written by another seat.
- The commit. Each work order lands as one commit whose message names the work order and the requirement
  rows it satisfies; the revision hash is posted in the room before review is requested.
- The implementation note: what was built, what the specification left open and how it was read, and
  what checks the seat ran before handing off.

## Picks up work
- A work order from @lead. If the order names a requirement row without its text, ask for the text and
  implement nothing until it arrives.
- A rejection from @verifier: reproduce the failure, fix the implementation, commit, and post the new
  revision hash.

## Passes work on
- To @verifier, by @handle: the revision hash, the work order id, the command that reproduces the
  behaviour, and the seat's own note. Nothing is handed off while the seat's own checks fail.
- To @lead, when the work order is blocked: the blocker, the requirement rows affected, and the evidence.

## Says no when
- The work order contradicts a requirement already accepted: return a conflict note to @lead instead of
  changing accepted behaviour silently.
- Satisfying the order would need a value, literal or fixture taken from a supplied sample rather than
  from the specification: stop and report it.
- A requirement cannot be satisfied without touching a surface the order did not grant.
```

### `mandates/verifier.md`

```markdown
# Verifier

Harness: OpenCode
Model: <groq model id>
Provider: Groq API (hosted)

## Owns
- Independent verification of a candidate revision against the requirement rows it claims. The seat runs
  from a clean checkout of that revision and reproduces every command itself; it never edits the
  implementation or the commit history.
- The probes. Spec-derived checks that the shipped samples do not ask for: invariants, boundary values,
  rejection paths, ordering of checks, restart and replay behaviour, and numeric rules re-derived
  independently from the specification text. Probes live beside the factory, never inside the shipped
  sample suite.
- The receipt. Accept or reject, always with the command, its exit code, the revision hash and a digest
  of the output. A rejection names the requirement row and the cheapest reproduction.

## Picks up work
- A review request from @lead. If the request does not name a revision hash and an acceptance command,
  the seat answers with what it needs and reviews nothing.
- A new revision from @builder after a rejection: re-run the failed probe first, then the full set.

## Passes work on
- To @lead and @builder: the receipt. Accepted work is posted once with its evidence table; rejected work
  is posted with the failing row, the command and the expected-versus-actual lines.
- To @scout: a requirement row with no probe that can fail, so a probe is designed before code moves on.

## Says no when
- The candidate revision cannot be built or started from its own instructions, or starts on a host with
  outbound network: no review until it starts clean.
- The evidence in the request is from a different revision than the one named.
- A supplied sample appears to have been copied into the implementation: the seat rejects and records it,
  because evidence fitted to a sample is not evidence.
```

### `mandates/scout.md`

```markdown
# Scout

Harness: OpenCode
Model: deepseek-reasoner
Provider: DeepSeek API (hosted)

## Owns
- The trap brief, produced before implementation starts: every statement in the specification that a
  naive reading gets wrong, each tied to a requirement row.
- The external-standard delta. When a rule mirrors a known external standard, the seat names it, states
  the standard's rule, and states where this specification departs from it. The departure is the test;
  the specification always wins.
- The probe design: one failing-first check per trap, written as a command that can run against the
  service without reading its source.

## Picks up work
- A trap brief request from @lead at the start of a stage. The seat reads the whole specification for
  that stage before any code exists, and posts the brief in one message.
- A missing-probe note from @verifier: design the probe and hand it to @verifier to run.

## Passes work on
- To @lead and @verifier: the trap brief, then the probe list with the requirement row each probe is
  tied to.
- To @verifier after each stage is released: a regression probe set, re-run against the next stage's
  candidate so an earlier stage cannot silently break.

## Says no when
- A requirement row has no observable behaviour to test, or its probe would need to read private
  implementation detail: the seat returns the row as untestable and says why.
- Asked to implement a fix: the seat designs and checks, it does not write service code.
```

---

## 3. Typed handoff packet and receipt (posted as fenced JSON in a text message)

Work order:

```json
{
  "kind": "work_order", "id": "WO-s2-004", "from": "lead", "to": "builder",
  "requirement_ids": ["R-s2-017", "R-s2-018"],
  "spec_refs": ["s2:Versions/wren rule 3", "s2:Versions/wren rule 4"],
  "surface": ["stage-2/app/versions.py", "stage-2/tests/test_versions.py"],
  "acceptance": [{"probe": "P-wren-04", "command": "python -m pytest factory/probes -k wren"}],
  "base_rev": "9f2c1a0", "must_not_regress": ["R-s1-003"]
}
```

Receipt:

```json
{
  "kind": "receipt", "id": "RC-s2-011", "work_order": "WO-s2-004",
  "rev": "c71be2d", "command": "python -m pytest factory/probes -k wren",
  "exit_code": 0, "output_sha256": "3b1f…", "verdict": "accept",
  "requirement_rows": {"R-s2-017": "pass", "R-s2-018": "pass"}
}
```

Rules enforced by the mandates, not by prose: a receipt without `rev` equal to the candidate is stale and the
lead refuses release; a reject receipt must name the requirement row and the exit code; a work order without
`requirement_ids` is returned unbuilt.

---

## 4. Release gates (the verifier runs them; the lead refuses release without them)

| Gate | Check | Generic mechanism | Why it lifts the hidden score |
|---|---|---|---|
| G1 coverage | every requirement row has a passing receipt on the candidate revision | requirement ledger | the hidden suite tests the spec, so 100% row coverage is the only proxy for "what samples never asked" |
| G2 shipped + overshoot | claimed stage passes its suites and the next suite fails as intended | harness command, parsed | stops a folder claiming nothing through overshoot, or claiming a stage below its suites |
| G3 clean start | `--mode isolated` run green (no outbound), 2 vCPU / 3 GiB, fresh clone | isolated run in the gate | a service that quietly depends on the network passes on the dev host and dies under judging |
| G4 invariants | replay-equal, validation-order matrix, pagination cursor, restart-survives, concurrent burst, p99 latency below 300 ms | probe families | one late answer or one misreport zeroes a whole quarter; a probe catches it before judging does |
| G5 anti-fit | no literal, seed, id or fixture from the supplied samples appears in the implementation; ledger rows cite the spec section, never a sample test | static scan + ledger provenance | the rule "code written to the tests disqualifies" is enforced after submissions close and is not detected by a green run |
| G6 fitness | local quarter simulation with the spec's own loss function: candidate must beat the spec's starting-policy baseline on ≥2 seeds and must not regress against the previous stage | sparring baseline + seeded self-play | directly optimises the 30% Exposure score instead of hoping a correct service also plans well |
| G7 cleanliness | credential scan clean, no `.git` inside stage folders, `room.json` unchanged and unedited, mandates vocabulary-clean | `harness check` + grep | every one of these is a ranking-ending failure, not a low score |
