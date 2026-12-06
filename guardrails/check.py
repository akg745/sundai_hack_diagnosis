#!/usr/bin/env python3
"""check.py - enforce the per-agent guardrails in code.

Each command reads the run folder, applies the rule's stated remedy (drop,
truncate, mark, cap, move), rewrites the affected file in place, and appends
one line per violation to runs/<id>/guardrail_log.jsonl.

  python guardrails/check.py plan        runs/<id>   # query planner rules
  python guardrails/check.py cards       runs/<id>   # searcher, KB, trials, appraiser rules
  python guardrails/check.py judge-input runs/<id>   # quote+claim only file for claim-judge
  python guardrails/check.py verify-post runs/<id>   # citation verifier rules
  python guardrails/check.py handoff     runs/<id>   # synthesizer rules
"""
import datetime as dt
import json
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
CFG = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
sys.path.insert(0, str(ROOT / "tools"))
from rt import quote_match  # noqa: E402

TODAY = dt.date.today().isoformat()


# ------------------------------------------------------------------ helpers
def read_json(p, default=None):
    p = Path(p)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default


def write_json(p, obj):
    Path(p).write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def read_jsonl(p):
    p = Path(p)
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()] if p.exists() else []


def write_jsonl(p, rows):
    Path(p).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


class Log:
    def __init__(self, run, stage):
        self.path, self.stage, self.n = Path(run) / "guardrail_log.jsonl", stage, 0

    def __call__(self, agent, rule, action, target=None, detail=None):
        self.n += 1
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": dt.datetime.now().isoformat(timespec="seconds"), "stage": self.stage,
                                "agent": agent, "rule": rule, "action": action, "target": target,
                                "detail": detail}, ensure_ascii=False) + "\n")


def add_unknown(run, agent, item, why, how):
    p = Path(run) / "unknowns" / ("%s.json" % agent)
    p.parent.mkdir(parents=True, exist_ok=True)
    rows = read_json(p, [])
    if not any(r.get("item") == item for r in rows):
        rows.append({"item": item, "why_it_matters": why, "how_to_resolve": how, "added_by": "guardrails"})
        write_json(p, rows)


def path_exists(obj, path):
    cur = obj
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return False
        cur = cur[part]
    return True


def get_path(obj, path):
    cur = obj
    for part in path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


ID_PATTERNS = [re.compile(p, re.I) for p in CFG["identifier_patterns"]]


# ------------------------------------------------------------------ 1. planner
def check_plan(run):
    run, log = Path(run), Log(run, "plan")
    plan, profile = read_json(run / "plan.json"), read_json(run / "profile.json")
    pc = CFG["planner"]
    lit = plan.get("agents", {}).get("literature-searcher", {})
    kept_total, covers = 0, set()
    for b in lit.get("batches", []):
        kept = []
        for q in b.get("queries", []):
            if isinstance(q, str):  # legacy string query: no trace
                log("research-lead", "query_traces_to_profile", "dropped", q, "query has no traces_to")
                continue
            text, traces = q.get("text", ""), q.get("traces_to") or []
            bad = [t for t in traces if not path_exists(profile, t)]
            if not traces or bad:
                log("research-lead", "query_traces_to_profile", "dropped", text, "missing or invalid traces_to: %s" % (bad or "none"))
                continue
            hit = next((p.pattern for p in ID_PATTERNS if p.search(text)), None)
            if hit:
                log("research-lead", "no_identifiers", "dropped", text, "matched identifier pattern %s" % hit)
                continue
            if len(text.split()) > pc["max_words_per_query"] or re.search(r"[?!;]|\.\s|\.$", text):
                log("research-lead", "no_free_text", "dropped", text, "looks like free text (>%d words or sentence punctuation)" % pc["max_words_per_query"])
                continue
            if kept_total >= pc["max_queries"]:
                log("research-lead", "max_queries", "truncated", text, "over %d queries" % pc["max_queries"])
                continue
            kept.append(q)
            kept_total += 1
            covers.update(q.get("covers") or [])
        b["queries"] = kept
    if kept_total >= pc["max_queries"]:
        plan.setdefault("warnings", []).append("Query list truncated at %d." % pc["max_queries"])

    # coverage: every marker, the setting, each treatment class
    missing = ["marker:%s" % m for m in profile.get("markers", {}) if "marker:%s" % m not in covers]
    if pc["require_setting_coverage"] and "setting" not in covers:
        missing.append("setting")
    missing += ["class:%s" % c for c in pc["treatment_classes"] if "class:%s" % c not in covers]
    for m in missing:
        add_unknown(run, "research-lead", "planner coverage gap: %s" % m,
                    "No query covers this; findings for it may be missing.", "add a query that traces to it, or accept the gap")
        log("research-lead", "coverage", "unknowns_entry", m)
    plan["guardrails"] = {"checked_at": TODAY, "queries_kept": kept_total, "coverage_missing": missing}
    write_json(run / "plan.json", plan)
    return {"queries_kept": kept_total, "coverage_missing": len(missing), "violations": log.n}


