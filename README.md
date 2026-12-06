# Research agents: virtual tumour board (research and literature team)

Ten Claude Code agents that find, grade, verify and hand over evidence for one de-identified patient profile, plus a small tool layer for live biomedical databases and deterministic scoring. Built for the Sundai medical case hack.

> Research support only. The output is evidence and questions for the patient's doctors, never treatment recommendations.

## Quick start

```bash
cd research-agents
./setup.sh                                # copies claude-config/ into .claude/
export CONTACT_EMAIL=you@example.org      # polite-use header for NCBI/OpenAlex
export NCBI_API_KEY=...                   # optional, faster PubMed
export ONCOKB_TOKEN=...                   # optional, free academic token at oncokb.org
python3 tools/rt.py pubmed search --query "glioblastoma MGMT methylated nivolumab" --max 5   # smoke test
claude                                    # start Claude Code here
> /research run1 examples/patient_profile.example.json
```

Requirements: Claude Code, Python 3.9+ (standard library only), and network access to the APIs below.

## The agents

| # | Agent | Job | Main sources |
|---|---|---|---|
| 1 | `research-lead` | Plans queries from the profile, decides on extra rounds, writes the hand-off | (none; reads cards) |
| 2 | `literature-searcher` | Searches per query batch (run several in parallel); also chases citations | PubMed, Europe PMC, conference sites, OpenAlex |
| 3 | `variant-kb-agent` | Gene → drug evidence for tested and untested markers | OncoKB, CIViC |
| 4 | `trial-matcher` | Finds trials, checks each eligibility criterion against the profile | ClinicalTrials.gov v2, CTRI, EU CTIS, WHO ICTRP |
| 5 | `evidence-appraiser` | Appraises every card; searches for counter-evidence; flags contradictions | PubMed, OpenAlex, ClinicalTrials.gov |
| 6 | `citation-verifier` | Independently checks sources exist and support the claims | auto quote match + manual read |
| 7 | `guidelines-agent` | WHO CNS5 diagnosis, workup gaps, standard options, RANO 2.0 | guideline papers, NCCN/EANO/ASCO-SNO |
| 8 | `io-biomarker-scorer` | Verifies the immunotherapy rubric and scores her against it | rubric + literature |
| 9 | `feasibility-agent` | Brain penetration, availability in India, drug interactions | literature, CDSCO, manufacturer pages |
| 10 | `cohort-data-agent` | How common each alteration is; outcome context | cBioPortal / TCGA, literature |
| 11 | `synthesizer` | Merges, ranks and summarises verified cards; no external tools | cards only |
| 12 | `claim-judge` | Sees only (quote, claim) pairs; judges support | judge_input.jsonl only |
| + | `board-neuro-oncologist` | Simulated board member for `/board-consult` | consults research agents |

Agent and command definitions live in `claude-config/` (edit them there, then re-run `./setup.sh`). Claude Code subagents can't start other subagents, so the `/research` command runs in the main session and dispatches them in this order:

```
plan (lead) → gather in parallel (guidelines, variant-kb, trials, cohort, literature×N)
→ specialise in parallel (io-scorer, appraiser, feasibility) → score.py all
→ verifier → review (lead; optional round 2) → synthesize (lead)
```

## Interface with the treatment-board team

- **Input:** a patient profile matching `schemas/patient_profile.schema.json` (see `examples/patient_profile.example.json`) and optionally a question list (`schemas/research_request.schema.json`). The profile records what each report says, with file and date, and keeps inferences in `derived_flags`.
- **Output** in `runs/<run_id>/`:
  - `handoff.json`: per question, a headline, supporting and opposing card ids, open questions for doctors, and merged unknowns
  - `cards_verified.jsonl`: evidence cards (`schemas/evidence_card.schema.json`) with evidence level, patient match, feasibility and verification status
  - `io_scorecard.json`: immunotherapy biomarker tally
  - `report.md`: human-readable summary

`patient_match` on an evidence card means *how closely the studied population resembles her*, not trial eligibility. Trial eligibility is in the `eligibility` block on trial cards.

## Guardrails (enforced in code)

`guardrails/check.py` runs after each stage. It applies each rule's remedy and logs every violation to `runs/<id>/guardrail_log.jsonl`. Thresholds are in `guardrails/config.json`.

| Stage | Command | Rules |
|---|---|---|
| Query planner | `check.py plan` | traces to a profile field (else dropped); ≤ 25 keyword queries, no identifiers (else truncated or dropped); covers every marker, the setting and each treatment class (else an unknowns entry) |
| Searcher / KB / trials / appraiser | `check.py cards` | PMID must appear in saved search results (else dropped); verbatim quote (else `quote_missing`); conference abstracts and preprints graded D; filters echoed in search_meta; KB level copied exactly (else null); off-tumour-type evidence tagged and matched low; only profile genes, plus explicit "no KB evidence" cards; closed trials become trial_evidence; "met" needs a profile field; never "eligible"; PICO needs supporting quotes (else grade capped at C); applicability checks default to "unknown" |
| Verifier | `rt.py verify` → `check.py judge-input` → `claim-judge` → `check.py verify-post` | independent re-fetch; quote ≥ 0.9 **and** an independent judge who sees only quote + claim; retracted, withdrawn and title/year-mismatched sources removed; source down → `verified: null` |
| Synthesizer | `check.py handoff` | agent has no external tools; cites only ids in the output; unverified or low-match cards in a separate section; disclaimer, failed sources and recall added |

