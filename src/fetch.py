#!/usr/bin/env python3
"""
Download job postings from the Bundesagentur fuer Arbeit job search API.

    python src/fetch.py --inspect                # print raw field names, then exit
    python src/fetch.py --out data/raw.json      # normal run, takes a few minutes

The field names below were read from live responses. The published OpenAPI
spec still describes the retired v4 format.
"""

import argparse
import base64
import json
import re
import time
from datetime import date

import requests

SEARCH_URL = "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v6/jobs"
DETAIL_URL = "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v4/jobdetails/{}"

HEADERS = {
    "X-API-Key": "jobboerse-jobsuche",
    "User-Agent": "Mozilla/5.0 (compatible; job-market-analytics/1.0)",
    "Accept": "application/json",
}

# Per the official spec: 1=ARBEIT, 2=SELBSTAENDIGKEIT,
# 4=AUSBILDUNG/Duales Studium, 34=PRAKTIKUM/TRAINEE.
# There is no Werkstudent code, so that is read from the title.
JOB_TYPES = [(34, "Praktikum/Trainee"), (1, "Full-time")]

SEARCH_QUERIES = [
    "Machine Learning", "Data Science", "Data Analyst", "Business Intelligence",
    "Data Engineer", "Power BI", "Computer Vision", "AI Engineer",
]

session = requests.Session()
session.headers.update(HEADERS)


def _get(url, **kw):
    """GET with retry on 429. TLS verification stays ON — the old scraper's
    verify=False disabled certificate checking entirely, which is not needed
    here and silently accepts any MITM."""
    for attempt in range(4):
        r = session.get(url, timeout=20, **kw)
        if r.status_code == 429:
            time.sleep(2 ** attempt)
            continue
        return r
    return r


def search(query, angebotsart, page=1, size=50, published_since=30):
    params = {
        "was": query, "wo": "Deutschland", "page": page, "size": size,
        "angebotsart": angebotsart, "veroeffentlichtseit": published_since,
    }
    r = _get(SEARCH_URL, params=params)
    if r.status_code != 200:
        print(f"    search failed {r.status_code}")
        return []
    body = r.json()
    # v6 returns "ergebnisliste"; the published spec still documents
    # "stellenangebote". Accept either so a rename does not break the run.
    return body.get("ergebnisliste") or body.get("stellenangebote") or []


def fetch_detail(refnr):
    """Full posting via the details endpoint. 404 is normal — postings expire
    faster than they leave the search index."""
    encoded = base64.b64encode(refnr.encode()).decode()
    r = _get(DETAIL_URL.format(encoded))
    if r.status_code == 404:
        return None
    if r.status_code != 200:
        print(f"    detail {refnr} -> {r.status_code}")
        return None
    try:
        return r.json()
    except ValueError:
        return None


def employment_type(hit):
    """Werkstudent/Praktikum/Trainee all share stellenangebotsart=PRAKTIKUM_TRAINEE,
    so the title is the only way to separate them. Part-time flags help for
    the rest."""
    title = (hit.get("stellenangebotsTitel") or "").lower()
    art = hit.get("stellenangebotsart") or ""
    if "werkstudent" in title or "working student" in title:
        return "Werkstudent"
    if art == "PRAKTIKUM_TRAINEE":
        if "trainee" in title:
            return "Trainee"
        return "Praktikum"
    if art == "AUSBILDUNG":
        return "Ausbildung"
    if hit.get("arbeitszeitVollzeit"):
        return "Full-time"
    if any(hit.get(k) for k in ("arbeitszeitTeilzeitVormittag",
                                "arbeitszeitTeilzeitNachmittag",
                                "arbeitszeitTeilzeitFlexibel")):
        return "Part-time"
    return "Full-time"