# ------------------------------------------------------------------ 2-5. cards
def _walk_values(obj, key):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == key and v:
                yield str(v)
            yield from _walk_values(v, key)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk_values(v, key)


def raw_index(run):
    """PMIDs seen in any saved search/fetch output, and abstract text per PMID."""
    pmids, abstracts, blobs = set(), {}, []
    for f in (Path(run) / "raw").rglob("*.json"):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (ValueError, UnicodeDecodeError):
            continue
        blobs.append(f.read_text(encoding="utf-8"))
        for v in _walk_values(data, "pmid"):
            pmids.add(re.sub(r"\D", "", v.rsplit("/", 1)[-1]))
        items = data if isinstance(data, list) else [data]
        for it in items:
            if isinstance(it, dict) and it.get("pmid") and it.get("abstract"):
                abstracts[str(it["pmid"])] = (it.get("title") or "") + "\n" + it["abstract"]
    return pmids, abstracts, "\n".join(blobs)


def card_pmid(c):
    m = re.match(r"(?i)pmid:\s*(\d+)", str((c.get("source") or {}).get("id", "")))
    return m.group(1) if m else None


def profile_genes(profile):
    mg = CFG["variant_kb"]["marker_genes"]
    return sorted({g for k in profile.get("markers", {}) for g in mg.get(k, [])})


