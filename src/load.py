#!/usr/bin/env python3
"""
Load the JSON written by transform.py into the PostgreSQL star schema.

    python src/load.py --input data/clean.json

Safe to run twice on the same file: dimensions upsert, the fact table is
keyed on (posting_key, snapshot_date), and job_skills is keyed on
(job_id, skill_id). Re-running a week's file changes nothing.

Unrecognised skill strings are NOT auto-inserted into `skills`. They are
written to unmapped_skills.csv for you to triage. Auto-inserting is how
you end up with "Pytorch", "PyTorch" and "torch" as three separate bars
on the same chart.
"""

import argparse
import csv
import hashlib
import json
import os
import sys
from collections import Counter
from datetime import date

import psycopg2
import psycopg2.extras

# --------------------------------------------------------------------
# Expected input record. Everything except title/company/snapshot_date
# may be null -- real scrapes are full of holes and the loader must not
# fall over because one ad omitted a salary.
#
# {
#   "source": "stepstone",
#   "source_job_id": "9123456",
#   "title": "Werkstudent Data Analytics (m/w/d)",
#   "company_name": "Disy Informationssysteme GmbH",
#   "city": "Karlsruhe",
#   "state_region": "Baden-Wurttemberg",
#   "country": "Germany",
#   "employment_type": "Werkstudent",
#   "posting_url": "https://...",
#   "posted_date": "2026-07-28",
#   "snapshot_date": "2026-08-03",
#   "description": "...full JD text...",
#   "salary_min": 2400, "salary_max": 2900,
#   "salary_currency": "EUR", "salary_period": "month",
#   "role_type": "Data Analyst", "requires_german": true, "german_level": "B2",
#   "skills_raw": ["Python", "Power BI", "SQL"]
# }
# --------------------------------------------------------------------

def norm(s):
    return (s or "").strip()


def posting_key_for(rec):
    """Stable posting identity across weekly snapshots."""
    sid = norm(rec.get("source_job_id"))
    src = norm(rec.get("source"))
    if sid:
        return f"{src}:{sid}" if src else sid
    basis = "|".join(
        norm(rec.get(k)).lower()
        for k in ("company_name", "title", "city", "employment_type")
    )
    return "h:" + hashlib.sha256(basis.encode("utf-8")).hexdigest()[:24]


def normalize_salary(rec):
    """Return (min, max, currency, period), converting hourly/annual to monthly.

    German ads quote Werkstudent pay hourly, permanent roles annually, and
    plenty quote nothing. Mixing them on one axis is the single easiest way
    to produce a dashboard that is confidently wrong.
    """
    lo, hi = rec.get("salary_min"), rec.get("salary_max")
    if lo is None and hi is None:
        return None, None, rec.get("salary_currency") or "EUR", None
    period = (rec.get("salary_period") or "month").lower()
    factor = {"hour": 20 * 4.33, "month": 1.0, "year": 1 / 12}.get(period)
    if factor is None:
        return None, None, rec.get("salary_currency") or "EUR", None
    conv = lambda v: round(float(v) * factor, 2) if v is not None else None
    lo, hi = conv(lo), conv(hi)
    if lo is not None and hi is not None and hi < lo:
        lo, hi = hi, lo
    return lo, hi, rec.get("salary_currency") or "EUR", "month"


