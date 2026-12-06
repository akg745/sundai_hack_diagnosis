#!/usr/bin/env python3
"""rt.py - research tools for the agents.

Thin, dependency-free wrappers around public biomedical APIs. Every command
prints JSON to stdout; errors go to stderr with a non-zero exit code.

  pubmed   search | fetch            NCBI E-utilities
  epmc     search | fulltext         Europe PMC (incl. preprints)
  ctgov    search | get              ClinicalTrials.gov API v2
  civic    search                    CIViC nightly clinical evidence summaries
  oncokb   mutation | cna | fusion   OncoKB (needs ONCOKB_TOKEN)
  openalex cited-by | refs           OpenAlex citation graph
  cbio     studies | freq            cBioPortal public API
  verify                             independently re-fetch sources, check quotes (>=0.9),
                                     retractions, withdrawals, title/year mismatches
  ctri                               one polite CTRI page fetch (3-5 s spacing, no CAPTCHA solving)

Environment: NCBI_API_KEY, ONCOKB_TOKEN, CONTACT_EMAIL (all optional except
ONCOKB_TOKEN for oncokb).
"""
import argparse
import csv
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

UA = "sundai-research-agents/0.1 (+hackathon; mailto:%s)" % os.environ.get("CONTACT_EMAIL", "unknown@example.org")
CACHE = Path(os.environ.get("RT_CACHE", Path.home() / ".cache" / "research-agents"))
EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"
EPMC = "https://www.ebi.ac.uk/europepmc/webservices/rest/"
CTGOV = "https://clinicaltrials.gov/api/v2/"
OPENALEX = "https://api.openalex.org/"
CBIO = "https://www.cbioportal.org/api/"
ONCOKB = "https://www.oncokb.org/api/v1/"
CIVIC_TSV = "https://civicdb.org/downloads/nightly/nightly-ClinicalEvidenceSummaries.tsv"


