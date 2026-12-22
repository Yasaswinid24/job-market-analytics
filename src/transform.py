#!/usr/bin/env python3
"""
Adapter: raw postings (fetch.py JSON or jobs.csv) -> the JSON that load.py expects.

    python src/transform.py --input data/raw.json --output data/clean.json

Keeps the Copilot repo and the analytics pipeline decoupled: Copilot keeps
writing jobs.csv for the job hunt, this converts a copy for the warehouse.

Skill extraction here is deliberately market-neutral. The Copilot's
matched_skills column is scored against one person's CV, so reusing it would make
the dashboard measure "how much does this posting resemble me" rather than
"what does the market ask for". This module reads the JD text instead.
"""

import argparse
import json
import re

import pandas as pd

# --------------------------------------------------------------------
# Canonical skill vocabulary. Key = canonical name, value = regex alternatives.
# German and English surface forms both matter; a Munich JD will say
# "Kenntnisse in maschinellem Lernen" where a Berlin one says "ML experience".
# --------------------------------------------------------------------
SKILLS = {
    # Programming
    "Python":       r"\bpython\b",
    "SQL":          r"\bsql\b",
    # Case-sensitive: "ambitionierte:r Kolleg:in" is a gender ending, not the language.
    "R":            r"(?<![\w.:*/])(?-i:R)(?=[\s,/)]|$)",
    "Java":         r"\bjava\b(?!script)",
    "C++":          r"c\+\+",
    "JavaScript":   r"\bjavascript\b|\btypescript\b",
    "Scala":        r"\bscala\b",
    # Data / BI
    "Power BI":     r"power\s?bi",
    "Tableau":      r"\btableau\b",
    "Excel":        r"\b(?-i:Excel|EXCEL)\b",      # not the verb "to excel"
    "Looker":       r"\blooker\b",
    "SAS":          r"\bSAS\b",
    "ETL":          r"\betl\b|datenpipelines?|data pipelines?",
    "Data Warehouse": r"data.?warehouse|datenbank.?modellierung|datenmodellierung",
    "Spark":        r"\bspark\b|pyspark",
    "Databricks":   r"\bdatabricks\b",
    "Airflow":      r"\bairflow\b",
    "dbt":          r"\bdbt\b",
    # Databases
    "PostgreSQL":   r"postgres(ql)?",
    "MySQL":        r"\bmysql\b",
    "NoSQL":        r"\bnosql\b|mongodb|cassandra",
    "Snowflake":    r"\bsnowflake\b",
    # ML / AI
    "Machine Learning": r"machine learning|maschinelle[mns]? lernen|\bml\b",
    "Deep Learning":    r"deep learning|neuronale netze|neural network",
    "PyTorch":      r"py.?torch",
    "TensorFlow":   r"tensor.?flow",
    "scikit-learn": r"scikit.?learn|sklearn",
    "Keras":        r"\bkeras\b",
    "Computer Vision": r"computer vision|bildverarbeitung|opencv",
    "NLP":          r"\bnlp\b|natural language processing|sprachverarbeitung",
    "LLM":          r"\bllms?\b|large language model|generative ai|\bgenai\b",
    "RAG":          r"\brag\b|retrieval.augmented",
    "LangChain":    r"lang.?chain|lang.?graph",
    "Hugging Face": r"hugging.?face|transformers library",
    "MLOps":        r"\bmlops\b|\bllmops\b",
    # Cloud / DevOps
    "AWS":          r"\baws\b|amazon web services",
    "Azure":        r"\bazure\b",
    "GCP":          r"\bgcp\b|google cloud",
    "Docker":       r"\bdocker\b",
    "Kubernetes":   r"kubernetes|\bk8s\b",
    "Git":          r"\bgit\b|github|gitlab",
    "CI/CD":        r"ci/cd|continuous integration",
    "Linux":        r"\blinux\b|\bunix\b",
    # Engineering
    "REST API":     r"rest.?apis?|restful",
    "FastAPI":      r"fast.?api",
    "Kafka":        r"\bkafka\b",
}
COMPILED = {name: re.compile(pat, re.IGNORECASE) for name, pat in SKILLS.items()}

CATEGORIES = {
    "Programming": ["Python", "SQL", "R", "Java", "C++", "JavaScript", "Scala"],
    "BI Tool":     ["Power BI", "Tableau", "Excel", "Looker", "SAS"],
    "Data Engineering": ["ETL", "Data Warehouse", "Spark", "Databricks", "Airflow", "dbt"],
    "Database":    ["PostgreSQL", "MySQL", "NoSQL", "Snowflake"],
    "Concept":     ["Machine Learning", "Deep Learning", "Computer Vision", "NLP", "LLM", "RAG", "MLOps"],
    "ML Framework": ["PyTorch", "TensorFlow", "scikit-learn", "Keras", "LangChain", "Hugging Face"],
    "Cloud":       ["AWS", "Azure", "GCP"],
    "DevOps":      ["Docker", "Kubernetes", "Git", "CI/CD", "Linux"],
    "Engineering": ["REST API", "FastAPI", "Kafka"],
}
SKILL_CATEGORY = {s: c for c, lst in CATEGORIES.items() for s in lst}

