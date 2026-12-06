# Research agents: shared rules

This project is the research and literature half of a virtual tumour board for one de-identified patient. It finds, grades, verifies and hands over evidence. It does not make treatment recommendations: that is the board team's job, and ultimately the patient's doctors'.

## Rules every agent follows

1. **Evidence comes from tools, not memory.** Every claim needs a source you fetched in this run: `python tools/rt.py ...`, WebSearch or WebFetch. You may use background knowledge to decide *what to search for*, never as the source of a card.
2. **Quote or it didn't happen.** Every card carries a verbatim `quote` from the fetched source. If you can't find a supporting sentence, don't write the card.
3. **Never invent identifiers.** PMIDs, DOIs, NCT numbers and URLs must be copied from tool output. If you're unsure of an ID, search for it.
4. **Claims are no stronger than the source.** Phase 1, post-hoc, subgroup, conference-only, preprint and historical-control results are labelled with the matching `evidence.flags`.
5. **Look for evidence against, too.** For every option, search for failed trials, negative results and later updates.
6. **Write only to your own files** under `runs/<run_id>/` (paths are in your agent file). Cards go in JSON Lines files that match `schemas/evidence_card.schema.json`.
7. **Unknowns are output, not failure.** When something can't be assessed because a fact is missing (TMB untested, steroid dose not extracted), append it to `runs/<run_id>/unknowns/<agent>.json` as `{"item": ..., "why_it_matters": ..., "how_to_resolve": ...}`.
8. **Privacy.** Only the de-identified profile leaves this machine. Never put names, record numbers or report images into a search query.
9. **Scoring is code.** Don't fill `evidence.level` or `patient_match` by hand; `python scoring/score.py` sets them.

## Run folder layout

```
runs/<run_id>/
  request.json          # questions + constraints (schemas/research_request.schema.json)
  profile.json          # copy of the patient profile
  plan.json             # written by research-lead (round 1, 2, ...)
  raw/<agent>/          # raw tool output, for audit
  cards/<agent>.jsonl   # cards from each agent
  unknowns/<agent>.json
  cards_scored.jsonl    # after scoring/score.py
  cards_verified.jsonl  # after citation-verifier
  handoff.json          # final output for the board team
  report.md             # human-readable summary
```

## Tools

`python tools/rt.py --help` lists the commands. They need network access and Python 3.9+ (standard library only). Optional environment variables:
- `NCBI_API_KEY`: faster PubMed limits
- `ONCOKB_TOKEN`: required for OncoKB (free academic registration)
- `CONTACT_EMAIL`: sent politely to NCBI, OpenAlex and Europe PMC

Start a run with `/research <run_id> <profile_path>`.
