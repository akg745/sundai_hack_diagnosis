#!/usr/bin/env python3
"""evaluate.py - recall against the answer key, and citation quality.

  python eval/evaluate.py runs/<run_id> [--key eval/answer_key.json] [--all-cards]

By default only verified / partially supported cards count towards recall
(cards_verified.jsonl). --all-cards also scores cards_scored.jsonl so you can
compare before vs after verification.
"""
import argparse
import json
from pathlib import Path


def read_jsonl(p):
    p = Path(p)
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()] if p.exists() else []


def card_text(c):
    s = c.get("source") or {}
    return " ".join(str(x or "") for x in (c.get("claim"), c.get("quote"), s.get("title"), s.get("id"))).lower()


def found(item, cards):
    for c in cards:
        sid = str((c.get("source") or {}).get("id", "")).upper()
        if any(x.upper() in sid for x in item.get("source_ids", [])):
            return c["id"]
        t = card_text(c)
        for group in item.get("keywords", []):
            if all(k.lower() in t for k in group):
                return c["id"]
    return None


def recall(cards, key):
    rows, hit = [], 0
    for it in key["items"]:
        cid = found(it, cards)
        hit += bool(cid)
        rows.append({"id": it["id"], "question": it.get("question"), "found": bool(cid), "card": cid, "what": it["what"]})
    return {"recall": round(hit / len(key["items"]), 3), "found": hit, "total": len(key["items"]), "items": rows}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run")
    ap.add_argument("--key", default=str(Path(__file__).with_name("answer_key.json")))
    ap.add_argument("--all-cards", action="store_true")
    a = ap.parse_args()
    run, key = Path(a.run), json.loads(Path(a.key).read_text(encoding="utf-8"))

    verified_all = read_jsonl(run / "cards_verified.jsonl")
    statuses = {}
    for c in verified_all:
        s = (c.get("verification") or {}).get("status", "unchecked")
        statuses[s] = statuses.get(s, 0) + 1
    good = [c for c in verified_all if (c.get("verification") or {}).get("status") in ("verified", "partially_supported")]
    n = len(verified_all)
    report = {
        "run": str(run),
        "verification": {
            "cards_checked": n,
            "statuses": statuses,
            "invalid_citation_rate": round((statuses.get("unsupported", 0) + statuses.get("source_not_found", 0)) / n, 3) if n else None,
        },
        "after_verification": recall(good, key),
    }
    if a.all_cards:
        report["before_verification"] = recall(read_jsonl(run / "cards_scored.jsonl"), key)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    (run / "eval_report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
