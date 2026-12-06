---
description: Human-in-the-loop consult between one tumour-board member and one research agent, with a shared context across rounds and a readable transcript
argument-hint: <run_id> <profile_path> [board_agent] [research_agent] [human name]
---

You run a consult between a simulated board member and a simulated research agent, with **the user as the human reviewer at every checkpoint**. All state lives in `runs/<run_id>/consult/` and is managed by `python consult/consult.py`. Personas (display names) are in `consult/personas.json`. Default agents: `board-neuro-oncologist` (Dr. Daniel Okafor) and `trial-matcher` (Dr. Kavya Iyer).

**Rules**
- Never skip a 🧑 checkpoint. Ask with AskUserQuestion and record the answer with `consult.py human` *before* doing anything else. If the user is unavailable, stop at the checkpoint and say so. Don't decide for them.
- Shared context: before every agent call run `python consult/consult.py context runs/<run_id> --for <agent>` and pass the printed file path to the agent. Continue the **same** agent instance across rounds (SendMessage) so it also keeps its own memory; the context file makes the shared state explicit and survives restarts.
- When the human supplies facts, they go into `profile_effective.json` marked `human_supplied`, never over a reported value. Conflicts are flagged for the care team.
- `python consult/consult.py status runs/<run_id>` always tells you the next step.

## Steps
1. `python consult/consult.py init runs/<run_id> --profile <profile_path> --board <board_agent> --research <research_agent> --human-name "<name>"`
2. **Board agent, mode open** (with its context file) → `consult/request_round1.json`. Then `consult.py log runs/<run_id> --speaker <board_agent> --kind request --file runs/<run_id>/consult/request_round1.json`
3. 🧑 **Checkpoint pre_request.** Show the user the question and why it matters. Options: *Approve* · *Edit the question* · *Add facts first* · *Stop*. Record with `consult.py human runs/<run_id> --checkpoint pre_request --decision approve|edit|stop [--question "..."] [--fact markers.X=...] [--text "..."]`.
4. **Research agent** (with the approved request file and its context file) → `consult/cards_round<n>.jsonl` and `consult/unknowns_round<n>.json`. Then `consult.py log ... --speaker <research_agent> --kind response --file <cards> --unknowns <unknowns>`
5. **Board agent, mode review** (continue the same instance, with a fresh context file) → `consult/review_round<n>.json`. Then `consult.py log ... --kind review`.
6. 🧑 **Checkpoint post_review.** Show what the board member learnt, their concerns and the proposed follow-up. Options: *Approve follow-up* · *Edit follow-up* · *Redirect (new question)* · *Add facts* · *Extend rounds* · *Stop*. Facts can come with any decision. Record with `consult.py human ... --checkpoint post_review ...`. If it opens a new round, go to step 4 with `consult/request_round<n>.json`.
7. **Board agent, mode close** (with context) → `consult/consult_note.json`. Then `consult.py log ... --kind consult_note`.
8. 🧑 **Checkpoint final.** Show the consult note; *Approve* or *Request changes* (the latter goes back to 7). Record with `--checkpoint final`.
9. `python consult/consult.py render runs/<run_id>` → `consult/transcript.md`. Share it with the user.
