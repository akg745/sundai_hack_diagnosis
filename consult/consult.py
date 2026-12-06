#!/usr/bin/env python3
"""consult.py - shared context, human-in-the-loop decisions and transcripts for board consults.

One consult = one board member + one research agent + one human reviewer, over N rounds.
Everything is stored under runs/<run_id>/consult/:

  context.json            shared state both agents read every round (via `context`)
  transcript.jsonl        append-only event log (who said what, when, which file)
  transcript.md           rendered, readable conversation (via `render`)
  profile_effective.json  profile + human-supplied facts (with provenance)

Commands
  init    RUN --board AGENT --research AGENT --profile PATH [--human-name N] [--human-role R] [--max-rounds 2]
  log     RUN --speaker AGENT --kind request|response|review|consult_note|note --file PATH [--unknowns PATH] [--text T]
  human   RUN --checkpoint pre_request|post_review|final --decision approve|edit|redirect|add_facts|extend|stop
              [--text T] [--question Q] [--fact PATH=VALUE ...]
  context RUN --for AGENT      -> writes consult/context_round<n>_<agent>.md and prints its path
  status  RUN                  -> what the orchestrator should do next
  render  RUN                  -> consult/transcript.md
  export  RUN [--out F]        -> JSON bundle for the consult-room UI
  ui      RUN                  -> consult/consult_room.html (self-contained, offline)
  app     --profile P --out F  -> interactive consult app (agents run in the page on claude.ai)
"""
import argparse
import copy
import datetime as dt
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PERSONAS = json.loads((HERE / "personas.json").read_text(encoding="utf-8"))


# ------------------------------------------------------------------ io
def now():
    return dt.datetime.now().isoformat(timespec="seconds")


def rj(p, default=None):
    p = Path(p)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default