def check_cards(run):
    run, log = Path(run), Log(run, "cards")
    profile = read_json(run / "profile.json")
    pmids, abstracts, rawblob = raw_index(run)
    lc, tc, ac = CFG["literature"], CFG["trials"], CFG["appraiser"]
    stats = {}
    for f in sorted((run / "cards").glob("*.jsonl")):
        out = []
        for c in read_jsonl(f):
            agent = c.get("produced_by", f.stem)
            tags = set(c.get("tags") or [])
            ev = c.setdefault("evidence", {})
            flags = set(ev.get("flags") or [])
            stype = (c.get("source") or {}).get("type")

            # --- searcher (applies to any PMID card): provenance + verbatim quote
            pm = card_pmid(c)
            if pm and pm not in pmids:
                log(agent, "pmid_from_search_results", "card_dropped", c.get("id"), "PMID %s not found in any raw search output" % pm)
                continue
            if pm and c.get("quote"):
                src = abstracts.get(pm)
                if not src or quote_match(c["quote"], src) < CFG["verifier"]["quote_fuzzy_min"]:
                    tags.add("quote_missing")
                    log(agent, "quote_verbatim", "marked_quote_missing", c.get("id"), "no saved abstract" if not src else "quote not in saved abstract")
            elif pm and not c.get("quote"):
                tags.add("quote_missing")
                log(agent, "quote_verbatim", "marked_quote_missing", c.get("id"), "empty quote")
            if stype == "conference_abstract":
                flags.add("conference_only")
            if stype == "preprint":
                flags.add("preprint")

            # --- variant KB
            if agent == "variant-kb-agent":
                lvl = c.get("kb_level")
                if lvl and str(lvl) not in rawblob:
                    log(agent, "kb_level_copied_exactly", "level_set_null", c.get("id"), "kb_level %r not found in raw KB output" % lvl)
                    c["kb_level"] = None
                    add_unknown(run, agent, "KB level for %s" % c.get("id"), "Level could not be traced to KB output.", "re-run the KB query and copy the level")
                ctype = " ".join(str(x or "") for x in ((c.get("population") or {}).get("diagnosis"), c.get("kb_cancer_type"))).lower()
                if ctype.strip() and not any(t in ctype for t in CFG["variant_kb"]["tumour_type_terms"]):
                    tags.add("off_tumour_type")
                    log(agent, "tumour_type_fixed", "tagged_off_tumour_type", c.get("id"), ctype[:80])
                gene = (c.get("gene") or "").upper()
                if gene and gene not in profile_genes(profile):
                    log(agent, "only_profile_genes", "card_dropped", c.get("id"), "gene %s not in profile" % gene)
                    continue

            # --- trial matcher
            if agent == "trial-matcher" or stype == "trial_registry":
                status = (c.get("trial_status") or "").upper()
                el = c.get("eligibility") or {}
                if status and status not in tc["open_statuses"]:
                    if "trial_evidence" not in tags:
                        log(agent, "only_open_trials_as_options", "moved_to_trial_evidence", c.get("id"), status)
                    tags.add("trial_evidence")
                    c["direction"] = "context"
                    el["verdict"] = "not_open"
                v = el.get("verdict")
                if v in tc["verdict_map"]:
                    el["verdict"] = tc["verdict_map"][v]
                    log(agent, "never_say_eligible", "verdict_renamed", c.get("id"), "%s -> %s" % (v, el["verdict"]))
                elif v and v not in tc["verdicts"]:
                    log(agent, "never_say_eligible", "verdict_set_unknown", c.get("id"), v)
                    el["verdict"] = "unknown"
                for crit in el.get("decisive", []) or []:
                    if crit.get("status") == "met":
                        fld = crit.get("profile_field")
                        if not fld or get_path(profile, fld) in (None, "", []):
                            crit["status"] = "unknown"
                            log(agent, "met_needs_profile_field", "set_unknown", c.get("id"), crit.get("criterion"))
                if re.search(r"\b(is|are|would be|she is) eligible\b|\bqualifies\b", c.get("claim", ""), re.I):
                    c["claim"] = re.sub(r"\b(is|are|would be|she is) eligible\b", "may be a potential match", c["claim"], flags=re.I)
                    log(agent, "never_say_eligible", "claim_rewritten", c.get("id"))
                if el:
                    el["disclaimer"] = tc["eligibility_disclaimer"]
                    c["eligibility"] = el

            # --- appraiser: PICO and applicability checklist
            if "pico" in c or agent == "evidence-appraiser" or "appraised" in f.stem:
                pico = c.get("pico") or {}
                capped = False
                for k in ("population", "intervention", "comparison", "outcome"):
                    fld = pico.get(k)
                    if not isinstance(fld, dict) or not fld.get("support_quote"):
                        if fld is not None:
                            log(c.get("produced_by", agent), "pico_needs_support", "field_nulled", c.get("id"), k)
                        pico[k] = None
                        capped = True
                c["pico"] = pico
                if capped:
                    tags.add("pico_incomplete")
                chk = c.get("applicability_checks") or {}
                for k in ac["applicability_checks"]:
                    if chk.get(k) not in (True, False):
                        chk[k] = "unknown"
                c["applicability_checks"] = chk

            ev["flags"] = sorted(flags)
            c["tags"] = sorted(tags)
            out.append(c)
        stats[f.name] = len(out)
        write_jsonl(f, out)

    # KB: explicit "no KB evidence" card for every profile gene without a card
    kb_file = run / "cards" / "variant-kb-agent.jsonl"
    if kb_file.exists() or (run / "raw" / "variant-kb-agent").exists():
        kb = read_jsonl(kb_file)
        covered = {(c.get("gene") or "").upper() for c in kb}
        for g in profile_genes(profile):
            if g not in covered:
                kb.append({"id": "kb-%s-none" % g, "question_id": "Q1-targetable", "gene": g,
                           "claim": "No curated knowledge-base evidence for %s in glioblastoma was returned in this run." % g,
                           "direction": "context", "source": {"type": "knowledge_base", "id": "none"},
                           "evidence": {"design": "knowledge_base"}, "tags": ["no_kb_evidence"],
                           "verification": {"status": "not_applicable", "verified": None},
                           "produced_by": "guardrails"})
                log("variant-kb-agent", "no_kb_evidence_card", "card_added", g)
        write_jsonl(kb_file, kb)

    # literature: search_meta must echo filters
    lit = (read_json(run / "plan.json", {}) or {}).get("agents", {}).get("literature-searcher", {})
    for b in lit.get("batches", []):
        p = run / "raw" / "literature-searcher" / ("%s-search_meta.json" % b.get("batch_id"))
        if not p.exists():
            p.parent.mkdir(parents=True, exist_ok=True)
            write_json(p, {"batch_id": b.get("batch_id"), "since_year": dt.date.today().year - lc["default_since_years"],
                           "languages": lc["default_languages"], "echoed_by": "guardrails (agent did not record filters)"})
            log("literature-searcher", "filters_stated", "filters_echoed", b.get("batch_id"))
    return {"cards_per_file": stats, "violations": log.n}


