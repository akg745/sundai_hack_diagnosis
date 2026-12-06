#!/usr/bin/env python3
"""score.py - deterministic scoring, so results are repeatable.

  python scoring/score.py grade <cards.jsonl>   -> prints cards with evidence.level set
  python scoring/score.py match <run_dir>       -> patient_match on all cards (stdout)
  python scoring/score.py all   <run_dir>       -> merge + grade + match + feasibility -> cards_scored.jsonl
  python scoring/score.py io    <run_dir>       -> io_scorecard.json from profile + rubric
"""
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
_GCFG = HERE.parent / "guardrails" / "config.json"
GCFG = json.loads(_GCFG.read_text(encoding="utf-8")) if _GCFG.exists() else {}
CONF_LEVEL = GCFG.get("literature", {}).get("conference_preprint_level", "D")
PICO_CAP = GCFG.get("appraiser", {}).get("pico_missing_level_cap", "C")
ORDER = ["A", "B", "C", "D"]

# ------------------------------------------------------------------ io helpers
def read_jsonl(p):
    p = Path(p)
    if not p.exists():
        return []
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def write_jsonl(p, rows):
    Path(p).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def get_path(obj, path):
    cur = obj
    for part in path.split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        else:
            return None
    return cur


# ------------------------------------------------------------------ grade
DOWNGRADE = {"A": "B", "B": "C", "C": "C", "D": "D"}


def grade(card):
    ev = card.setdefault("evidence", {})
    design = ev.get("design")
    phase = str(ev.get("phase") or "")
    flags = set(ev.get("flags") or [])
    if design == "meta_analysis":
        level = "A"
    elif design == "rct":
        level = "A" if phase in ("3", "2/3", "III") else "B"
    elif design in ("nonrandomized_trial", "single_arm_trial", "retrospective"):
        level = "C"
    elif design in ("case_report", "preclinical"):
        level = "D"
    elif design == "guideline":
        level = "G"
    elif design == "knowledge_base":
        level = "K"
    elif design == "registry_record":
        level = "R"
    else:
        level = "C" if design else None
    if level in DOWNGRADE and flags & {"post_hoc", "subgroup"}:
        level = DOWNGRADE[level]
    if "preclinical" in flags:
        level = "D"
    # guardrail: conference abstracts and preprints are graded at the lowest tier
    stype = (card.get("source") or {}).get("type")
    if stype in ("conference_abstract", "preprint") or flags & {"conference_only", "preprint"}:
        if level in ORDER or level is None:
            level = CONF_LEVEL
        ev["level_forced"] = "conference_or_preprint"
    # guardrail: PICO field without a supporting sentence caps the grade
    pico = card.get("pico")
    if isinstance(pico, dict) and pico and any(pico.get(k) is None for k in ("population", "intervention", "comparison", "outcome")):
        if level in ORDER and ORDER.index(level) < ORDER.index(PICO_CAP):
            level = PICO_CAP
            ev["level_capped"] = "pico_incomplete"
    ev["level"] = level
    return card


# ------------------------------------------------------------------ patient facts
NEG = ("negative", "not amplified", "no evidence", "wildtype", "wild-type", "retained", "non-codeleted",
       "not detected", "absent", "no mutation", "proficient", "stable", "intact", "unmethylated")


def present(value):
    """True / False / None (unknown) for whether an alteration is present."""
    if value is None:
        return None
    v = str(value).lower()
    if any(n in v for n in NEG):
        return False
    return True


def patient_facts(profile):
    m = profile.get("markers", {})
    val = lambda k: (m.get(k) or {}).get("value")
    mg = str(val("MGMTp") or "").lower()
    idh = str(val("IDH") or "").lower()
    dex = get_path(profile, "clinical_status.dexamethasone_mg_per_day.value")
    return {
        "idh": "wildtype" if "wild" in idh else ("mutant" if "mut" in idh else "unknown"),
        "mgmt": "unmethylated" if "unmethyl" in mg else ("methylated" if "methyl" in mg else "unknown"),
        "setting": get_path(profile, "clinical_status.setting") or "unknown",
        "dex": dex,
        "markers": m,
    }


# keyword -> profile marker key
MARKER_MAP = [
    (r"egfr\s*viii|egfrviii", "EGFRvIII"),
    (r"egfr.*amplif", "EGFR_amp"),
    (r"braf\s*v600e", "BRAF_V600E"),
    (r"braf", "BRAF_other"),
    (r"h3\s*k27m|h3k27m|h3 k27", "H3K27M"),
    (r"idh.*mut", "IDH"),
    (r"\btmb\b|mutational burden|hypermut", "TMB"),
    (r"msi|mismatch|mmr", "MMR_MSI"),
    (r"pten", "PTEN"),
    (r"cdkn2a", "CDKN2A_B"),
    (r"nf1", "NF1"),
    (r"fgfr", "FGFR"),
    (r"ntrk", "NTRK"),
    (r"\bmet\b", "MET"),
    (r"pdgfra", "PDGFRA"),
    (r"mgmt.*unmethyl", "MGMTp_unmeth"),
    (r"mgmt.*methyl", "MGMTp_meth"),
]


