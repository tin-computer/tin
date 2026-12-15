-- Growth Channel Reports (growth.channel_report): a founder leaves their site and email on
-- tin.computer, Tin compares them with four competitors on every growth channel and emails
-- them a private page, or a short polite no when they aren't a B2B company. One row per request
-- the site posted. The page reads `report` by `slug`; the slug ends in random characters, so a
-- link can't be guessed from a company's name.
CREATE TABLE IF NOT EXISTS growth_reports (
    id uuid PRIMARY KEY,
    -- The team project the run belongs to (TIN_LITE_WORK_TEAM_PROJECT_ID).
    project_id uuid NOT NULL REFERENCES projects(id),
    run_id uuid REFERENCES workflow_runs(id),
    email text NOT NULL CHECK (length(email) BETWEEN 3 AND 254),
    domain text NOT NULL CHECK (length(domain) BETWEEN 3 AND 253),
    -- What the visitor typed, the page and form they used, and the ad or link they came from.
    typed text CHECK (typed IS NULL OR length(typed) <= 300),
    surface text CHECK (surface IS NULL OR length(surface) <= 80),
    page text CHECK (page IS NULL OR length(page) <= 300),
    attribution jsonb NOT NULL DEFAULT '{}'::jsonb,
    -- waiting: the run hasn't started; working: it has; sent: the report went out; declined:
    -- the no went out; skipped: nothing is sent (a repeat, a limit, a site Tin can't read);
    -- held: built but not sent (no verified sender); failed: the run failed.
    status text NOT NULL DEFAULT 'waiting' CHECK (status IN (
        'waiting', 'working', 'sent', 'declined', 'skipped', 'held', 'failed')),
    reason text CHECK (reason IS NULL OR length(reason) <= 500),
    start_attempts integer NOT NULL DEFAULT 0 CHECK (start_attempts BETWEEN 0 AND 100),
    slug text UNIQUE CHECK (slug IS NULL OR slug ~ '^[a-z0-9-]{3,80}-[a-z0-9]{12}$'),
    company text CHECK (company IS NULL OR length(company) <= 120),
    -- The page's data, as tin-web's Report type reads it.
    report jsonb,
    sent_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS growth_reports_email ON growth_reports (email, created_at DESC);
CREATE INDEX IF NOT EXISTS growth_reports_domain ON growth_reports (domain, created_at DESC);
CREATE INDEX IF NOT EXISTS growth_reports_waiting ON growth_reports (created_at)
    WHERE status = 'waiting';

-- The five companies' logos, read from their sites and served with the page, so a report
-- never depends on another site staying up. Raster images only: an SVG can carry script, and
-- these are served from Tin's own origin.
CREATE TABLE IF NOT EXISTS growth_report_logos (
    report_id uuid NOT NULL REFERENCES growth_reports(id) ON DELETE CASCADE,
    position integer NOT NULL CHECK (position BETWEEN 0 AND 4),
    content_type text NOT NULL CHECK (content_type IN (
        'image/png', 'image/jpeg', 'image/gif', 'image/webp', 'image/x-icon')),
    body bytea NOT NULL CHECK (octet_length(body) BETWEEN 1 AND 300000),
    PRIMARY KEY (report_id, position)
);