# --------------------------------------------------------------------------- http
def http(url, params=None, data=None, headers=None, tries=4, raw=False):
    if params:
        url = url + ("&" if "?" in url else "?") + urllib.parse.urlencode(params, doseq=True)
    h = {"User-Agent": UA, "Accept": "application/json"}
    h.update(headers or {})
    body = None
    if data is not None:
        body = json.dumps(data).encode()
        h["Content-Type"] = "application/json"
    delay = 1.0
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, data=body, headers=h, method="POST" if body else "GET")
            with urllib.request.urlopen(req, timeout=60) as r:
                content = r.read()
                return content if raw else json.loads(content.decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and attempt < tries - 1:
                time.sleep(delay)
                delay *= 2
                continue
            msg = e.read().decode("utf-8", "replace")[:500]
            raise RuntimeError("HTTP %s for %s: %s" % (e.code, url.split("?")[0], msg))
        except urllib.error.URLError as e:
            if attempt < tries - 1:
                time.sleep(delay)
                delay *= 2
                continue
            raise RuntimeError("Network error for %s: %s" % (url.split("?")[0], e.reason))


def ncbi_params(p):
    p = dict(p)
    if os.environ.get("NCBI_API_KEY"):
        p["api_key"] = os.environ["NCBI_API_KEY"]
    if os.environ.get("CONTACT_EMAIL"):
        p["email"] = os.environ["CONTACT_EMAIL"]
    p["tool"] = "sundai-research-agents"
    return p


def ncbi_pause():
    time.sleep(0.11 if os.environ.get("NCBI_API_KEY") else 0.35)


def out(obj):
    json.dump(obj, sys.stdout, indent=2, ensure_ascii=False)
    sys.stdout.write("\n")


# --------------------------------------------------------------------------- pubmed
def pubmed_search(query, max_n=20, since=None, sort="relevance", lang=None):
    term = query + (" AND (%s)" % " OR ".join("%s[la]" % l for l in lang.split(",")) if lang else "")
    p = {"db": "pubmed", "term": term, "retmax": max_n, "retmode": "json", "sort": sort}
    if since:
        p.update({"datetype": "pdat", "mindate": str(since), "maxdate": "3000"})
    ids = http(EUTILS + "esearch.fcgi", ncbi_params(p))["esearchresult"].get("idlist", [])
    if not ids:
        return []
    ncbi_pause()
    summ = http(EUTILS + "esummary.fcgi", ncbi_params({"db": "pubmed", "id": ",".join(ids), "retmode": "json"}))["result"]
    res = []
    for pmid in ids:
        s = summ.get(pmid, {})
        doi = next((a["value"] for a in s.get("articleids", []) if a.get("idtype") == "doi"), None)
        res.append({
            "pmid": pmid,
            "title": s.get("title"),
            "journal": s.get("fulljournalname") or s.get("source"),
            "pubdate": s.get("pubdate"),
            "pubtypes": s.get("pubtype", []),
            "doi": doi,
            "url": "https://pubmed.ncbi.nlm.nih.gov/%s/" % pmid,
        })
    return res


def _text(el):
    return "".join(el.itertext()).strip() if el is not None else ""


def pubmed_fetch(pmids):
    pmids = [p.strip().replace("PMID:", "") for p in pmids if p.strip()]
    res = []
    for i in range(0, len(pmids), 100):
        chunk = pmids[i:i + 100]
        xml = http(EUTILS + "efetch.fcgi", ncbi_params({"db": "pubmed", "id": ",".join(chunk), "retmode": "xml"}), raw=True)
        root = ET.fromstring(xml)
        for art in root.findall(".//PubmedArticle"):
            mc = art.find("MedlineCitation")
            a = mc.find("Article")
            parts = []
            for t in a.findall("./Abstract/AbstractText"):
                label = t.get("Label")
                parts.append(("%s: " % label if label else "") + _text(t))
            ids = {x.get("IdType"): x.text for x in art.findall(".//PubmedData/ArticleIdList/ArticleId")}
            pubtypes = [_text(x) for x in a.findall("./PublicationTypeList/PublicationType")]
            retracted = "Retracted Publication" in pubtypes or any(
                c.get("RefType") == "RetractionIn" for c in mc.findall(".//CommentsCorrections"))
            year = _text(a.find("./Journal/JournalIssue/PubDate/Year")) or _text(a.find("./Journal/JournalIssue/PubDate/MedlineDate"))[:4]
            res.append({
                "pmid": _text(mc.find("PMID")),
                "title": _text(a.find("ArticleTitle")),
                "journal": _text(a.find("./Journal/Title")),
                "year": int(year) if year.isdigit() else None,
                "abstract": "\n".join(parts),
                "pubtypes": pubtypes,
                "retracted": retracted,
                "doi": ids.get("doi"),
                "pmcid": ids.get("pmc"),
                "url": "https://pubmed.ncbi.nlm.nih.gov/%s/" % _text(mc.find("PMID")),
            })
        ncbi_pause()
    return res


# --------------------------------------------------------------------------- europe pmc
def epmc_search(query, max_n=20, since=None, lang=None):
    if since:
        query += " AND PUB_YEAR:[%s TO 3000]" % since
    if lang:
        query += " AND (%s)" % " OR ".join('LANG:"%s"' % l for l in lang.split(","))
    r = http(EPMC + "search", {"query": query, "format": "json", "pageSize": max_n, "resultType": "core"})
    res = []
    for it in r.get("resultList", {}).get("result", []):
        res.append({
            "id": it.get("id"),
            "source": it.get("source"),  # MED, PMC, PPR (preprint), AGR...
            "pmid": it.get("pmid"),
            "pmcid": it.get("pmcid"),
            "doi": it.get("doi"),
            "title": it.get("title"),
            "journal": (it.get("journalInfo") or {}).get("journal", {}).get("title") or it.get("bookOrReportDetails", {}).get("publisher"),
            "year": int(it["pubYear"]) if str(it.get("pubYear", "")).isdigit() else None,
            "pubtypes": (it.get("pubTypeList") or {}).get("pubType", []),
            "is_preprint": it.get("source") == "PPR",
            "open_access": it.get("isOpenAccess") == "Y",
            "abstract": re.sub(r"<[^>]+>", "", it.get("abstractText", "") or ""),
        })
    return res


def epmc_fulltext(pmcid):
    pmcid = pmcid if pmcid.upper().startswith("PMC") else "PMC" + pmcid
    xml = http(EPMC + "%s/fullTextXML" % pmcid, raw=True)
    root = ET.fromstring(xml)
    body = root.find(".//body")
    text = re.sub(r"\s+", " ", _text(body if body is not None else root))
    return {"pmcid": pmcid, "chars": len(text), "text": text}


# --------------------------------------------------------------------------- clinicaltrials.gov
def _ct_summary(st, full=False):
    ps = st.get("protocolSection", {})
    idm, sm = ps.get("identificationModule", {}), ps.get("statusModule", {})
    dm, cm = ps.get("designModule", {}), ps.get("conditionsModule", {})
    am, em = ps.get("armsInterventionsModule", {}), ps.get("eligibilityModule", {})
    lm, desc = ps.get("contactsLocationsModule", {}), ps.get("descriptionModule", {})
    locs = lm.get("locations", []) or []
    d = {
        "nct": idm.get("nctId"),
        "title": idm.get("briefTitle"),
        "official_title": idm.get("officialTitle"),
        "status": sm.get("overallStatus"),
        "phases": dm.get("phases", []),
        "conditions": cm.get("conditions", []),
        "interventions": [i.get("name") for i in am.get("interventions", []) or []],
        "countries": sorted({l.get("country") for l in locs if l.get("country")}),
        "brief_summary": desc.get("briefSummary"),
        "url": "https://clinicaltrials.gov/study/%s" % idm.get("nctId"),
    }
    if full:
        d.update({
            "detailed_description": desc.get("detailedDescription"),
            "eligibility_criteria": em.get("eligibilityCriteria"),
            "min_age": em.get("minimumAge"),
            "max_age": em.get("maximumAge"),
            "sex": em.get("sex"),
            "enrollment": dm.get("enrollmentInfo", {}).get("count"),
            "start_date": sm.get("startDateStruct", {}).get("date"),
            "last_update": sm.get("lastUpdatePostDateStruct", {}).get("date"),
            "locations": [{"facility": l.get("facility"), "city": l.get("city"), "country": l.get("country"),
                           "status": l.get("status")} for l in locs],
        })
    return d


def ctgov_search(cond=None, term=None, status=None, max_n=100, country=None):
    p = {"format": "json", "pageSize": min(max_n, 1000)}
    if cond:
        p["query.cond"] = cond
    if term:
        p["query.term"] = term
    if country:
        p["query.locn"] = country
    if status:
        p["filter.overallStatus"] = status
    res, token = [], None
    while len(res) < max_n:
        if token:
            p["pageToken"] = token
        r = http(CTGOV + "studies", p)
        res += [_ct_summary(s) for s in r.get("studies", [])]
        token = r.get("nextPageToken")
        if not token:
            break
    return res[:max_n]


def ctgov_get(nct):
    return _ct_summary(http(CTGOV + "studies/%s" % nct, {"format": "json"}), full=True)


# --------------------------------------------------------------------------- civic
def _civic_rows():
    CACHE.mkdir(parents=True, exist_ok=True)
    f = CACHE / "civic_clinical_evidence.tsv"
    if not f.exists() or time.time() - f.stat().st_mtime > 7 * 86400:
        f.write_bytes(http(CIVIC_TSV, raw=True, headers={"Accept": "text/tab-separated-values"}))
    with f.open(encoding="utf-8") as fh:
        return list(csv.DictReader(fh, delimiter="\t"))


def civic_search(gene, disease=None, max_n=50):
    rows = _civic_rows()
    if not rows:
        return []
    cols = rows[0].keys()
    gene_cols = [c for c in cols if any(k in c.lower() for k in ("molecular_profile", "gene", "feature"))]
    dis_cols = [c for c in cols if "disease" in c.lower()]
    pat = re.compile(r"\b%s\b" % re.escape(gene), re.I)
    keep = ("molecular_profile", "disease", "therapies", "therapy_interaction_type", "evidence_type",
            "evidence_direction", "evidence_level", "significance", "evidence_statement", "citation",
            "citation_id", "source_type", "rating", "evidence_status", "evidence_id", "evidence_civic_url")
    res = []
    for r in rows:
        if not any(pat.search(r.get(c) or "") for c in gene_cols):
            continue
        if disease and not any(disease.lower() in (r.get(c) or "").lower() for c in dis_cols):
            continue
        res.append({k: v for k, v in r.items() if k in keep and v} or r)
        if len(res) >= max_n:
            break
    return res


# --------------------------------------------------------------------------- oncokb
def oncokb(path, params):
    tok = os.environ.get("ONCOKB_TOKEN")
    if not tok:
        raise RuntimeError("ONCOKB_TOKEN is not set (free academic token: https://www.oncokb.org/account/register)")
    r = http(ONCOKB + path, params, headers={"Authorization": "Bearer " + tok})
    return {
        "query": r.get("query"),
        "oncogenic": r.get("oncogenic"),
        "mutation_effect": (r.get("mutationEffect") or {}).get("knownEffect"),
        "highest_sensitive_level": r.get("highestSensitiveLevel"),
        "highest_resistance_level": r.get("highestResistanceLevel"),
        "gene_summary": r.get("geneSummary"),
        "variant_summary": r.get("variantSummary"),
        "tumor_type_summary": r.get("tumorTypeSummary"),
        "treatments": [{
            "drugs": [d.get("drugName") for d in t.get("drugs", [])],
            "level": t.get("level"),
            "cancer_type": (t.get("levelAssociatedCancerType") or {}).get("name"),
            "description": t.get("description"),
            "pmids": t.get("pmids", []),
        } for t in r.get("treatments", [])],
    }


# --------------------------------------------------------------------------- openalex
def _oa(params=None, path="works"):
    p = dict(params or {})
    if os.environ.get("CONTACT_EMAIL"):
        p["mailto"] = os.environ["CONTACT_EMAIL"]
    return http(OPENALEX + path, p)


def _oa_work_id(doi):
    doi = re.sub(r"^(doi:|https?://(dx\.)?doi\.org/)", "", doi.strip(), flags=re.I)
    w = _oa(path="works/doi:%s" % doi)
    return w


def _oa_brief(w):
    return {
        "openalex": w.get("id"), "doi": w.get("doi"), "title": w.get("display_name"),
        "year": w.get("publication_year"), "type": w.get("type"), "cited_by_count": w.get("cited_by_count"),
        "venue": ((w.get("primary_location") or {}).get("source") or {}).get("display_name"),
        "pmid": (w.get("ids") or {}).get("pmid"),
    }


def openalex_cited_by(doi, max_n=50, since=None):
    w = _oa_work_id(doi)
    wid = w["id"].rsplit("/", 1)[-1]
    flt = "cites:%s" % wid + (",from_publication_date:%s-01-01" % since if since else "")
    r = _oa({"filter": flt, "sort": "cited_by_count:desc", "per-page": min(max_n, 200)})
    return {"work": _oa_brief(w), "cited_by": [_oa_brief(x) for x in r.get("results", [])]}


def openalex_refs(doi):
    w = _oa_work_id(doi)
    ids = [x.rsplit("/", 1)[-1] for x in w.get("referenced_works", [])][:100]
    res = []
    for i in range(0, len(ids), 50):
        r = _oa({"filter": "openalex:" + "|".join(ids[i:i + 50]), "per-page": 50})
        res += [_oa_brief(x) for x in r.get("results", [])]
    return {"work": _oa_brief(w), "references": res}


def openalex_abstract(doi):
    w = _oa_work_id(doi)
    inv = w.get("abstract_inverted_index") or {}
    pos = sorted((i, word) for word, idx in inv.items() for i in idx)
    return (w.get("display_name") or "") + "\n" + " ".join(word for _, word in pos)


# --------------------------------------------------------------------------- cbioportal
def cbio_studies(keyword):
    r = http(CBIO + "studies", {"keyword": keyword, "projection": "SUMMARY", "pageSize": 200})
    return [{"study_id": s.get("studyId"), "name": s.get("name"), "samples": s.get("allSampleCount"),
             "citation": s.get("citation"), "pmid": s.get("pmid")} for s in r]


def _sample_list_size(list_id):
    try:
        return len(http(CBIO + "sample-lists/%s" % list_id, {"projection": "DETAILED"}).get("sampleIds", []))
    except RuntimeError:
        return None


def cbio_freq(gene, study):
    g = http(CBIO + "genes/%s" % gene.upper())
    eid = g["entrezGeneId"]
    res = {"gene": gene.upper(), "study": study, "entrez": eid}
    try:
        muts = http(CBIO + "molecular-profiles/%s_mutations/mutations/fetch" % study, {"projection": "SUMMARY"},
                    data={"entrezGeneIds": [eid], "sampleListId": "%s_sequenced" % study})
        res["mutated_samples"] = len({m["sampleId"] for m in muts})
        res["mutation_profiled"] = _sample_list_size("%s_sequenced" % study)
        res["top_protein_changes"] = sorted({m.get("proteinChange") for m in muts if m.get("proteinChange")})[:25]
    except RuntimeError as e:
        res["mutation_error"] = str(e)[:200]
    try:
        cna = http(CBIO + "molecular-profiles/%s_gistic/discrete-copy-number/fetch" % study,
                   {"discreteCopyNumberEventType": "HOMDEL_AND_AMP", "projection": "SUMMARY"},
                   data={"entrezGeneIds": [eid], "sampleListId": "%s_cna" % study})
        res["amplified_samples"] = len({c["sampleId"] for c in cna if c.get("alteration") == 2})
        res["deep_deleted_samples"] = len({c["sampleId"] for c in cna if c.get("alteration") == -2})
        res["cna_profiled"] = _sample_list_size("%s_cna" % study)
    except RuntimeError as e:
        res["cna_error"] = str(e)[:200]
    parts = []
    if "mutated_samples" in res:
        parts.append("mutation %s/%s" % (res["mutated_samples"], res.get("mutation_profiled")))
    if "amplified_samples" in res:
        parts.append("amplification %s/%s, deep deletion %s/%s" % (
            res["amplified_samples"], res.get("cna_profiled"), res["deep_deleted_samples"], res.get("cna_profiled")))
    res["summary"] = "%s in %s: %s" % (res["gene"], study, "; ".join(parts) or "no data")
    return res


# --------------------------------------------------------------------------- verify
def _norm_tokens(s):
    s = (s or "").lower()
    s = s.translate(str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"',
                                   "–": "-", "—": "-", "−": "-", " ": " ", "≥": ">=", "≤": "<="}))
    return re.findall(r"[a-z0-9]+(?:\.[0-9]+)?", s)


