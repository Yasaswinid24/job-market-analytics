# Power BI dashboard

## Connect

**Get data → PostgreSQL database**, server `localhost:5432`, database `jobmarket`, mode **Import**. Select `public v_bi_fact`.

Without a database, import `data/job_skills_2026-08-08.csv` instead and rename the table to `public v_bi_fact`.

## Measures

The table has one row per posting *and skill* (2,425 rows for 610 postings). Counting rows would count a posting several times, so every measure counts distinct postings.

```dax
Postings = DISTINCTCOUNT('public v_bi_fact'[posting_key])

German Required % =
DIVIDE(
    CALCULATE([Postings], 'public v_bi_fact'[requires_german] = TRUE()),
    [Postings]
)

Skill Share % =
DIVIDE(
    [Postings],
    CALCULATE([Postings], REMOVEFILTERS('public v_bi_fact'[skill_name], 'public v_bi_fact'[skill_category]))
)
```

Format both percentages as **Percentage** with one decimal.

## Visuals

| Visual | Fields | Check |
| --- | --- | --- |
| Card | `Postings` | 610 |
| Card | `German Required %` | 56.1% |
| Bar chart: top skills | Y `skill_name`, X `Skill Share %`; filter: Top 10 by `Postings`, not blank | Python 44.8% |
| Bar chart: German by job type | Y `employment_type`, X `German Required %` | Werkstudent 62.7% |
| Matrix: skills by role | Rows `skill_name`, columns `role_type`, values `Postings` | |
| Slicers | `employment_type`, `role_type` | |

If a number does not match, check that the measure uses `DISTINCTCOUNT`.
