-- ============================================================
-- Job Market Analytics Pipeline — Analytical Queries (PostgreSQL)
-- Three choices, all forced by real scraped data:
--
--  (a) requires_german is BOOLEAN now, so SUM() no longer applies.
--      COUNT(*) FILTER (WHERE ...) is the Postgres idiom.
--  (b) The same posting recurs across weekly snapshots once you scrape
--      for real. Any "% of postings" figure must therefore be explicit
--      about whether its denominator is postings or posting-snapshots.
--      Q1 below counts distinct postings in the latest snapshot.
--  (c) ROUND(double precision, int) does not exist in Postgres. Salary
--      columns are NUMERIC in 01_schema.sql for exactly this
--      reason; AVG() over integers already returns NUMERIC.
-- ============================================================


-- ------------------------------------------------------------
-- Q1: Most in-demand skills, current snapshot
-- Denominator = distinct postings in the latest scrape.
-- ------------------------------------------------------------
WITH latest AS (
    SELECT job_id FROM jobs
    WHERE snapshot_date = (SELECT MAX(snapshot_date) FROM jobs)
),
total AS (SELECT COUNT(*)::numeric AS n FROM latest)
SELECT
    s.skill_name,
    s.skill_category,
    COUNT(*) AS times_requested,
    ROUND(100.0 * COUNT(*) / (SELECT n FROM total), 1) AS pct_of_postings
FROM latest lt
JOIN job_skills js ON js.job_id = lt.job_id
JOIN skills s      ON s.skill_id = js.skill_id
GROUP BY s.skill_id, s.skill_name, s.skill_category
ORDER BY times_requested DESC
LIMIT 15;


-- ------------------------------------------------------------
-- Q2: Top 5 skills per role type
-- The original returned every skill for every role, which is a lot of
-- rows to eyeball. RANK() in a subquery trims it to the useful part.
-- ------------------------------------------------------------
SELECT role_type, skill_name, times_requested
FROM (
    SELECT
        j.role_type,
        s.skill_name,
        COUNT(*) AS times_requested,
        RANK() OVER (PARTITION BY j.role_type ORDER BY COUNT(*) DESC) AS rnk
    FROM jobs j
    JOIN job_skills js ON js.job_id = j.job_id
    JOIN skills s      ON s.skill_id = js.skill_id
    GROUP BY j.role_type, s.skill_name
) ranked
WHERE rnk <= 5
ORDER BY role_type, times_requested DESC;


-- ------------------------------------------------------------
-- Q3: German-language requirement by company
-- BOOLEAN + FILTER. Counts distinct postings, not posting-snapshots,
-- so a company that leaves one ad open for eight weeks is not
-- double-counted eight times.
-- ------------------------------------------------------------
SELECT
    c.company_name,
    COUNT(DISTINCT j.posting_key) AS total_postings,
    COUNT(DISTINCT j.posting_key) FILTER (WHERE j.requires_german)
        AS postings_requiring_german,
    ROUND(
        100.0 * COUNT(DISTINCT j.posting_key) FILTER (WHERE j.requires_german)
        / NULLIF(COUNT(DISTINCT j.posting_key), 0), 1
    ) AS pct_requiring_german
FROM jobs j
JOIN companies c ON c.company_id = j.company_id
GROUP BY c.company_id, c.company_name
HAVING COUNT(DISTINCT j.posting_key) >= 3     -- suppress noisy 1-posting companies
ORDER BY pct_requiring_german DESC;


-- ------------------------------------------------------------
-- Q4: Salary bands by city
-- PERCENTILE_CONT gives a median, which survives outliers far better
-- than AVG on the handful of German ads that actually disclose pay.
-- disclosure_rate is reported alongside so the chart cannot be read
-- as more authoritative than its sample size deserves.
-- ------------------------------------------------------------
SELECT
    l.city,
    COUNT(DISTINCT j.posting_key) AS total_postings,
    COUNT(DISTINCT j.posting_key) FILTER (WHERE j.salary_min IS NOT NULL)
        AS postings_with_salary,
    ROUND(
        100.0 * COUNT(DISTINCT j.posting_key) FILTER (WHERE j.salary_min IS NOT NULL)
        / NULLIF(COUNT(DISTINCT j.posting_key), 0), 1
    ) AS disclosure_rate_pct,
    ROUND(PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY j.salary_min)::numeric, 0)
        AS median_salary_min,
    ROUND(PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY j.salary_max)::numeric, 0)
        AS median_salary_max,
    MIN(j.salary_min) AS lowest_min,
    MAX(j.salary_max) AS highest_max