# Arbeitsagentur page furniture that survives the HTML scrape. Strip it or
# the LLM layer will happily extract "Karte anzeigen" as a requirement.
BOILERPLATE = re.compile(
    r"(Arbeitsorte Karte anzeigen|Unternehmensdarstellung:|Verstoß melden"
    r"|In diesem Dokument befinden sich aus Sicherheitsgründen keine Kontaktdaten"
    r"|Informationen zur Bewerbung Fußbereich|Stelle betreut durch)",
    re.IGNORECASE,
)

# Werkstudent/Praktikum are German contract types, not "role types".
ROLE_PATTERNS = [
    ("ML Engineer",    r"machine learning engineer|\bml engineer\b|ai engineer|mlops"),
    ("Data Scientist", r"data scientist|data science|datenwissenschaft"),
    ("Data Engineer",  r"data engineer|dateningenieur|data engineering"),
    ("BI Developer",   r"\bbi\b.{0,15}(developer|entwickler)|business intelligence|power bi"),
    ("Data Analyst",   r"data analyst|datenanalyst|data analytics|reporting"),
    ("Research",       r"wissenschaftliche[rn]? mitarbeiter|research (assistant|associate)"),
]

# --- German requirement ---------------------------------------------
# Rules are applied per bullet/sentence, because "von Vorteil" two bullets away
# usually belongs to a different skill.
SEGMENT_RE = re.compile(r"\s[-*•✓·–]\s|(?<!mind)(?<!min)[.;!?]\s|\*\*|#+")
GERMAN_RE = re.compile(r"\bdeutsch(?:(?:sprach)?kenntniss?en?)?\b|\bdeutsche[nr]?(?= (?:\w+ \w+ )?sprache)|\bgerman\b", re.IGNORECASE)
# A bare "German" may describe a company, so a language cue has to be present.
LANGUAGE_CUE_RE = re.compile(
    r"kenntnis|sprach|sprich|flie(ß|ss)|flüssig|sicher|kommuni|wort und schrift"
    r"|englis|fluent|fluency|proficien|skills|written|spoken|language"
    r"|native|\b[ABC][12]\b", re.IGNORECASE)
OPTIONAL_RE = re.compile(
    r"vorteil|\bplus\b|nice.to.have|wünschenswert|advantage|beneficial|preferred"
    r"|desirable|\basset\b|optional|bonus|appreciated"
    r"|not (required|mandatory|necessary)|nicht (erforderlich|notwendig)", re.IGNORECASE)
OPTIONAL_BEFORE_RE = re.compile(r"(idealerweise|ideally|optional|bonus for)\W+(\w+\W+)?$", re.IGNORECASE)
EITHER_RE = re.compile(
    r"(deutsch|german)\w*\W+(und/|and/)?(oder|or)\W+(\w+\W+)?englis"
    r"|englis\w*\W+(und/|and/)?(oder|or)\W+(\w+\W+)?(deutsch|german)", re.IGNORECASE)
LEVEL_RE = re.compile(r"\b([ABC][12])\b", re.IGNORECASE)

# Salary stated in the JD body -- rare, but free when present.
SALARY_RE = re.compile(
    r"(?:€|EUR)\s?([\d.]{3,9})(?:\s?(?:bis|-|–|to)\s?(?:€|EUR)?\s?([\d.]{3,9}))?"
    r"\s*(brutto)?\s*(pro monat|monatlich|per month|p\.a\.|pro jahr|jährlich|per year|/monat|/jahr)?",
    re.IGNORECASE)


def clean_description(text):
    if not isinstance(text, str):
        return ""
    text = re.sub(r"^Stellenbeschreibung\s*", "", text.strip())
    text = re.sub(r"Stellenreferenz:\s*\S+", "", text)
    parts = BOILERPLATE.split(text)
    return re.sub(r"\s+", " ", parts[0]).strip()


def extract_skills(text):
    return [name for name, rx in COMPILED.items() if rx.search(text)]


def classify_role(title, desc):
    hay = f"{title} {desc[:600]}".lower().replace("-", " ")
    for role, pat in ROLE_PATTERNS:
        if re.search(pat, hay):
            return role
    return "Other"


