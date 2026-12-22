-- ============================================================
-- Job Market Analytics Pipeline — Star Schema (PostgreSQL)
-- Target: PostgreSQL 14+
--
-- Three choices that matter for real scraped data:
--   1. (posting_key, snapshot_date) unique  -> idempotent re-loads
--   2. skill_aliases                        -> "Pytorch"/"torch" -> "PyTorch"
--   3. job_skills.extraction_method         -> provenance for the LLM layer
-- ============================================================

DROP TABLE IF EXISTS job_skills   CASCADE;
DROP TABLE IF EXISTS skill_aliases CASCADE;
DROP TABLE IF EXISTS jobs         CASCADE;
DROP TABLE IF EXISTS skills       CASCADE;
DROP TABLE IF EXISTS locations    CASCADE;
DROP TABLE IF EXISTS companies    CASCADE;

-- ---------------------------------------------------------
-- DIMENSION: companies
-- ---------------------------------------------------------
CREATE TABLE companies (
    company_id      INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    company_name    TEXT NOT NULL UNIQUE,
    industry        TEXT,
    company_size    TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------
-- DIMENSION: locations
-- ---------------------------------------------------------
CREATE TABLE locations (
    location_id     INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    city            TEXT NOT NULL,
    state_region    TEXT,
    country         TEXT NOT NULL DEFAULT 'Germany',
    UNIQUE (city, country)
);

-- ---------------------------------------------------------
-- DIMENSION: skills  (canonical vocabulary only)
-- ---------------------------------------------------------
CREATE TABLE skills (
    skill_id        INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    skill_name      TEXT NOT NULL UNIQUE,
    skill_category  TEXT
);

-- ---------------------------------------------------------
-- DIMENSION HELPER: skill_aliases
-- Every raw string the scraper/LLM ever produces gets mapped here.
-- Unmapped strings are quarantined by the loader rather than silently
-- creating a new skill row -- that is what keeps the top-skills chart honest.
-- ---------------------------------------------------------
CREATE TABLE skill_aliases (
    alias           TEXT PRIMARY KEY,          -- stored lowercased by the loader
    skill_id        INTEGER NOT NULL REFERENCES skills(skill_id) ON DELETE CASCADE
);

CREATE INDEX idx_skill_aliases_skill ON skill_aliases(skill_id);

-- ---------------------------------------------------------
-- FACT: jobs  (grain = one posting, as observed on one snapshot_date)
--
-- posting_key is the stable identity of a posting across weeks:
--   - the board's own ID/URL when available
--   - otherwise a hash of company|title|city|employment_type (loader-computed)
-- snapshot_date is deliberately part of the grain -- that is what makes
-- the window functions in the trend query meaningful.
-- ---------------------------------------------------------
CREATE TABLE jobs (
    job_id                  INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    posting_key             TEXT NOT NULL,
    source_job_id           TEXT,
    source                  TEXT,                     -- 'stepstone', 'indeed', 'linkedin', ...
    title                   TEXT NOT NULL,
    role_type               TEXT,
    company_id              INTEGER NOT NULL REFERENCES companies(company_id),
    location_id             INTEGER REFERENCES locations(location_id),
    requires_german         BOOLEAN NOT NULL DEFAULT FALSE,
    german_level            TEXT,
    salary_min              NUMERIC(10,2),            -- NUMERIC, not REAL: ROUND(x, n) needs it
    salary_max              NUMERIC(10,2),
    salary_currency         TEXT DEFAULT 'EUR',
    salary_period           TEXT,                     -- 'year' | 'month' | 'hour'  (real ads mix these)
    employment_type         TEXT,
    posting_url             TEXT,
    posted_date             DATE,                     -- as stated by the board, if given
    raw_description_snippet TEXT,
    snapshot_date           DATE NOT NULL,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT now(),

    CONSTRAINT uq_jobs_posting_snapshot UNIQUE (posting_key, snapshot_date),
    CONSTRAINT ck_jobs_salary_order CHECK (
        salary_min IS NULL OR salary_max IS NULL OR salary_max >= salary_min
    )
);

CREATE INDEX idx_jobs_company     ON jobs(company_id);
CREATE INDEX idx_jobs_location    ON jobs(location_id);
CREATE INDEX idx_jobs_snapshot    ON jobs(snapshot_date);
CREATE INDEX idx_jobs_posting_key ON jobs(posting_key);
CREATE INDEX idx_jobs_role_type   ON jobs(role_type);

-- ---------------------------------------------------------
-- BRIDGE: job_skills
-- extraction_method records HOW the skill was attributed, so the
-- rule-based baseline and the LLM layer can be compared instead of
-- quietly overwriting each other.
-- ---------------------------------------------------------
CREATE TABLE job_skills (
    job_id            INTEGER NOT NULL REFERENCES jobs(job_id) ON DELETE CASCADE,
    skill_id          INTEGER NOT NULL REFERENCES skills(skill_id) ON DELETE CASCADE,
    extraction_method TEXT NOT NULL DEFAULT 'keyword',   -- 'keyword' | 'llm' | 'manual'
    confidence        NUMERIC(3,2),                      -- 0.00-1.00, NULL for keyword matches
    PRIMARY KEY (job_id, skill_id)
);

CREATE INDEX idx_jobskills_skill ON job_skills(skill_id);

-- ============================================================
-- VIEWS -- these are what Power BI should point at, not raw tables.
-- ============================================================

-- The most recent scrape. "What does the market want right now."
CREATE OR REPLACE VIEW v_latest_snapshot AS
SELECT * FROM jobs
WHERE snapshot_date = (SELECT MAX(snapshot_date) FROM jobs);

-- One row per distinct posting, with its observed lifespan.
-- weeks_live is a genuinely interesting signal: postings that stay open
-- for many weeks are usually hard-to-fill roles.
CREATE OR REPLACE VIEW v_postings AS
SELECT DISTINCT ON (posting_key)
    job_id, posting_key, source_job_id, source, title, role_type,
    company_id, location_id, requires_german, german_level,
    salary_min, salary_max, salary_currency, salary_period,
    employment_type, posting_url, raw_description_snippet,
    MIN(snapshot_date) OVER (PARTITION BY posting_key) AS first_seen,
    MAX(snapshot_date) OVER (PARTITION BY posting_key) AS last_seen,
    COUNT(*)           OVER (PARTITION BY posting_key) AS times_observed
FROM jobs
ORDER BY posting_key, snapshot_date DESC;

-- Flat, denormalized table for Power BI Import mode. One row per
-- posting-snapshot-skill. Star schema stays intact underneath; this
-- just spares you rebuilding the joins in Power Query.
CREATE OR REPLACE VIEW v_bi_fact AS
SELECT
    j.job_id,
    j.posting_key,
    j.snapshot_date,
    j.title,
    j.role_type,
    j.employment_type,
    j.requires_german,
    j.german_level,
    j.salary_min,
    j.salary_max,
    j.salary_period,
    c.company_name,
    c.industry,
    c.company_size,
    l.city,
    l.state_region,
    l.country,
    s.skill_name,
    s.skill_category,
    js.extraction_method
FROM jobs j
JOIN companies c        ON c.company_id  = j.company_id
LEFT JOIN locations l   ON l.location_id = j.location_id
LEFT JOIN job_skills js ON js.job_id     = j.job_id
LEFT JOIN skills s      ON s.skill_id    = js.skill_id;
