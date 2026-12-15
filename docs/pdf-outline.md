# Presentation PDF outline

From Blueprint B §9. The presentation does not replace `FACTORY.md`; it explains the
factory design, what it cost, a bad result it caught, and the stage reached. Fill every
figure from the submitted run. Where a figure does not exist yet, write **TBD after real
run**; never estimate.

1. **One-page architecture of the band.** Four seats (`lead`, `builder`, `verifier`,
   `scout`), one shared room, one result repository, one requirement ledger, one release
   gate; all hosted APIs, no local model.
2. **The ledger and receipt schema.** Ledger columns (`id`, `stage`, `requirement`,
   `spec_ref`); work-order and receipt JSON fields; the rules (`receipt.rev` must equal the
   candidate revision, reject names the failing row and exit code, work order without
   `requirement_ids` is returned unbuilt).
3. **Gates and what each caught.** The seven release gates G1–G7; for each, what it is and
   what it caught in this run (evidence TBD after real run).
4. **Trap table with the one example per stage.** One specification trap per stage that the
   scout's brief and a verifier probe caught; actual trap and probe outcome TBD after real
   run.
5. **Costs and time.** Measured tokens, spend and wall-clock per seat and per stage, from
   the real run (TBD after real run). Explicitly cover the DeepSeek and Groq seats that do
   not appear in `usage.json`.
6. **The failure that mattered.** One real rejection from the room, the evidence that
   caught it, and the change it caused (TBD after real run).
7. **What we would change with another week.** Concrete improvements grounded in what the
   run actually showed (TBD after real run).
8. **Honest score estimate and where it comes from.** What shipped, which stage was
   reached, which gates passed, and what remains unverified (TBD after real run).

Before upload:

- [ ] Every number matches `FACTORY.md` and the submitted run.
- [ ] No unlabelled placeholders and no invented results.
- [ ] Exported as a PDF and submitted with the repository URL and video through the
      announced channel.
