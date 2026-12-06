---
description: Simulate one tumour-board member consulting one research agent, with up to 2 rounds of follow-up
argument-hint: <run_id> <profile_path> [board_agent] [research_agent]
---

Defaults: board agent `board-neuro-oncologist`, research agent chosen by the board member (e.g. `trial-matcher`).

1. Create `runs/<run_id>/consult/` and copy the profile to `runs/<run_id>/profile.json`.
2. Start the **board agent** (Task tool) in mode `open` with the profile. Save its JSON to `consult/01-request.json`.
3. Start the **research agent** named in `to_agent` with: the request, the profile path, and the instruction to write cards to `consult/02-cards-round1.jsonl` and unknowns to `consult/02-unknowns-round1.json`, following `CLAUDE.md`.
4. Send the cards and unknowns back to the **same board agent** (continue it, don't start a new one) in mode `review`. Save to `consult/03-review-round1.json`.
5. If `decision` is `follow_up`, send `follow_up_request` to the **same research agent** (continue it, so it keeps its round-1 context). Save to `consult/04-cards-round2.jsonl`, then repeat the review (`consult/05-review-round2.json`). Maximum 2 rounds.
6. Ask the board agent for mode `close`. Save to `consult/06-consult-note.json`.
7. Write `consult/transcript.md`: who asked what, what came back (card claims with ids and sources), what the board member learnt, and how round 2 changed the picture.