def quote_match(quote, source_text, n=4):
    """Return fraction of the quote's word n-grams found in the source (1.0 = exact)."""
    q, s = _norm_tokens(quote), _norm_tokens(source_text)
    if not q or not s:
        return 0.0
    if " ".join(q) in " ".join(s):
        return 1.0
    if len(q) < n:
        return 0.0
    grams = {tuple(s[i:i + n]) for i in range(len(s) - n + 1)}
    qg = [tuple(q[i:i + n]) for i in range(len(q) - n + 1)]
    return sum(g in grams for g in qg) / len(qg)


def source_meta(source_id):
    """Fetch the source independently. Returns dict(text, title, year, retracted, withdrawn) or None if not found,
    or the string '__NOT_AUTO__' for sources that need a manual read."""
    sid = (source_id or "").strip()
    m = re.match(r"(?i)pmid:\s*(\d+)$", sid) or re.match(r"^(\d{6,9})$", sid)
    if m:
        r = pubmed_fetch([m.group(1)])
        if not r:
            return None
        a = r[0]
        return {"text": "%s\n%s" % (a["title"], a["abstract"]), "title": a["title"], "year": a["year"],
                "retracted": a["retracted"], "withdrawn": False}
    m = re.search(r"(NCT\d{8})", sid, re.I)
    if m:
        try:
            t = ctgov_get(m.group(1).upper())
        except RuntimeError as e:
            if "HTTP 404" in str(e):
                return None
            raise
        text = "\n".join(str(t.get(k) or "") for k in ("title", "official_title", "brief_summary",
                                                         "detailed_description", "eligibility_criteria"))
        return {"text": text, "title": t.get("title"), "year": None, "retracted": False,
                "withdrawn": (t.get("status") or "").upper() == "WITHDRAWN", "trial_status": t.get("status")}
    m = re.match(r"(?i)(doi:\s*|https?://(dx\.)?doi\.org/)(10\..+)$", sid)
    if m:
        doi = m.group(3)
        r = epmc_search('DOI:"%s"' % doi, 1)
        if r and r[0].get("abstract"):
            it = r[0]
            retracted = any("retract" in str(x).lower() for x in it.get("pubtypes", []))
            return {"text": "%s\n%s" % (it["title"], it["abstract"]), "title": it["title"], "year": it.get("year"),
                    "retracted": retracted, "withdrawn": False}
        try:
            w = _oa_work_id(doi)
        except RuntimeError as e:
            if "HTTP 404" in str(e):
                return None
            raise
        inv = w.get("abstract_inverted_index") or {}
        pos = sorted((i, word) for word, idx in inv.items() for i in idx)
        return {"text": (w.get("display_name") or "") + "\n" + " ".join(x for _, x in pos), "title": w.get("display_name"),
                "year": w.get("publication_year"), "retracted": bool(w.get("is_retracted")), "withdrawn": False}
    return "__NOT_AUTO__"