# ------------------------------------------------------------------ 6. verifier
def judge_input(run):
    """Strip everything but id, quote and claim so the judge sees nothing else."""
    run = Path(run)
    rows = [{"id": c["id"], "quote": c.get("quote", ""), "claim": c.get("claim", "")}
            for c in read_jsonl(run / "verify_auto.jsonl") or read_jsonl(run / "cards_scored.jsonl")
            if "no_kb_evidence" not in (c.get("tags") or [])]
    write_jsonl(run / "judge_input.jsonl", rows)
    return {"pairs": len(rows), "out": str(run / "judge_input.jsonl")}


def verify_post(run):
    run, log = Path(run), Log(run, "verify")
    auto = {c["id"]: c for c in read_jsonl(run / "verify_auto.jsonl")}
    judge = {j["id"]: j for j in read_jsonl(run / "judge_output.jsonl")}
    manual = {c["id"]: c for c in read_jsonl(run / "cards_verified.jsonl")}  # verifier agent's manual reads
    base = read_jsonl(run / "cards_scored.jsonl")
    kept, removed, failed_sources = [], [], []
    for c in base:
        cid = c["id"]
        a = (auto.get(cid) or {}).get("auto_verify", {})
        m = (manual.get(cid) or {}).get("verification", {})
        j = judge.get(cid, {})
        if "no_kb_evidence" in (c.get("tags") or []):
            kept.append(c)
            continue
        st = a.get("status")
        if st in ("retracted", "withdrawn", "title_mismatch", "year_mismatch"):
            removed.append({"id": cid, "reason": st})
            log(c.get("produced_by"), "remove_retracted_withdrawn_mismatch", "card_removed", cid, st)
            continue
        if st == "source_not_found" and m.get("status") != "verified":
            removed.append({"id": cid, "reason": "id_not_found"})
            log(c.get("produced_by"), "refetch_id", "card_dropped", cid)
            continue
        quote_ok = (a.get("match_fraction") or 0) >= CFG["verifier"]["quote_fuzzy_min"] or m.get("method") == "manual_read" and m.get("quote_found") is True
        judge_ok = j.get("verdict") == "supports"
        if st == "source_error":
            verified = None
            failed_sources.append({"id": cid, "source": (c.get("source") or {}).get("id"), "error": a.get("error")})
            log(c.get("produced_by"), "source_down_stays_null", "verified_null", cid, a.get("error"))
        elif not j:
            verified = None
            log(c.get("produced_by"), "claim_judge_required", "verified_null", cid, "no judge verdict")
        else:
            verified = bool(quote_ok and judge_ok)
            if not verified:
                log(c.get("produced_by"), "quote_0.9_and_judge", "verified_false", cid,
                    "quote_match=%s judge=%s" % (a.get("match_fraction"), j.get("verdict")))
        v = c.setdefault("verification", {})
        v.update({"verified": verified, "quote_match": a.get("match_fraction"), "judge": j.get("verdict"),
                  "judge_reason": j.get("reason"), "checked_at": TODAY})
        v["status"] = {True: "verified", False: "unsupported", None: "unchecked"}[verified]
        if verified and j.get("verdict") == "supports" and m.get("status") == "partially_supported":
            v["status"] = "partially_supported"
        kept.append(c)
    write_jsonl(run / "cards_verified.jsonl", kept)
    write_json(run / "verification_summary.json", {
        "checked_at": TODAY, "kept": len(kept), "removed": removed, "failed_sources": failed_sources,
        "verified_true": sum(1 for c in kept if (c.get("verification") or {}).get("verified") is True),
        "verified_false": sum(1 for c in kept if (c.get("verification") or {}).get("verified") is False),
        "verified_null": sum(1 for c in kept if (c.get("verification") or {}).get("verified") is None)})
    return {"kept": len(kept), "removed": len(removed), "failed_sources": len(failed_sources), "violations": log.n}