FROM jobs j
JOIN locations l ON l.location_id = j.location_id
GROUP BY l.city
HAVING COUNT(DISTINCT j.posting_key) FILTER (WHERE j.salary_min IS NOT NULL) >= 3
ORDER BY median_salary_min DESC NULLS LAST;


-- ------------------------------------------------------------
-- Q5: Average listed skill requirements per role type
-- ------------------------------------------------------------
SELECT
    role_type,
    ROUND(AVG(skill_count), 1) AS avg_skills_required,
    COUNT(*) AS n_postings
FROM (
    SELECT
        j.job_id,
        j.role_type,
        COUNT(js.skill_id) AS skill_count
    FROM jobs j
    LEFT JOIN job_skills js ON js.job_id = j.job_id
    GROUP BY j.job_id, j.role_type
) sub
GROUP BY role_type
ORDER BY avg_skills_required DESC;


-- ------------------------------------------------------------
-- Q6: Skill demand trend over time (WINDOW FUNCTIONS)
-- Reported as a share of that week's postings, not a raw count --
-- otherwise the line just tracks how many postings you happened to
-- scrape that week, which is a property of your scraper, not the market.
-- ------------------------------------------------------------
WITH weekly_totals AS (
    SELECT snapshot_date, COUNT(*)::numeric AS postings
    FROM jobs
    GROUP BY snapshot_date
),
weekly_skill_counts AS (
    SELECT
        j.snapshot_date,
        s.skill_name,
        COUNT(*)::numeric AS mentions
    FROM jobs j
    JOIN job_skills js ON js.job_id = j.job_id
    JOIN skills s      ON s.skill_id = js.skill_id
    WHERE s.skill_name IN ('Power BI', 'AWS', 'SQL')
    GROUP BY j.snapshot_date, s.skill_name
)
SELECT
    w.snapshot_date,
    w.skill_name,
    w.mentions::int,
    ROUND(100.0 * w.mentions / t.postings, 1) AS pct_of_week_postings,
    ROUND(AVG(100.0 * w.mentions / t.postings) OVER (
        PARTITION BY w.skill_name
        ORDER BY w.snapshot_date
        ROWS BETWEEN 2 PRECEDING AND CURRENT ROW
    ), 1) AS rolling_3wk_avg_pct,
    ROUND(
        100.0 * w.mentions / t.postings
        - LAG(100.0 * w.mentions / t.postings) OVER (
            PARTITION BY w.skill_name ORDER BY w.snapshot_date
        ), 1
    ) AS change_vs_prev_week_pp
FROM weekly_skill_counts w
JOIN weekly_totals t ON t.snapshot_date = w.snapshot_date
ORDER BY w.skill_name, w.snapshot_date;


-- ------------------------------------------------------------
-- Q7: Rank companies by breadth of distinct skills demanded
-- ------------------------------------------------------------
SELECT
    company_name,
    distinct_skills_required,
    postings,
    RANK()        OVER (ORDER BY distinct_skills_required DESC) AS breadth_rank,
    DENSE_RANK()  OVER (ORDER BY distinct_skills_required DESC) AS breadth_dense_rank
FROM (
    SELECT
        c.company_name,
        COUNT(DISTINCT js.skill_id)   AS distinct_skills_required,
        COUNT(DISTINCT j.posting_key) AS postings
    FROM jobs j
    JOIN companies c   ON c.company_id = j.company_id
    JOIN job_skills js ON js.job_id    = j.job_id
    GROUP BY c.company_id, c.company_name
) sub
ORDER BY breadth_rank;


-- ------------------------------------------------------------
-- Q8: Posting longevity — which roles stay open longest.
-- Only possible because snapshot_date is part of the fact grain.
-- ------------------------------------------------------------
SELECT
    j.role_type,
    COUNT(DISTINCT j.posting_key) AS postings,
    ROUND(AVG(obs.weeks_observed), 1) AS avg_weeks_open,
    MAX(obs.weeks_observed) AS max_weeks_open
FROM (
    SELECT posting_key, COUNT(DISTINCT snapshot_date) AS weeks_observed
    FROM jobs GROUP BY posting_key
) obs
JOIN jobs j ON j.posting_key = obs.posting_key
GROUP BY j.role_type
ORDER BY avg_weeks_open DESC;
