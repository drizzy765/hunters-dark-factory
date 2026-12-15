# Blueprint changes made while building this repository

The original blueprints live unchanged in this folder as `FACTORY_BLUEPRINT_A.md` and
`FACTORY_BLUEPRINT_B.md` (moved here from `Documents/dark-factory/`). This file records
what changed when turning them into the factory repo and submission skeleton.

## Mandates (`mandates/*.md`)

1. **Metadata lines moved to the top.** Each mandate now begins with `Harness:`,
   `Model:` and `Provider:` lines as required by the submission rules, followed by the
   `# <Seat>` heading and the four required sections (`## Owns`, `## Picks up work`,
   `## Passes work on`, `## Says no when`). Blueprint A put the heading first.
2. **Verifier model stays a placeholder.** Blueprint A names it `<groq model id>` because no
   concrete Groq model was chosen. It is kept as `Model: <groq model id>`; replace it with
   the exact Groq-hosted model id configured on the verifier seat before the submitted run.
3. **Generic additions to `lead.md`** drawn from Blueprint B §6 and the participant guide,
   all track-agnostic:
   - stop rule: two failed repair rounds on one row stop that stage, record the blocker,
     and do not open a later stage while an earlier one is unreleased;
   - a delegated handoff carries the complete task and specification text for its rows
     (split into numbered direct messages when long); pointing at a message id is not a
     handoff;
   - confirm every configured seat is in the room before the first handoff, and retry a
     handoff that reports a named seat absent;
   - refuse a change to a released stage folder after the next stage's spec is open.
4. **No Exposure vocabulary in any mandate.** Blueprint A's mandates were prose-only; they
   were checked with the harness's own vocabulary scan (`tools/mandate_check.py` and
   `python -m harness check`'s `_mandates`). No endpoint paths, field names, error codes
   or test ids appear in `mandates/`.

## FACTORY.md

5. **Packet schema examples made generic.** Blueprint A §3 used track-specific example
   values (an ecosystem name and a track-specific file name) in the work-order and receipt
   examples. `FACTORY.md` keeps the same field names — they are factory packet fields, not
   service fields — but uses neutral placeholders in the examples.
6. **All run-derived numbers are placeholders.** Every token count, cost, timing, failure
   example and trap outcome says **TBD after real run** rather than a prediction.
7. **Seven files to copy** in the stand-up section are spelled out: `.gitignore`,
   `README.md`, `FACTORY.md`, and the four `mandates/*.md` files, plus the generic `tools/`
   directory and `docs/` reference material alongside them.

## Tools and repository layout

8. **No Exposure service code was written.** `stage-1/` … `stage-4/` contain only
   `.gitkeep`. `tools/` holds generic checkers, packet helpers, an isolated-stage runner,
   and adapter-driven sparring/oracle runners that take any service URL. Runtime adapters
   are written by the band during the run and are not service code.
9. **`room.json` and `usage.json` are absent by design.** They are listed in `README.md` as
   added after the submitted run and are not created or committed here.
10. **`usage` command form corrected in `SUBMISSION_CHECKLIST.md`.** The brief's shorthand
    `python -m harness usage > usage.json` is replaced with the kickoff harness's actual
    interface: `python -m harness usage <WORKSPACE> --out <RESULT>/usage.json`, because the
    subcommand requires `--out` and prints only a summary to stderr.
11. **Exposure trap table stays in Blueprint B.** The 31 traps remain in
    `FACTORY_BLUEPRINT_B.md` as reference material; none of them were copied into
    `mandates/` or into the generic tools.