def wj(p, o):
    Path(p).write_text(json.dumps(o, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def rjl(p):
    p = Path(p)
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()] if p.exists() else []


def cdir(run):
    d = Path(run) / "consult"
    d.mkdir(parents=True, exist_ok=True)
    return d


def ctx_load(run):
    c = rj(cdir(run) / "context.json")
    if not c:
        sys.exit("No consult in %s; run `consult.py init` first." % run)
    return c


def ctx_save(run, c):
    wj(cdir(run) / "context.json", c)


def persona(key, c=None):
    if key == "human":
        h = (c or {}).get("human", {})
        return {"name": h.get("name", PERSONAS["human"]["default_name"]), "role": h.get("role", PERSONAS["human"]["default_role"])}
    p = PERSONAS["agents"].get(key, {})
    return {"name": p.get("name", key), "role": p.get("role", key)}


def event(run, c, **kw):
    kw.setdefault("ts", now())
    kw.setdefault("round", c["round"])
    with (cdir(run) / "transcript.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(kw, ensure_ascii=False) + "\n")


def cur_round(c):
    while len(c["rounds"]) < c["round"]:
        c["rounds"].append({"n": len(c["rounds"]) + 1})
    return c["rounds"][c["round"] - 1]


# ------------------------------------------------------------------ profile overlay
def set_path(obj, path, value):
    parts = path.split(".")
    cur = obj
    for p in parts[:-1]:
        cur = cur.setdefault(p, {})
    cur[parts[-1]] = value


def get_path(obj, path):
    cur = obj
    for p in path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(p)
    return cur


def build_effective_profile(run, c):
    prof = copy.deepcopy(rj(c["profile_path"]))
    conflicts = []
    for f in c["human_facts"]:
        if f["path"] == "human_notes":
            prof.setdefault("human_notes", []).append({"note": f["value"], "source": f["source"], "added_at": f["added_at"]})
            continue
        existing = get_path(prof, f["path"])
        ex_val = existing.get("value") if isinstance(existing, dict) else existing
        ex_status = existing.get("status") if isinstance(existing, dict) else None
        if ex_val not in (None, "", []) and ex_status == "reported" and str(ex_val) != str(f["value"]):
            conflicts.append({"path": f["path"], "reported": ex_val, "human_supplied": f["value"]})
            set_path(prof, f["path"] + "_human_supplied", {"value": f["value"], "status": "human_supplied", "source": f["source"], "added_at": f["added_at"]})
            continue
        new = {"value": f["value"], "status": "human_supplied", "source": f["source"], "added_at": f["added_at"]}
        if isinstance(existing, dict):
            new = {**{k: v for k, v in existing.items() if k not in ("value", "status")}, **new}
        set_path(prof, f["path"], new)
        if f["path"] in prof.get("unknowns", []):
            prof["unknowns"].remove(f["path"])
    prof["_human_fact_conflicts"] = conflicts
    wj(cdir(run) / "profile_effective.json", prof)
    return prof, conflicts


# ------------------------------------------------------------------ commands
def cmd_init(a):
    run = Path(a.run)
    if (cdir(run) / "context.json").exists() and not a.force:
        sys.exit("Consult already exists (use --force to restart).")
    for f in ("transcript.jsonl", "transcript.md"):
        (cdir(run) / f).unlink(missing_ok=True)
    c = {
        "consult_id": run.name, "created_at": now(), "status": "awaiting_request",
        "board_agent": a.board, "research_agent": a.research,
        "human": {"name": a.human_name or PERSONAS["human"]["default_name"], "role": a.human_role or PERSONAS["human"]["default_role"]},
        "profile_path": str(Path(a.profile).resolve()), "max_rounds": a.max_rounds, "round": 1,
        "rounds": [{"n": 1}], "human_facts": [], "decisions": [],
    }
    ctx_save(run, c)
    build_effective_profile(run, c)
    b, r, h = persona(a.board), persona(a.research), persona("human", c)
    event(run, c, speaker="system", kind="open",
          text="Consult opened. Board: %s (%s). Research: %s (%s). Human reviewer: %s (%s). Max rounds: %d." % (
              b["name"], b["role"], r["name"], r["role"], h["name"], h["role"], a.max_rounds))
    print(json.dumps({"consult": str(cdir(run)), "next": "board agent writes round-1 request; then human checkpoint pre_request"}, indent=2))


def cmd_log(a):
    run, c = Path(a.run), ctx_load(a.run)
    rd = cur_round(c)
    content = rj(a.file) if a.file and a.file.endswith(".json") else None
    ev = {"speaker": a.speaker, "kind": a.kind, "file": a.file, "text": a.text}
    if a.kind == "request":
        rd.update({"request_file": a.file, "request_status": "draft", "to": content.get("to_agent") if content else c["research_agent"]})
        c["status"] = "awaiting_human_pre_request"
        ev["to"] = rd["to"]
    elif a.kind == "response":
        rd.update({"cards_file": a.file, "unknowns_file": a.unknowns})
        ev["unknowns"] = a.unknowns
        c["status"] = "awaiting_review"
    elif a.kind == "review":
        rd["review_file"] = a.file
        c["status"] = "awaiting_human_post_review"
    elif a.kind == "consult_note":
        c["consult_note_file"] = a.file
        c["status"] = "awaiting_human_final"
    ctx_save(run, c)
    event(run, c, **ev)
    print(json.dumps({"logged": a.kind, "round": c["round"], "status": c["status"]}))


def cmd_human(a):
    run, c = Path(a.run), ctx_load(a.run)
    rd = cur_round(c)
    h = persona("human", c)
    facts = []
    for f in a.fact or []:
        if "=" not in f:
            sys.exit("--fact must be PATH=VALUE")
        path, val = f.split("=", 1)
        rec = {"path": path.strip(), "value": val.strip(), "note": a.text, "source": "human reviewer: %s" % h["name"],
               "added_at": now(), "round": c["round"]}
        c["human_facts"].append(rec)
        facts.append(rec)
    _, conflicts = build_effective_profile(run, c)

    d, cp = a.decision, a.checkpoint
    outcome = {}
    if cp == "pre_request":
        if d == "approve":
            rd["request_status"] = "approved"
        elif d in ("edit", "redirect"):
            if not a.question:
                sys.exit("--question is required for edit/redirect")
            req = rj(rd["request_file"])
            req["question_original"] = req.get("question")
            req["question"] = a.question
            req["edited_by"] = h["name"]
            p = cdir(run) / ("request_round%d_human_edited.json" % c["round"])
            wj(p, req)
            rd.update({"request_file": str(p), "request_status": "edited"})
        elif d == "stop":
            c["status"] = "closing"
        if d != "stop":
            c["status"] = "ready_to_dispatch"
        outcome["next"] = "dispatch request to research agent" if d != "stop" else "board agent writes consult note"
    elif cp == "post_review":
        review = rj(rd.get("review_file")) or {}
        fu = review.get("follow_up_request")
        if d == "extend":
            c["max_rounds"] += 1
            d = "approve"
        if d in ("approve", "edit", "redirect") and c["round"] >= c["max_rounds"]:
            outcome["warning"] = "max_rounds reached; use --decision extend to allow another round"
            d = "stop"
        if d == "approve" and not fu:
            outcome["note"] = "board member proposed no follow-up; closing"
            d = "stop"
        if d in ("approve", "edit", "redirect"):
            nxt = copy.deepcopy(fu) if fu else {"board_member": c["board_agent"], "to_agent": c["research_agent"]}
            if d in ("edit", "redirect"):
                if not a.question:
                    sys.exit("--question is required for edit/redirect")
                nxt["question_original"] = nxt.get("question")
                nxt["question"] = a.question
                nxt["edited_by"] = h["name"]
            nxt["round"] = c["round"] + 1
            nxt["human_guidance"] = a.text
            nxt["human_facts_added"] = [f["path"] + " = " + f["value"] for f in facts]
            c["round"] += 1
            nrd = cur_round(c)
            p = cdir(run) / ("request_round%d.json" % c["round"])
            wj(p, nxt)
            nrd.update({"request_file": str(p), "request_status": "approved" if d == "approve" else "edited",
                        "to": nxt.get("to_agent", c["research_agent"])})
            c["status"] = "ready_to_dispatch"
            outcome["next"] = "dispatch round %d request (%s)" % (c["round"], p)
        elif d == "add_facts":
            c["status"] = "awaiting_human_post_review"
            outcome["next"] = "facts recorded; make the round decision (approve/edit/redirect/stop)"
        if d == "stop":
            c["status"] = "closing"
            outcome["next"] = "board agent writes consult note (mode close)"
    elif cp == "final":
        c["status"] = "closed" if d in ("approve", "stop") else "awaiting_human_final"
        outcome["next"] = "render transcript" if c["status"] == "closed" else "revise consult note"

    dec = {"checkpoint": cp, "decision": a.decision, "applied": d, "text": a.text, "question": a.question,
           "facts": [f["path"] + " = " + f["value"] for f in facts], "conflicts": conflicts, "round": rd["n"], "ts": now()}
    c["decisions"].append(dec)
    rd.setdefault("human_decisions", []).append(dec)
    ctx_save(run, c)
    if getattr(a, "recorded_by", "human") == "system":
        dec["recorded_by"] = "system"
        event(run, c, speaker="system", kind="seeded_decision", round=rd["n"],
              text="[seeded, no live human review] %s at %s checkpoint. %s" % (d, cp, a.text or ""))
    else:
        event(run, c, speaker="human", kind="decision", round=rd["n"], **{k: dec[k] for k in ("checkpoint", "decision", "applied", "text", "question", "facts", "conflicts")})
    print(json.dumps({"status": c["status"], "round": c["round"], **outcome}, indent=2))


def _short(s, n=160):
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _cards_summary(path, limit=12):
    rows = []
    for x in rjl(path)[:limit]:
        el = x.get("eligibility") or {}
        rows.append("- `%s` %s → **%s**%s" % (x.get("id"), _short(x.get("claim"), 140), el.get("verdict", x.get("direction", "")),
                                              (" (unknowns: %s)" % ", ".join(_short(d.get("criterion"), 40) for d in el.get("decisive", []) if d.get("status") == "unknown")[:200]) if el.get("decisive") else ""))
    return rows


def cmd_context(a):
    run, c = Path(a.run), ctx_load(a.run)
    prof, conflicts = build_effective_profile(run, c)
    me, other = persona(a.for_agent), persona(c["research_agent"] if a.for_agent == c["board_agent"] else c["board_agent"])
    h = persona("human", c)
    L = ["# Shared consult context: round %d" % c["round"], "",
         "You are **%s** (%s, simulated AI agent). You are working with **%s** (%s) and the human reviewer **%s** (%s)." % (
             me["name"], me["role"], other["name"], other["role"], h["name"], h["role"]),
         "Use your persona name when you write. The human's decisions and facts below take priority over your own assumptions.", "",
         "- Effective patient profile (includes human-supplied facts, marked `status: human_supplied`): `%s`" % (cdir(run) / "profile_effective.json"),
         "- Full event log: `%s`" % (cdir(run) / "transcript.jsonl"), ""]
    if c["human_facts"]:
        L += ["## Facts supplied by the human reviewer"] + ["- `%s` = %s (round %d)%s" % (f["path"], f["value"], f["round"], " - " + f["note"] if f.get("note") else "") for f in c["human_facts"]] + [""]
    if conflicts:
        L += ["## ⚠ Conflicts between reports and human-supplied facts (do not resolve yourself; flag them)"] + ["- `%s`: report says %s; human says %s" % (x["path"], x["reported"], x["human_supplied"]) for x in conflicts] + [""]
    for rd in c["rounds"]:
        L.append("## Round %d" % rd["n"])
        req = rj(rd.get("request_file")) or {}
        if req:
            L.append("**Question (%s):** %s" % (rd.get("request_status", "draft"), req.get("question")))
            if req.get("question_original") and req.get("question_original") != req.get("question"):
                L.append("*(Human edited; original: %s)*" % _short(req["question_original"], 300))
            if req.get("human_guidance"):
                L.append("**Human guidance:** %s" % req["human_guidance"])
        if rd.get("cards_file"):
            L += ["**Findings:**"] + _cards_summary(rd["cards_file"])
        rv = rj(rd.get("review_file")) or {}
        if rv:
            L += ["**Board review - learnt:**"] + ["- " + _short(x, 220) for x in rv.get("what_i_learnt", [])]
            L += ["**Board review - concerns:**"] + ["- " + _short(x, 220) for x in rv.get("concerns_with_the_evidence", [])]
        for d in rd.get("human_decisions", []):
            L.append("**Human decision (%s):** %s%s%s" % (d["checkpoint"], d["applied"], " - " + d["text"] if d.get("text") else "",
                                                        "; facts: " + "; ".join(d["facts"]) if d.get("facts") else ""))
        L.append("")
    p = cdir(run) / ("context_round%d_%s.md" % (c["round"], a.for_agent))
    p.write_text("\n".join(L), encoding="utf-8")
    print(str(p))


def cmd_status(a):
    c = ctx_load(a.run)
    nxt = {
        "awaiting_request": "Board agent (mode open) writes the round-1 request, then `log --kind request`.",
        "awaiting_human_pre_request": "HUMAN CHECKPOINT: show the request; ask approve / edit / add facts / stop; then `human --checkpoint pre_request`.",
        "ready_to_dispatch": "Send the round's request + `context --for <research agent>` to the research agent; then `log --kind response`.",
        "awaiting_review": "Board agent (mode review) with `context --for <board agent>`; then `log --kind review`.",
        "awaiting_human_post_review": "HUMAN CHECKPOINT: show learnt/concerns/proposed follow-up; ask approve / edit / redirect / add facts / extend / stop; then `human --checkpoint post_review`.",
        "closing": "Board agent (mode close) with context; then `log --kind consult_note`.",
        "awaiting_human_final": "HUMAN CHECKPOINT: show the consult note; approve or ask for changes; then `human --checkpoint final`.",
        "closed": "Run `render`.",
    }[c["status"]]
    print(json.dumps({"status": c["status"], "round": c["round"], "max_rounds": c["max_rounds"], "next": nxt}, indent=2))


def cmd_render(a):
    run, c = Path(a.run), ctx_load(a.run)
    evs = rjl(cdir(run) / "transcript.jsonl")
    b, r, h = persona(c["board_agent"]), persona(c["research_agent"]), persona("human", c)
    L = ["# Tumour-board consult transcript: %s" % c["consult_id"], "",
         "> " + PERSONAS["disclaimer"], "",
         "| Participant | Role | Type |", "|---|---|---|",
         "| %s | %s | simulated agent (`%s`) |" % (b["name"], b["role"], c["board_agent"]),
         "| %s | %s | simulated agent (`%s`) |" % (r["name"], r["role"], c["research_agent"]),
         "| %s | %s | **human** |" % (h["name"], h["role"]), "",
         "Status: **%s**, rounds: %d. Started %s." % (c["status"], len([x for x in c["rounds"] if x.get("request_file")]), c["created_at"]), ""]
    cur = None
    for e in evs:
        if e.get("round") != cur and e.get("speaker") != "system":
            cur = e["round"]
            L += ["---", "## Round %d" % cur, ""]
        t = e["ts"][11:16]
        sp = e["speaker"]
        if sp == "system":
            L += ["*%s - %s*" % (t, e.get("text")), ""]
            continue
        if sp == "human":
            L += ["### 🧑 %s %s - human decision at `%s` checkpoint" % (t, h["name"], e.get("checkpoint")),
                  "**Decision:** %s%s" % (e.get("decision"), "" if e.get("applied") == e.get("decision") else " (applied as: %s)" % e.get("applied"))]
            if e.get("text"):
                L.append("**Said:** %s" % e["text"])
            if e.get("question"):
                L.append("**New question:** %s" % e["question"])
            for f in e.get("facts") or []:
                L.append("- Added fact: `%s`" % f)
            for x in e.get("conflicts") or []:
                L.append("- ⚠ Conflict: `%s` report says %s, human says %s" % (x["path"], x["reported"], x["human_supplied"]))
            L.append("")
            continue
        p = persona(sp)
        k = e["kind"]
        content = rj(e["file"]) if e.get("file") and str(e["file"]).endswith(".json") else None
        if k == "request":
            to = persona(e.get("to") or c["research_agent"])
            L += ["### %s %s → %s: request" % (t, p["name"], to["name"]),
                  "> **%s**" % (content or {}).get("question", e.get("text")), ""]
            if content and content.get("why_it_matters"):
                L += ["*Why it matters:* " + _short(content["why_it_matters"], 600), ""]
            if content and content.get("human_guidance"):
                L += ["*Human guidance carried into this request:* " + content["human_guidance"], ""]
        elif k == "response":
            L += ["### %s %s → %s: findings" % (t, p["name"], b["name"])] + _cards_summary(e["file"], 15)
            unk = rj(e.get("unknowns")) if e.get("unknowns") else None
            if unk:
                items = unk if isinstance(unk, list) else unk.get("unknowns", [])
                L += ["", "*Open unknowns (%d):* %s" % (len(items), "; ".join(_short(i.get("item") if isinstance(i, dict) else i, 70) for i in items[:6]))]
            L.append("")
        elif k == "review":
            rv = content or {}
            L += ["### %s %s: review" % (t, p["name"]), "**Learnt:**"] + ["- " + _short(x, 300) for x in rv.get("what_i_learnt", [])]
            if rv.get("concerns_with_the_evidence"):
                L += ["", "**Concerns:**"] + ["- " + _short(x, 300) for x in rv["concerns_with_the_evidence"]]
            fu = rv.get("follow_up_request") or {}
            L += ["", "**Proposes:** %s%s" % (rv.get("decision"), " → \"%s\"" % _short(fu.get("question"), 500) if fu else ""), ""]
        elif k == "consult_note":
            n = content or {}
            L += ["### %s %s: consult note" % (t, p["name"]), n.get("consult_summary", ""), "", "**Questions for the care team:**"]
            L += ["%d. %s" % (i + 1, q) for i, q in enumerate(n.get("questions_for_the_care_team", []))]
            if n.get("how_the_iteration_changed_the_picture"):
                L += ["", "**How the rounds (and human input) changed the picture:** " + n["how_the_iteration_changed_the_picture"]]
            L.append("")
        else:
            L += ["### %s %s: %s" % (t, p["name"], k), e.get("text") or "", ""]
    if c["human_facts"]:
        L += ["---", "## Facts supplied by the human reviewer", "| Field | Value | Round | Note |", "|---|---|---|---|"]
        L += ["| `%s` | %s | %d | %s |" % (f["path"], f["value"], f["round"], f.get("note") or "") for f in c["human_facts"]]
    out = cdir(run) / "transcript.md"
    out.write_text("\n".join(L) + "\n", encoding="utf-8")
    print(str(out))


def cmd_export(a):
    """Bundle everything the consult-room UI needs into one JSON object."""
    run, c = Path(a.run), ctx_load(a.run)
    prof, conflicts = build_effective_profile(run, c)
    vmap = {"possibly_eligible": "potential_match", "eligible": "potential_match", "eligible_at_recurrence": "potential_match_at_recurrence",
            "likely_ineligible": "unlikely_match", "ineligible": "unlikely_match"}
    def card(x):
        el = x.get("eligibility") or {}
        v = vmap.get(el.get("verdict"), el.get("verdict"))
        if "closed_to_enrollment" in ((x.get("evidence") or {}).get("flags") or []) or "trial_evidence" in (x.get("tags") or []):
            v = "not_open"
        src = x.get("source") or {}
        return {"id": x.get("id"), "claim": x.get("claim"), "verdict": v or x.get("direction"), "quote": x.get("quote"),
                "source": {"id": src.get("id"), "url": src.get("url"), "title": src.get("title")},
                "setting": (x.get("population") or {}).get("setting"), "site": el.get("nearest_site"),
                "criteria": [{"c": d.get("criterion"), "s": d.get("status"), "e": d.get("evidence")} for d in el.get("decisive", [])]}
    evs = []
    for e in rjl(cdir(run) / "transcript.jsonl"):
        e = dict(e)
        f = e.get("file")
        if e.get("kind") == "response" and f:
            e["cards"] = [card(x) for x in rjl(f)]
            u = rj(e.get("unknowns")) if e.get("unknowns") else []
            e["unknown_items"] = [(i.get("item") if isinstance(i, dict) else i) for i in (u if isinstance(u, list) else u.get("unknowns", []))]
        elif f and str(f).endswith(".json"):
            e["content"] = rj(f)
        e.pop("file", None); e.pop("unknowns", None)
        evs.append(e)
    rd = cur_round(c)
    pending = None
    if c["status"].startswith("awaiting_human"):
        cp = c["status"].replace("awaiting_human_", "")
        pend = {"checkpoint": cp, "round": c["round"]}
        if cp == "post_review":
            rv = rj(rd.get("review_file")) or {}
            pend["proposed_question"] = (rv.get("follow_up_request") or {}).get("question")
            pend["board_decision"] = rv.get("decision")
            pend["for_the_human"] = rv.get("for_the_human")
        elif cp == "pre_request":
            pend["proposed_question"] = (rj(rd.get("request_file")) or {}).get("question")
        pending = pend
    people = {k: persona(k, c) for k in (c["board_agent"], c["research_agent"], "human")}
    m = prof.get("markers", {})
    key = [{"k": k, "v": (v or {}).get("value"), "st": (v or {}).get("status")} for k, v in m.items() if (v or {}).get("value")]
    out = {"consult_id": c["consult_id"], "status": c["status"], "round": c["round"], "max_rounds": c["max_rounds"],
           "board": c["board_agent"], "research": c["research_agent"], "people": people,
           "disclaimer": PERSONAS["disclaimer"], "pending": pending, "events": evs,
           "human_facts": c["human_facts"], "conflicts": conflicts,
           "profile": {"summary": "; ".join("%s: %s" % (x["k"], x["v"]) for x in key[:6]),
                       "diagnosis": [d.get("value") for d in prof.get("diagnosis", {}).get("reported", [])],
                       "flags": prof.get("diagnosis", {}).get("derived_flags", []), "markers": key,
                       "unknowns": prof.get("unknowns", []), "setting": prof.get("clinical_status", {}).get("setting")},
           "exported_at": now(), "run_dir": str(run)}
    if a.out:
        wj(a.out, out)
        print(a.out)
    else:
        print(json.dumps(out, ensure_ascii=False))


def cmd_ui(a):
    """Write a self-contained consult_room.html for this consult (works offline; decisions shown as CLI commands)."""
    run = Path(a.run)
    tpl = (HERE / "ui" / "consult_room.html").read_text(encoding="utf-8")
    class A: pass
    x = A(); x.run = a.run; x.out = str(cdir(run) / "ui_data.json")
    cmd_export(x)
    data = (cdir(run) / "ui_data.json").read_text(encoding="utf-8").replace("<", "\\u003c")
    html = tpl.replace("/*__CONSULT_DATA__*/null", data)
    out = cdir(run) / "consult_room.html"
    out.write_text(html, encoding="utf-8")
    print(str(out))


def cmd_app(a):
    """Write the interactive consult app (runs agents in the page on claude.ai) with personas + profile embedded."""
    prof = rj(a.profile)
    cfg = {"personas": PERSONAS, "profile": prof, "mcp_server": a.mcp_server}
    tpl = (HERE / "ui" / "consult_app.html").read_text(encoding="utf-8")
    data = json.dumps(cfg, ensure_ascii=False).replace("<", "\\u003c")
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(tpl.replace("/*__APP_CONFIG__*/null", data), encoding="utf-8")
    print(str(out))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("init"); s.add_argument("run"); s.add_argument("--board", default="board-neuro-oncologist")
    s.add_argument("--research", default="trial-matcher"); s.add_argument("--profile", required=True)
    s.add_argument("--human-name"); s.add_argument("--human-role"); s.add_argument("--max-rounds", type=int, default=2)
    s.add_argument("--force", action="store_true")
    s = sub.add_parser("log"); s.add_argument("run"); s.add_argument("--speaker", required=True)
    s.add_argument("--kind", required=True, choices=["request", "response", "review", "consult_note", "note"])
    s.add_argument("--file"); s.add_argument("--unknowns"); s.add_argument("--text")
    s = sub.add_parser("human"); s.add_argument("run")
    s.add_argument("--checkpoint", required=True, choices=["pre_request", "post_review", "final"])
    s.add_argument("--decision", required=True, choices=["approve", "edit", "redirect", "add_facts", "extend", "stop"])
    s.add_argument("--text"); s.add_argument("--question"); s.add_argument("--fact", action="append")
    s.add_argument("--recorded-by", default="human", choices=["human", "system"],
                   help="'system' only for seeded/replayed rounds that had no live human review")
    s = sub.add_parser("context"); s.add_argument("run"); s.add_argument("--for", dest="for_agent", required=True)
    s = sub.add_parser("status"); s.add_argument("run")
    s = sub.add_parser("render"); s.add_argument("run")
    s = sub.add_parser("export"); s.add_argument("run"); s.add_argument("--out")
    s = sub.add_parser("ui"); s.add_argument("run")
    s = sub.add_parser("app"); s.add_argument("--profile", required=True); s.add_argument("--out", required=True)
    s.add_argument("--mcp-server", default="Parallel Search", help="display name of the search connector the page calls")
    a = ap.parse_args()
    {"init": cmd_init, "log": cmd_log, "human": cmd_human, "context": cmd_context, "status": cmd_status,
     "render": cmd_render, "export": cmd_export, "ui": cmd_ui, "app": cmd_app}[a.cmd](a)


if __name__ == "__main__":
    main()