def source_text(source_id):
    m = source_meta(source_id)
    return m if m in (None, "__NOT_AUTO__") else m["text"]


def verify_cards(path, out_path, threshold=0.9, title_min=0.6):
    """Independent re-fetch of every card's source. Statuses:
    quote_found | quote_not_found | source_not_found | source_error (verified stays null) |
    retracted | withdrawn | title_mismatch | year_mismatch | not_auto_checkable"""
    cards = [json.loads(l) for l in Path(path).read_text(encoding="utf-8").splitlines() if l.strip()]
    cache, results = {}, []
    for c in cards:
        src = c.get("source") or {}
        sid = src.get("id", "")
        av = {}
        if "no_kb_evidence" in (c.get("tags") or []):
            av = {"status": "not_applicable"}
        else:
            try:
                if sid not in cache:
                    cache[sid] = source_meta(sid)
                meta = cache[sid]
            except RuntimeError as e:
                meta, av["error"] = "__ERROR__", str(e)[:200]
            if meta == "__ERROR__":
                av["status"] = "source_error"
            elif meta == "__NOT_AUTO__":
                av["status"] = "not_auto_checkable"
            elif meta is None:
                av["status"] = "source_not_found"
            elif meta.get("retracted"):
                av["status"] = "retracted"
            elif meta.get("withdrawn"):
                av["status"] = "withdrawn"
            elif src.get("title") and meta.get("title") and quote_match(src["title"], meta["title"], n=2) < title_min \
                    and quote_match(meta["title"], src["title"], n=2) < title_min:
                av.update({"status": "title_mismatch", "fetched_title": meta["title"]})
            elif src.get("year") and meta.get("year") and abs(int(src["year"]) - int(meta["year"])) > 1:
                av.update({"status": "year_mismatch", "fetched_year": meta["year"]})
            else:
                frac = round(quote_match(c.get("quote", ""), meta["text"]), 3) if c.get("quote") else 0.0
                av.update({"status": "quote_found" if frac >= threshold else "quote_not_found", "match_fraction": frac})
                if meta.get("trial_status"):
                    av["trial_status"] = meta["trial_status"]
        c["auto_verify"] = av
        results.append(c)
    Path(out_path).write_text("\n".join(json.dumps(c, ensure_ascii=False) for c in results) + "\n", encoding="utf-8")
    counts = {}
    for c in results:
        counts[c["auto_verify"]["status"]] = counts.get(c["auto_verify"]["status"], 0) + 1
    return {"cards": len(results), "counts": counts, "out": str(out_path)}


