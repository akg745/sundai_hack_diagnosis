---
description: Run the research pipeline for one patient profile and produce a hand-off for the treatment board
argument-hint: <run_id> <profile_path> [question file]
---

You are orchestrating the research pipeline. Claude Code subagents cannot start other subagents, so **you** (the main session) dispatch every agent below with the Task tool and pass each one the run folder path. Read `CLAUDE.md` first. After every guardrail check, read the new lines in `runs/<run_id>/guardrail_log.jsonl` and mention notable ones to the user at the end.

Arguments: `$ARGUMENTS` → run_id, profile_path, and optionally a JSON file of questions.

## Step 0: set up the run
1. Create `runs/<run_id>/` with subfolders `raw/`, `cards/`, `unknowns/`.
2. Copy the profile to `runs/<run_id>/profile.json`.
3. Write `runs/<run_id>/request.json`. Default questions: `Q1-targetable`, `Q2-immunotherapy`, `Q3-other`, `Q4-trials` (see README).

## Step 1: plan
- **research-lead** (mode=plan) → `plan.json`
- 🛡 `python guardrails/check.py plan runs/<run_id>`: drops untraceable or identifying queries, truncates to 25, logs coverage gaps as unknowns

## Step 2: gather (parallel, one message)
- **guidelines-agent**, **variant-kb-agent**, **trial-matcher**, **cohort-data-agent**, and **literature-searcher** × one per batch
- 🛡 `python guardrails/check.py cards runs/<run_id>`: PMID provenance, quote_missing, KB level tracing, off_tumour_type, no-KB-evidence cards, closed trials → trial_evidence, "met" needs a profile field, no "eligible" wording, search_meta filters

## Step 3: specialise (parallel)
- **io-biomarker-scorer**, **evidence-appraiser**, **feasibility-agent**
- 🛡 `python guardrails/check.py cards runs/<run_id>` again: PICO support and applicability checks on appraised cards

## Step 4: score (code only)
`python scoring/score.py all runs/<run_id>` → `cards_scored.jsonl` (grade incl. conference/preprint floor and PICO cap; patient match incl. off_tumour_type)

## Step 5: verify
1. **citation-verifier** (auto pass with `rt.py verify`, then manual reads)
2. `python guardrails/check.py judge-input runs/<run_id>` → `judge_input.jsonl` (quote + claim only)
3. **claim-judge** → `judge_output.jsonl`
4. 🛡 `python guardrails/check.py verify-post runs/<run_id>` → final `cards_verified.jsonl` and `verification_summary.json` (verified true only with quote ≥ 0.9 AND judge "supports"; removes retracted, withdrawn and mismatched sources; source down → null)

## Step 6: review and decide on another round
**research-lead** (mode=review). If it opens round n+1 and n < `max_rounds` (default 2), repeat Steps 2–5 for the named agents only.

## Step 7: hand off
1. **synthesizer** (no external tools) → `handoff.json`, `report.md`
2. 🛡 `python guardrails/check.py handoff runs/<run_id>`: removes ids not in the output, moves unverified or low-match cards to the separate section, adds the disclaimer, failed sources and recall

Finish by telling the user: card counts by question and evidence level, verified true/false/null counts, cards removed and why, guardrail violations by rule, the top unknowns, recall, and the path to `report.md`.