def detect_german(text):
    """Return (required, level). Required means the ad says so explicitly;
    "a plus" and "German or English" do not count."""
    optional_level = None
    # "Deutsch - und Englischkenntnisse" is one phrase, not two bullets.
    text = re.sub(r"(?i)\b(deutsch)\s*[-‑]\s*(?=und|oder|sowie|&)", r"\1 ", text or "")
    for seg in SEGMENT_RE.split(text):
        if not LANGUAGE_CUE_RE.search(seg):
            continue
        for m in GERMAN_RE.finditer(seg):
            after = seg[m.end():m.end() + 70]
            near = LEVEL_RE.search(re.split(r",|sowie", after)[0]) or LEVEL_RE.search(seg[max(0, m.start() - 12):m.start()])
            level = near.group(1).upper() if near else None
            if (OPTIONAL_RE.search(after.split(",")[0])
                    or OPTIONAL_BEFORE_RE.search(seg[:m.start()])
                    or EITHER_RE.search(seg)):
                optional_level = optional_level or level
                continue
            return True, level
    return False, optional_level


def extract_salary(text):
    """Best-effort salary from JD body. Returns (min, max, period) or Nones."""
    for m in SALARY_RE.finditer(text):
        raw_lo, raw_hi, _, unit = m.groups()
        try:
            lo = float(raw_lo.replace(".", ""))
        except (ValueError, AttributeError):
            continue
        if lo < 400:                      # not a salary; a count or a year
            continue
        hi = None
        if raw_hi:
            try:
                hi = float(raw_hi.replace(".", ""))
            except ValueError:
                hi = None
        unit = (unit or "").lower()
        if any(k in unit for k in ("jahr", "year", "p.a")):
            period = "year"
        elif any(k in unit for k in ("monat", "month")):
            period = "month"
        else:
            period = "year" if lo > 15000 else "month"
        return lo, hi, period
    return None, None, None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", default="jobs.csv")
    ap.add_argument("--output", default="scrape.json")
    ap.add_argument("--source", default="arbeitsagentur")
    args = ap.parse_args()

    # Accept either the Copilot's jobs.csv or fetch.py's JSON.
    # The fetcher already emits most target fields; this pass adds skills,
    # role_type, German detection and salary parsing on top.
    if args.input.lower().endswith(".json"):
        with open(args.input, encoding="utf-8") as fh:
            df = pd.DataFrame(json.load(fh))
        for src, dst in [("company_name", "company"), ("city", "location"),
                         ("state_region", "region"), ("employment_type", "job_type"),
                         ("source_job_id", "ref_number"), ("posting_url", "link"),
                         ("posted_date", "published"), ("snapshot_date", "scraped_at")]:
            if src in df.columns and dst not in df.columns:
                df[dst] = df[src]
    else:
        df = pd.read_csv(args.input)
    print(f"read {len(df)} rows from {args.input}")

    records, stats = [], {"german_req": 0, "german_opt": 0, "salary": 0, "no_skills": 0}
    for _, r in df.iterrows():
        desc = clean_description(r.get("description"))
        skills = extract_skills(desc)
        if not skills:
            stats["no_skills"] += 1
        req_de, lvl = detect_german(desc)
        stats["german_req"] += req_de
        stats["german_opt"] += bool(lvl and not req_de)
        lo, hi, period = extract_salary(desc)
        stats["salary"] += lo is not None

        snap = str(r.get("scraped_at", ""))[:10] or None
        records.append({
            "source":          args.source,
            "source_job_id":   r.get("ref_number") if pd.notna(r.get("ref_number")) else None,
            "title":           str(r.get("title", "")).strip(),
            "company_name":    str(r.get("company", "")).strip(),
            "city":            str(r.get("location", "")).split(",")[0].strip() or None,
            "state_region":    r.get("region") if pd.notna(r.get("region")) else None,
            "country":         "Germany",
            "employment_type": r.get("job_type") if pd.notna(r.get("job_type")) else None,
            "posting_url":     r.get("link") if pd.notna(r.get("link")) else None,
            "posted_date":     str(r.get("published"))[:10] if pd.notna(r.get("published")) else None,
            "snapshot_date":   snap,
            "description":     desc,
            "salary_min":      lo,
            "salary_max":      hi,
            "salary_currency": "EUR" if lo else None,
            "salary_period":   period,
            "requires_german": req_de,
            "german_level":    lvl,
            "skills_raw":      skills,
            "extraction_method": "keyword",
            "role_type":       classify_role(r.get("title", ""), desc),
        })

    with open(args.output, "w", encoding="utf-8") as fh:
        json.dump(records, fh, ensure_ascii=False, indent=1)

    n = len(records)
    print(f"wrote {n} records to {args.output}\n")
    print(f"  German required        {stats['german_req']:>4} ({stats['german_req']/n:.0%})")
    print(f"  German stated, optional{stats['german_opt']:>4}")
    print(f"  salary found in JD     {stats['salary']:>4} ({stats['salary']/n:.0%})")
    print(f"  postings with 0 skills {stats['no_skills']:>4}")

    from collections import Counter
    c = Counter(s for rec in records for s in rec["skills_raw"])
    print("\n  top extracted skills:")
    for k, v in c.most_common(12):
        print(f"    {v:>4}  {k}")
    print("\n  role types:")
    for k, v in Counter(r["role_type"] for r in records).most_common():
        print(f"    {v:>4}  {k}")


if __name__ == "__main__":
    main()