def marker_status(req, facts):
    r = req.lower()
    for pat, key in MARKER_MAP:
        if re.search(pat, r):
            if key in ("MGMTp_meth", "MGMTp_unmeth"):
                want = "methylated" if key == "MGMTp_meth" else "unmethylated"
                return None if facts["mgmt"] == "unknown" else facts["mgmt"] == want
            if key == "IDH":
                return None if facts["idh"] == "unknown" else facts["idh"] == "mutant"
            return present((facts["markers"].get(key) or {}).get("value"))
    return None


def match(card, facts):
    pop = card.get("population") or {}
    if not pop and "off_tumour_type" in (card.get("tags") or []):
        card["patient_match"] = {"score": "low", "matches": [], "mismatches": ["evidence is from a different tumour type (off_tumour_type)"], "unknowns": []}
        return card
    if not pop:
        card["patient_match"] = {"score": "unknown", "matches": [], "mismatches": [], "unknowns": ["population not specified"]}
        return card
    matches, hard, soft, unknowns = [], [], [], []
    if "off_tumour_type" in (card.get("tags") or []):
        hard.append("evidence is from a different tumour type (off_tumour_type)")

    for field in ("idh", "mgmt"):
        want = pop.get(field)
        have = facts[field]
        if want in (None, "any"):
            continue
        if want == "unknown" or have == "unknown":
            unknowns.append("%s status (%s vs patient %s)" % (field.upper(), want, have))
        elif want == have:
            matches.append("%s %s" % (field.upper(), have))
        else:
            hard.append("requires %s %s; patient is %s" % (field.upper(), want, have))

    want, have = pop.get("setting"), facts["setting"]
    if want and want not in ("any", "unknown"):
        if have == "unknown":
            unknowns.append("disease setting")
        elif want == have:
            matches.append("setting %s" % have)
        elif want == "recurrent":
            soft.append("applies at recurrence (patient currently %s)" % have)
        elif want == "newly_diagnosed_pre_crt" and have == "newly_diagnosed_maintenance":
            is_trial = (card.get("source") or {}).get("type") == "trial_registry"
            (hard if is_trial else soft).append(
                "requires enrolment before chemoradiation; patient has completed it" if is_trial
                else "studied from the start of chemoradiation; patient is now in maintenance")
        else:
            soft.append("setting %s vs patient %s" % (want, have))

    for req in pop.get("required_markers") or []:
        st = marker_status(req, facts)
        if st is True:
            matches.append(req)
        elif st is False:
            hard.append("requires %s; patient negative" % req)
        else:
            unknowns.append("%s not tested / not extracted" % req)

    for exc in pop.get("excluded") or []:
        e = exc.lower()
        if "dexameth" in e or "steroid" in e:
            num = re.search(r"(\d+(?:\.\d+)?)\s*mg", e)
            if facts["dex"] is None:
                unknowns.append("current dexamethasone dose (exclusion: %s)" % exc)
            elif num and float(facts["dex"]) > float(num.group(1)):
                hard.append("excluded: %s (patient %s mg/day)" % (exc, facts["dex"]))
            else:
                matches.append("not excluded by %s" % exc)
        else:
            unknowns.append("exclusion to check manually: %s" % exc)

    if hard:
        score = "low"
    elif soft or unknowns:
        score = "partial"
    elif matches:
        score = "high"
    else:
        score = "unknown"
    card["patient_match"] = {"score": score, "matches": matches, "mismatches": hard + soft, "unknowns": unknowns}
    return card


# ------------------------------------------------------------------ merge + feasibility
def load_cards(run):
    cards_dir = run / "cards"
    appraised = {c["id"]: c for c in read_jsonl(cards_dir / "appraised.jsonl")}
    merged = dict(appraised)
    for f in sorted(cards_dir.glob("*.jsonl")):
        if f.name == "appraised.jsonl":
            continue
        for c in read_jsonl(f):
            merged.setdefault(c["id"], c)  # appraised copy wins
    return list(merged.values())