# --------------------------------------------------------------------------- ctri (polite, manual fallback)
CAPTCHA_HINTS = ("captcha", "verification code", "enter the characters", "are you a robot")


def ctri_get(url, min_delay=3.0, max_delay=5.0):
    """Fetch ONE CTRI page, waiting min..max seconds first. Never solves CAPTCHAs and never crawls.
    If the page is gated, returns source_error: manual_step so a person can look it up."""
    import random
    if "ctri.nic.in" not in url:
        raise RuntimeError("ctri_get only fetches ctri.nic.in pages")
    stamp = CACHE / "ctri_last_fetch"
    CACHE.mkdir(parents=True, exist_ok=True)
    last = float(stamp.read_text()) if stamp.exists() else 0.0
    wait = random.uniform(min_delay, max_delay) - (time.time() - last)
    if wait > 0:
        time.sleep(wait)
    stamp.write_text(str(time.time()))
    try:
        html = http(url, raw=True, headers={"Accept": "text/html"}, tries=1).decode("utf-8", "replace")
    except RuntimeError as e:
        return {"url": url, "source_error": "fetch_failed", "detail": str(e)[:200], "next_step": "manual lookup"}
    if any(h in html.lower() for h in CAPTCHA_HINTS):
        return {"url": url, "source_error": "manual_step",
                "detail": "Page is CAPTCHA-gated; automated solving is not allowed.",
                "next_step": "Open the page in a browser, solve the CAPTCHA yourself, and save the record text to raw/trial-matcher/."}
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))
    return {"url": url, "chars": len(text), "text": text[:20000]}


