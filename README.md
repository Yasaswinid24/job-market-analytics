# Job Market Analytics

Which skills do German employers ask for in data and AI jobs, and how often do they require German? Job ads are long, unstructured text in two languages, so I turned them into a PostgreSQL database that can answer this.

**Stack:** Python, PostgreSQL (star schema), SQL, Power BI, pytest

## Dashboard

![Power BI dashboard with the top 10 skills, German requirement by job type and job ads by role](powerbi/dashboard.jpg)

Built in Power BI: [powerbi/job_market_dashboard.pbix](powerbi/job_market_dashboard.pbix)

## Results

610 postings from 360 companies, downloaded on 8 August 2026.

| Skill | Postings | Share |
| --- | --- | --- |
| Python | 273 | 44.8% |
| SQL | 221 | 36.2% |
| Power BI | 199 | 32.6% |
| Machine Learning | 156 | 25.6% |
| ETL | 114 | 18.7% |

German is explicitly required in 342 of the 610 postings (56%). For Werkstudent roles it is 63% of 102 postings.

**Read these as shares of this sample, not of the whole market.** The postings were found by searching for terms such as "Machine Learning" and "Power BI", which raises the share of those skills.

## How it works

```
Job search API -> fetch.py -> transform.py -> load.py -> PostgreSQL -> CSV export -> Power BI
```

- **`src/fetch.py`** downloads postings from the Bundesagentur für Arbeit job search.
- **`src/transform.py`** finds skills, role type and German requirement with keyword rules. No LLM is used.
- **`src/load.py`** loads the database. Loading the same file twice updates rows and creates no duplicates.

## Data model

```mermaid
erDiagram
    companies ||--o{ jobs : posts
    locations ||--o{ jobs : "is in"
    jobs ||--o{ job_skills : asks
    skills ||--o{ job_skills : "asked in"
```

`jobs` is the fact table, with one row per posting and download date. `job_skills` is a bridge table, because one job needs many skills and one skill appears in many jobs. The dashboard uses a CSV export of the view `v_bi_fact`; Power BI can also connect to the view directly.

`sql/queries.sql` holds eight analysis queries, including window functions.

## Run it

You need Python 3.10+ and Docker. In PowerShell:

```powershell
pip install -r requirements.txt
$env:PGPASSWORD = "choose-a-password"
docker compose up -d
python src/fetch.py --out data/raw.json
python src/transform.py --input data/raw.json --output data/clean.json
python src/load.py --input data/clean.json
python -m pytest
```

`sql/01_schema.sql` drops and recreates the tables, so do not run it on a database you want to keep.

`data/job_skills_2026-08-08.csv` is the finished dataset. Full ad texts are not included because they belong to the employers. For the dashboard, see [powerbi/README.md](powerbi/README.md).

## What I learned about the rules

- The first German rule found 164 postings. It missed "Deutsch- und Englischkenntnisse", the most common wording. The new rule finds 342 and gave the right required/not required answer for 78 of 80 randomly chosen ads that mention German.
- The pattern for R also matched gender endings such as "ambitionierte:r Kolleg:in". It is now case-sensitive, with a test.

## Limits

- One download date, so no trends over time yet.
- Only 1 of 610 postings had a salary the rules could read, so there is no salary analysis.
- 224 postings have the role type "Other". Some are unrelated jobs that the search returned.
- Only the German rule was checked on a sample. Skill detection was not measured.