The **synthesizer** and **claim-judge** agents have only Read/Write tools, so "no external calls" is enforced by permissions. CTRI pages are fetched one at a time with 3–5 s spacing (`rt.py ctri`), and CAPTCHA pages return `source_error: manual_step`.

## Human-in-the-loop consults (`/board-consult`)

One board member and one research agent work over several rounds, and **a person decides at every checkpoint**: before a question is sent, after each review, and on the final note. State lives in `runs/<id>/consult/` and is managed by `consult/consult.py`:

- `context.json`: shared state both agents read every round (prior rounds, human decisions, human-supplied facts)
- `profile_effective.json`: the profile plus facts the human supplied, marked `human_supplied` and never overwriting a reported value; conflicts are flagged
- `transcript.jsonl` → `transcript.md`: who said what, when, including every human decision
- `consult_room.html` (`consult.py ui <run>`): a readable consult room with the thread, trial cards and a checkpoint form. Published as a claude.ai artifact, the form saves decisions to the page's database for Claude to apply; opened locally, it shows the exact `consult.py human ...` command

Personas (fictional names, all simulated) are in `consult/personas.json`: 8 board members and 8 research agents. Each board member lists the researchers it may consult and picks one per round; the human can override.

| Board member | Role | Usually asks |
|---|---|---|
| Dr. Daniel Okafor | Neuro-oncologist | trial-matcher, io-biomarker-scorer, variant-kb-agent |
| Dr. Hana Sato | Neurosurgeon | literature-searcher, guidelines-agent, cohort-data-agent |
| Dr. Marcus Bell | Radiation oncologist | literature-searcher, guidelines-agent, trial-matcher |
| Dr. Inês Duarte | Neuropathologist | guidelines-agent, variant-kb-agent, cohort-data-agent |
| Dr. Yusuf Karim | Neuroradiologist | guidelines-agent, literature-searcher |
| Dr. Elena Marsh | Molecular tumour board lead | variant-kb-agent, io-biomarker-scorer, cohort-data-agent |
| Dr. Priya Nair | Clinical pharmacist | feasibility-agent, literature-searcher |
| Dr. Grace Mwangi | Supportive and palliative care | literature-searcher, guidelines-agent, feasibility-agent |

**In-page consults (no chat round-trips):** `python consult/consult.py app --profile <profile> --out consult_room_app.html` builds an interactive page. Published as a claude.ai artifact (capabilities `sample`, `db`, `mcp` with the Parallel Search connector, `downloads`), the page itself runs every board and research step with Claude, does live searches through the viewer's search connector, checks each card's quote against what the tools returned, stores consults in its database, and stops at every checkpoint for the human. Transcripts download as Markdown.

## Scoring (deterministic)

- `python3 scoring/score.py all runs/<id>`: merges cards (the appraised copy wins), sets the evidence level (A phase 3 RCT / meta-analysis, B randomized phase 2, C single-arm or retrospective, D case or preclinical, G guideline, K knowledge base, R registry record; post-hoc and subgroup findings drop one level), computes patient match, and attaches feasibility.
- `python3 scoring/score.py io runs/<id>`: immunotherapy scorecard from `scoring/io_rubric.json`. The starter rubric's citations are **unverified text**; the io-biomarker-scorer agent verifies them into `runs/<id>/io_rubric.verified.json`.

## Evaluation (the demo)

`python3 eval/evaluate.py runs/<id> --all-cards` reports:
- **recall** against `eval/answer_key.json`: 17 findings a good search should surface for this profile (CheckMate 143/498/548, EF-14, TRIDENT, CeTeG, the open lomustine trial, the WHO 2021 TERT rule, and others)
- **invalid-citation rate** (unsupported + source not found)
- recall before vs after verification

To show the value of the pipeline, compare it with a single naive prompt such as "find treatments for this patient".

## Tools: `tools/rt.py`

```
pubmed search|fetch    epmc search|fulltext    ctgov search|get    civic search
oncokb mutation|cna|fusion    openalex cited-by|refs    cbio studies|freq    verify
```

All commands print JSON. `verify` fetches each card's source (PMID, NCT or DOI) and checks the quote with normalised n-gram matching. Web pages, guidelines and knowledge-base cards are marked `not_auto_checkable` for the verifier agent to read manually.

## Status and caveats

- The agents, schemas, scoring and evaluation were tested offline with mock cards. **The live API wrappers haven't been run yet** (no network in the build environment). Run the smoke test first and expect small fixes, especially for cBioPortal profile ids and CIViC column names.
- OncoKB needs a token. NCCN needs a free login, so the guidelines agent falls back to public summaries.
- India's CTRI has no API; the trial matcher uses web search for it.
- Only de-identified data goes in queries. Keep the real reports out of this folder.

## Suggested split for the sub-team

1. Tool layer and smoke tests (`rt.py`), plus the cBioPortal and CIViC fixes
2. Literature-searcher, research-lead and citation-verifier (the core loop)
3. Variant-kb, trial-matcher and feasibility
4. Guidelines, io-scorer and cohort, plus extending the answer key