# --------------------------------------------------------------------------- cli
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("pubmed").add_subparsers(dest="sub", required=True)
    s = p.add_parser("search"); s.add_argument("--query", required=True); s.add_argument("--max", type=int, default=20)
    s.add_argument("--since", type=int); s.add_argument("--sort", default="relevance", choices=["relevance", "pub_date"])
    s.add_argument("--lang", default="eng", help="comma-separated PubMed language codes; '' for none")
    s = p.add_parser("fetch"); s.add_argument("--pmids", required=True, help="comma-separated")

    p = sub.add_parser("epmc").add_subparsers(dest="sub", required=True)
    s = p.add_parser("search"); s.add_argument("--query", required=True); s.add_argument("--max", type=int, default=20)
    s.add_argument("--since", type=int); s.add_argument("--lang", default="eng")
    s = p.add_parser("fulltext"); s.add_argument("--pmcid", required=True)

    p = sub.add_parser("ctgov").add_subparsers(dest="sub", required=True)
    s = p.add_parser("search"); s.add_argument("--cond"); s.add_argument("--term"); s.add_argument("--country")
    s.add_argument("--status", help="e.g. RECRUITING,NOT_YET_RECRUITING"); s.add_argument("--max", type=int, default=100)
    s = p.add_parser("get"); s.add_argument("--nct", required=True)

    p = sub.add_parser("civic").add_subparsers(dest="sub", required=True)
    s = p.add_parser("search"); s.add_argument("--gene", required=True); s.add_argument("--disease"); s.add_argument("--max", type=int, default=50)

    p = sub.add_parser("oncokb").add_subparsers(dest="sub", required=True)
    s = p.add_parser("mutation"); s.add_argument("--gene", required=True); s.add_argument("--alteration", required=True); s.add_argument("--tumor", default="GBM")
    s = p.add_parser("cna"); s.add_argument("--gene", required=True); s.add_argument("--type", required=True, choices=["AMPLIFICATION", "DELETION", "GAIN", "LOSS"]); s.add_argument("--tumor", default="GBM")
    s = p.add_parser("fusion"); s.add_argument("--gene-a", required=True); s.add_argument("--gene-b", required=True); s.add_argument("--tumor", default="GBM")

    p = sub.add_parser("openalex").add_subparsers(dest="sub", required=True)
    s = p.add_parser("cited-by"); s.add_argument("--doi", required=True); s.add_argument("--max", type=int, default=50); s.add_argument("--since", type=int)
    s = p.add_parser("refs"); s.add_argument("--doi", required=True)

    p = sub.add_parser("cbio").add_subparsers(dest="sub", required=True)
    s = p.add_parser("studies"); s.add_argument("--keyword", default="glioblastoma")
    s = p.add_parser("freq"); s.add_argument("--gene", required=True); s.add_argument("--study", default="gbm_tcga_pan_can_atlas_2018")

    s = sub.add_parser("verify"); s.add_argument("--cards", required=True); s.add_argument("--out", required=True)
    s.add_argument("--threshold", type=float, default=0.9)

    s = sub.add_parser("ctri"); s.add_argument("--url", required=True, help="one ctri.nic.in record URL")

    a = ap.parse_args(argv)
    try:
        if a.cmd == "pubmed":
            out(pubmed_search(a.query, a.max, a.since, a.sort, a.lang or None) if a.sub == "search" else pubmed_fetch(a.pmids.split(",")))
        elif a.cmd == "epmc":
            out(epmc_search(a.query, a.max, a.since, a.lang or None) if a.sub == "search" else epmc_fulltext(a.pmcid))
        elif a.cmd == "ctgov":
            out(ctgov_search(a.cond, a.term, a.status, a.max, a.country) if a.sub == "search" else ctgov_get(a.nct))
        elif a.cmd == "civic":
            out(civic_search(a.gene, a.disease, a.max))
        elif a.cmd == "oncokb":
            if a.sub == "mutation":
                out(oncokb("annotate/mutations/byProteinChange", {"hugoSymbol": a.gene, "alteration": a.alteration, "tumorType": a.tumor}))
            elif a.sub == "cna":
                out(oncokb("annotate/copyNumberAlterations", {"hugoSymbol": a.gene, "copyNameAlterationType": a.type, "tumorType": a.tumor}))
            else:
                out(oncokb("annotate/structuralVariants", {"hugoSymbolA": a.gene_a, "hugoSymbolB": a.gene_b,
                                                           "structuralVariantType": "FUSION", "isFunctionalFusion": "true", "tumorType": a.tumor}))
        elif a.cmd == "openalex":
            out(openalex_cited_by(a.doi, a.max, a.since) if a.sub == "cited-by" else openalex_refs(a.doi))
        elif a.cmd == "cbio":
            out(cbio_studies(a.keyword) if a.sub == "studies" else cbio_freq(a.gene, a.study))
        elif a.cmd == "verify":
            out(verify_cards(a.cards, a.out, a.threshold))
        elif a.cmd == "ctri":
            out(ctri_get(a.url))
    except (RuntimeError, KeyError, ET.ParseError) as e:
        print("error: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