def normalize(hit, detail, snapshot):
    """Map the live v6 response -> the contract load.py expects.

    Field names here come from an actual --inspect run, NOT from the published
    OpenAPI spec, which still documents the retired v4 shape (refnr, titel,
    arbeitgeber, stellenbeschreibung). The live v6 names are entirely different.
    """
    detail = detail or {}
    refnr = hit.get("referenznummer") or hit.get("refnr") or ""

    locs = hit.get("stellenlokationen") or detail.get("stellenlokationen") or []
    adr = (locs[0].get("adresse") if locs else {}) or {}

    desc = (detail.get("stellenangebotsBeschreibung")
            or detail.get("stellenbeschreibung") or "").strip()
    desc = re.sub(r"\s+", " ", desc)

    # verguetungsangabe is an enum, usually KEINE_ANGABEN. Only keep real text.
    verg = hit.get("verguetungsangabe") or detail.get("verguetungsangabe")
    if verg in ("KEINE_ANGABEN", "", None):
        verg = None

    region = adr.get("region")
    if region:
        region = region.title()          # API returns "BERLIN" in caps

    return {
        "source": "arbeitsagentur",
        "source_job_id": refnr,
        "title": (hit.get("stellenangebotsTitel")
                  or detail.get("stellenangebotsTitel")
                  or hit.get("hauptberuf") or "").strip(),
        "company_name": (hit.get("firma") or detail.get("firma") or "").strip(),
        "city": (adr.get("ort") or "").split(",")[0].strip() or None,
        "state_region": region,
        "country": "Germany",
        "employment_type": employment_type(hit),
        "posting_url": f"https://www.arbeitsagentur.de/jobsuche/jobdetail/{refnr}",
        "posted_date": (hit.get("datumErsteVeroeffentlichung") or "")[:10] or None,
        "snapshot_date": snapshot,
        "description": desc,
        "verguetungsangabe": verg,
        "homeoffice": hit.get("homeofficemoeglich"),
        "skills_raw": [],       # filled by transform.extract_skills
        "extraction_method": "keyword",
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=f"scrape_{date.today().isoformat()}.json")
    ap.add_argument("--inspect", action="store_true",
                    help="fetch one posting, print raw JSON keys, exit")
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--delay", type=float, default=0.3)
    args = ap.parse_args()

    snapshot = date.today().isoformat()

    if args.inspect:
        hits = search("Data Science", 34, size=3, published_since=args.days)
        if not hits:
            print("no results — check the API is reachable and the key header is accepted")
            return
        print("SEARCH RESULT KEYS:", sorted(hits[0].keys()), "\n")
        print(json.dumps(hits[0], ensure_ascii=False, indent=2)[:1200], "\n")
        d = fetch_detail(hits[0].get("referenznummer") or hits[0].get("refnr"))
        if d:
            print("DETAIL KEYS:", sorted(d.keys()), "\n")
            desc = (d.get("stellenangebotsBeschreibung")
                    or d.get("stellenbeschreibung") or "")
            print(f"description length: {len(desc)} chars")
            print(desc[:600])
        else:
            print("detail fetch returned nothing (404 is normal for expired postings)")
        return

    # ---- collect ---------------------------------------------------
    seen, hits = set(), []
    for angebotsart, label in JOB_TYPES:
        print(f"\n-- {label} --")
        for q in SEARCH_QUERIES:
            found = search(q, angebotsart, published_since=args.days)
            new = 0
            for h in found:
                ref = h.get("referenznummer") or h.get("refnr")
                if ref and ref not in seen:
                    seen.add(ref)
                    h["_employment_type"] = label
                    hits.append(h)
                    new += 1
            print(f"  {q:<24} {len(found):>3} found, {new:>3} new")
            time.sleep(args.delay)

    print(f"\n{len(hits)} unique postings; fetching details...")

    records, missing = [], 0
    for i, h in enumerate(hits, 1):
        ref = h.get("referenznummer") or h.get("refnr")
        detail = fetch_detail(ref) if ref else None
        rec = normalize(h, detail, snapshot)
        if len(rec["description"]) < 400:
            missing += 1
        records.append(rec)
        if i % 25 == 0:
            print(f"  {i}/{len(hits)}")
        time.sleep(args.delay)

    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(records, fh, ensure_ascii=False, indent=1)

    n = len(records) or 1
    print(f"\nwrote {len(records)} records to {args.out}")
    print(f"  thin/missing descriptions: {missing} ({missing/n:.0%})")
    if records:
        print(f"  median description length: "
              f"{sorted(len(r['description']) for r in records)[len(records)//2]} chars")
    print(f"\nnext:  python src/transform.py --input {args.out} --output data/clean.json")


if __name__ == "__main__":
    main()