def attach_feasibility(cards, run):
    f = run / "feasibility.json"
    if not f.exists():
        return
    recs = json.loads(f.read_text(encoding="utf-8"))
    recs = recs if isinstance(recs, list) else recs.get("options", [])
    for c in cards:
        text = " ".join([c.get("claim", ""), (c.get("source") or {}).get("title", "") or ""]).lower()
        for r in recs:
            opt = (r.get("option") or "").lower()
            if opt and re.search(r"\b%s\b" % re.escape(opt), text):
                c["feasibility"] = {k: r.get(k) for k in ("cns_penetration", "india_access", "interaction_flags", "notes") if r.get(k) is not None}
                c["feasibility"]["option"] = r.get("option")
                break


def cmd_all(run):
    run = Path(run)
    profile = json.loads((run / "profile.json").read_text(encoding="utf-8"))
    facts = patient_facts(profile)
    cards = [match(grade(c), facts) for c in load_cards(run)]
    attach_feasibility(cards, run)
    write_jsonl(run / "cards_scored.jsonl", cards)
    summary = {"cards": len(cards), "by_level": {}, "by_match": {}}
    for c in cards:
        lv = c["evidence"].get("level") or "none"
        summary["by_level"][lv] = summary["by_level"].get(lv, 0) + 1
        ms = c["patient_match"]["score"]
        summary["by_match"][ms] = summary["by_match"].get(ms, 0) + 1
    print(json.dumps(summary, indent=2))


# ------------------------------------------------------------------ io scorecard
def _num(v):
    m = re.search(r"-?\d+(?:\.\d+)?", str(v)) if v is not None else None
    return float(m.group()) if m else None


def eval_rules(value, rules):
    if value is None or value == [] or value == "unknown":
        return "unknown", "Not tested or not extracted."
    text = json.dumps(value).lower() if isinstance(value, (list, dict)) else str(value).lower()
    for r in rules:
        if "numeric_gte" in r:
            n = _num(value) if not isinstance(value, (list, dict)) else None
            if n is not None and n >= r["numeric_gte"]:
                return r["status"], r.get("note", "")
        if "contains_any" in r and any(k.lower() in text for k in r["contains_any"]):
            return r["status"], r.get("note", "")
    return "unknown", "Value present but no rule matched: %s" % str(value)[:120]


def cmd_io(run):
    run = Path(run)
    profile = json.loads((run / "profile.json").read_text(encoding="utf-8"))
    verified = run / "io_rubric.verified.json"
    rubric_path = verified if verified.exists() else HERE / "io_rubric.json"
    warn = None if verified.exists() else "Using UNVERIFIED starter rubric; citations not yet checked."
    rubric = json.loads(rubric_path.read_text(encoding="utf-8"))
    rows, totals = [], {}
    for mk in rubric["markers"]:
        value = get_path(profile, mk["profile_path"])
        if isinstance(value, list) and value and isinstance(value[0], dict):
            value = [v.get("value") for v in value]
        status, note = eval_rules(value, mk["rules"])
        if status == "unknown":
            for alt in mk.get("also_check", []):
                v2 = get_path(profile, alt)
                s2, n2 = eval_rules(v2, mk["rules"])
                if s2 not in ("unknown",):
                    status, note, value = s2, n2 + " (from %s)" % alt, v2
                    break
        totals[status] = totals.get(status, 0) + 1
        rows.append({
            "id": mk["id"], "label": mk["label"], "patient_value": value, "status": status, "note": note,
            "evidence_level": mk.get("evidence_level"), "citation": mk.get("citation"),
            "source_id": mk.get("source_id") or mk.get("trial_id"), "verified": mk.get("verified", False),
        })
    order = {"favourable": 0, "unfavourable": 1, "mixed": 2, "context": 3, "unknown": 4}
    rows.sort(key=lambda r: order.get(r["status"], 9))
    card = {
        "rubric": str(rubric_path), "warning": warn, "totals": totals, "markers": rows,
        "unknowns_that_matter": [r["label"] for r in rows if r["status"] == "unknown"],
        "disclaimer": "Transparent tally of published associations, not a prediction of response or a recommendation.",
    }
    (run / "io_scorecard.json").write_text(json.dumps(card, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({"totals": totals, "warning": warn, "out": str(run / "io_scorecard.json")}, indent=2))


# ------------------------------------------------------------------ cli
def main(argv):
    if len(argv) < 3 or argv[1] not in ("grade", "match", "all", "io"):
        print(__doc__)
        return 2
    cmd, arg = argv[1], argv[2]
    if cmd == "grade":
        for c in read_jsonl(arg):
            print(json.dumps(grade(c), ensure_ascii=False))
    elif cmd == "match":
        run = Path(arg)
        facts = patient_facts(json.loads((run / "profile.json").read_text(encoding="utf-8")))
        for c in load_cards(run):
            print(json.dumps(match(c, facts), ensure_ascii=False))
    elif cmd == "all":
        cmd_all(arg)
    elif cmd == "io":
        cmd_io(arg)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