def read_records(path):
    with open(path, "r", encoding="utf-8") as fh:
        head = fh.read(2048)
        fh.seek(0)
        if head.lstrip().startswith("["):
            return json.load(fh)
        return [json.loads(line) for line in fh if line.strip()]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True)
    ap.add_argument("--snapshot-date", default=None,
                    help="override; otherwise taken per-record, else today")
    ap.add_argument("--unmapped-out", default="unmapped_skills.csv")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    records = read_records(args.input)
    print(f"read {len(records)} records from {args.input}")

    pg = psycopg2.connect(
        host=os.environ.get("PGHOST", "localhost"),
        port=os.environ.get("PGPORT", "5432"),
        dbname=os.environ.get("PGDATABASE", "jobmarket"),
        user=os.environ.get("PGUSER", "jobs"),
        password=os.environ.get("PGPASSWORD", ""),
    )
    cur = pg.cursor()

    # ---- load alias map once -------------------------------------
    cur.execute("SELECT alias, skill_id FROM skill_aliases")
    alias_map = dict(cur.fetchall())
    print(f"alias map: {len(alias_map)} entries")

    unmapped = Counter()
    stats = Counter()

    for rec in records:
        title = norm(rec.get("title"))
        company = norm(rec.get("company_name"))
        snap = args.snapshot_date or rec.get("snapshot_date") or date.today().isoformat()
        if not title or not company:
            stats["skipped_missing_required"] += 1
            continue

        # -- dimension: company (upsert, return id either way) ------
        cur.execute("""
            INSERT INTO companies (company_name, industry, company_size)
            VALUES (%s, %s, %s)
            ON CONFLICT (company_name) DO UPDATE
              SET industry     = COALESCE(EXCLUDED.industry, companies.industry),
                  company_size = COALESCE(EXCLUDED.company_size, companies.company_size)
            RETURNING company_id
        """, (company, rec.get("industry"), rec.get("company_size")))
        company_id = cur.fetchone()[0]

        # -- dimension: location ------------------------------------
        location_id = None
        city = norm(rec.get("city"))
        if city:
            cur.execute("""
                INSERT INTO locations (city, state_region, country)
                VALUES (%s, %s, %s)
                ON CONFLICT (city, country) DO UPDATE
                  SET state_region = COALESCE(EXCLUDED.state_region,
                                              locations.state_region)
                RETURNING location_id
            """, (city, rec.get("state_region"), rec.get("country") or "Germany"))
            location_id = cur.fetchone()[0]

        # -- fact: jobs ---------------------------------------------
        desc = rec.get("description") or ""
        lo, hi, ccy, period = normalize_salary(rec)

        cur.execute("""
            INSERT INTO jobs (
                posting_key, source_job_id, source, title, role_type,
                company_id, location_id, requires_german, german_level,
                salary_min, salary_max, salary_currency, salary_period,
                employment_type, posting_url, posted_date,
                raw_description_snippet, snapshot_date)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (posting_key, snapshot_date) DO UPDATE
              SET title           = EXCLUDED.title,
                  role_type       = EXCLUDED.role_type,
                  requires_german = EXCLUDED.requires_german,
                  german_level    = EXCLUDED.german_level,
                  salary_min      = COALESCE(EXCLUDED.salary_min, jobs.salary_min),
                  salary_max      = COALESCE(EXCLUDED.salary_max, jobs.salary_max),
                  posting_url     = COALESCE(EXCLUDED.posting_url, jobs.posting_url)
            RETURNING job_id, (xmax = 0) AS inserted
        """, (
            posting_key_for(rec), rec.get("source_job_id"), rec.get("source"),
            title, rec["role_type"],
            company_id, location_id, rec["requires_german"], rec["german_level"],
            lo, hi, ccy, period,
            rec.get("employment_type"), rec.get("posting_url"),
            rec.get("posted_date") or None,
            desc[:500] or None, snap,
        ))
        job_id, inserted = cur.fetchone()
        stats["inserted" if inserted else "updated"] += 1

        # -- bridge: job_skills -------------------------------------
        for raw in rec.get("skills_raw") or []:
            key = norm(raw).lower()
            if not key:
                continue
            skill_id = alias_map.get(key)
            if skill_id is None:
                unmapped[norm(raw)] += 1
                stats["skills_unmapped"] += 1
                continue
            cur.execute("""
                INSERT INTO job_skills (job_id, skill_id, extraction_method, confidence)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (job_id, skill_id) DO NOTHING
            """, (job_id, skill_id, rec.get("extraction_method", "keyword"),
                  rec.get("skill_confidence")))
            stats["skills_linked"] += 1

    if args.dry_run:
        pg.rollback()
        print("DRY RUN -- rolled back")
    else:
        pg.commit()

    # ---- quarantine report ---------------------------------------
    if unmapped:
        with open(args.unmapped_out, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["raw_skill", "occurrences", "suggested_canonical"])
            for raw, n in unmapped.most_common():
                w.writerow([raw, n, ""])
        print(f"\n{len(unmapped)} unmapped skill strings -> {args.unmapped_out}")
        print("  fill in suggested_canonical, then:")
        print("  INSERT INTO skill_aliases (alias, skill_id) "
              "SELECT lower(%raw%), skill_id FROM skills WHERE skill_name = %canonical%;")

    print("\n--- load summary ---")
    for k, v in sorted(stats.items()):
        print(f"  {k:<26} {v}")

    cur.close()
    pg.close()


if __name__ == "__main__":
    main()
