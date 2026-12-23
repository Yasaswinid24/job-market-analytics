# Power BI dashboard

## Data source

`job_market_dashboard.pbix` imports `data/job_skills_2026-08-08.csv`, an export of the PostgreSQL view `v_bi_fact`. The table is renamed to `public v_bi_fact`. If Power BI cannot find the file on your computer, change the path under **Transform data → Data source settings**.

To use the database instead, choose **Get data → PostgreSQL database**, server `localhost:5432`, database `jobmarket`, and select `public v_bi_fact`.

## Measures

The table has one row per posting *and skill* (2,425 rows for 610 postings). Counting rows would count a posting several times, so every measure counts distinct postings.

```dax
Postings = DISTINCTCOUNT('public v_bi_fact'[posting_key])

German Required % =
DIVIDE(
    CALCULATE([Postings], 'public v_bi_fact'[requires_german] = TRUE()),
    [Postings]
)

Skill Postings =
CALCULATE([Postings], KEEPFILTERS('public v_bi_fact'[skill_name] <> ""))
```

`Skill Postings` leaves out the 84 postings in which no skill was found.

## Visuals

| Visual | Fields | Check |
| --- | --- | --- |
| Card | `Postings` | 610 |
| Card | `German Required %` | 56.1% |
| Top 10 skills | `skill_name`, `Skill Postings`; Top 10 filter | Python 273 |
| German required, by job type | `employment_type`, `German Required %` | Werkstudent 62.7% |
| Job ads by role | `role_type`, `Postings` | BI Developer 109 |
| Job type buttons | `employment_type` | Werkstudent: 102 postings |

Trainee (7 postings) and part-time (17) are left out of the German chart, because percentages of so few postings are misleading.