# ------------------------------------------------------------------ 7. synthesizer
def check_handoff(run):
    run, log = Path(run), Log(run, "handoff")
    h = read_json(run / "handoff.json")
    cards = {c["id"]: c for c in read_jsonl(run / "cards_verified.jsonl")}
    ok = lambda c: (c.get("verification") or {}).get("verified") is True and (c.get("patient_match") or {}).get("score") not in ("low",)
    separate = set()
    for q in h.get("questions", []):
        for key in ("card_ids", "for", "against"):
            ids = q.get(key, [])
            keep = []
            for i in ids:
                if i not in cards:
                    log("synthesizer", "cite_only_output_cards", "id_removed", i, "question %s/%s" % (q.get("id"), key))
                    continue
                if not ok(cards[i]):
                    separate.add(i)
                    log("synthesizer", "unverified_low_match_separate", "moved", i)
                    continue
                keep.append(i)
            q[key] = keep
    h["unverified_or_low_match"] = sorted(separate | {i for i, c in cards.items() if not ok(c) and "no_kb_evidence" not in (c.get("tags") or [])})
    # report.md must cite only known ids
    rp = run / "report.md"
    if rp.exists():
        text = rp.read_text(encoding="utf-8")
        for i in sorted(set(re.findall(r"\b(?:lit|kb|trial|gl|io|ce|feas|cohort)-[A-Za-z0-9_/.\-]+", text))):
            i = i.rstrip(".,;)")
            if i not in cards:
                text = text.replace(i, "[removed: not in output]")
                log("synthesizer", "cite_only_output_cards", "report_id_removed", i)
        if CFG["synthesizer"]["disclaimer"] not in text:
            text = "> " + CFG["synthesizer"]["disclaimer"] + "\n\n" + text
            log("synthesizer", "disclaimer", "added")
        rp.write_text(text, encoding="utf-8")
    h["disclaimer"] = CFG["synthesizer"]["disclaimer"]
    vs = read_json(run / "verification_summary.json", {})
    h["failed_sources"] = vs.get("failed_sources", [])
    ev = ROOT / "eval" / "evaluate.py"
    try:
        res = subprocess.run([sys.executable, str(ev), str(run)], capture_output=True, text=True, timeout=60)
        h["recall_vs_answer_key"] = json.loads(res.stdout)["after_verification"]["recall"] if res.returncode == 0 else None
    except (ValueError, KeyError, subprocess.SubprocessError):
        h["recall_vs_answer_key"] = None
    write_json(run / "handoff.json", h)
    return {"separate_section": len(h["unverified_or_low_match"]), "recall": h["recall_vs_answer_key"], "violations": log.n}


def main(argv):
    cmds = {"plan": check_plan, "cards": check_cards, "judge-input": judge_input,
            "verify-post": verify_post, "handoff": check_handoff}
    if len(argv) < 3 or argv[1] not in cmds:
        print(__doc__)
        return 2
    print(json.dumps(cmds[argv[1]](argv[2]), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
