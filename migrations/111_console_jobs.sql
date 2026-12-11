-- Reading and acting in webmaster consoles that have no usable API for what Tin needs
-- (console_jobs.py): Bing Webmaster Tools and ChatGPT Business Hub. An operator-run worker
-- (infra/console-worker) works in a Chrome a person signed in to once and pulls its jobs from
-- Tin, as the Search Console worker does for Request indexing.
--
-- console_sites: the sites an operator opened to a project (`tin-lite console site`). A job is
-- accepted only for one of them, so a project can't spend the signed-in account on a site it
-- wasn't given. site is a URL-prefix site for Bing (https://www.example.com/) and the
-- website's domain for a Business Hub listing (example.com).
CREATE TABLE IF NOT EXISTS console_sites (
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    source text NOT NULL CHECK (source IN ('bing', 'chatgpt')),
    site text NOT NULL CHECK (
        length(site) <= 500
        AND (site ~ '^https?://[^\s]+/$' OR site ~ '^[a-z0-9-]+(\.[a-z0-9-]+)+$')
    ),
    added_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, source, site)
);

-- One row per read or action a member asked for, written before the worker sees it (the
-- receipt). The worker claims the oldest waiting row of its source with a lease; a lease that
-- runs out puts the row back. outcome:
--   done            the console answered; a read's rows are in result
--   no_access       the signed-in account can't open the site
--   quota_exceeded  Bing's daily URL submission quota is used up; tried again tomorrow
--   failed          anything else, with a bounded reason in detail
CREATE TABLE IF NOT EXISTS console_jobs (
    id uuid PRIMARY KEY,
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    source text NOT NULL CHECK (source IN ('bing', 'chatgpt')),
    site text NOT NULL CHECK (length(site) BETWEEN 1 AND 500),
    kind text NOT NULL CHECK (kind ~ '^[a-z_]{1,40}$'),
    params jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (octet_length(params::text) <= 40000),
    requested_by text NOT NULL CHECK (length(requested_by) BETWEEN 1 AND 200),
    asked_by text NOT NULL CHECK (asked_by IN ('mcp', 'cli')),
    status text NOT NULL DEFAULT 'waiting' CHECK (status IN ('waiting', 'working', 'done')),
    not_before timestamptz NOT NULL DEFAULT now(),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    lease_until timestamptz,
    outcome text CHECK (
        outcome IS NULL OR outcome IN ('done', 'no_access', 'quota_exceeded', 'failed')
    ),
    detail text CHECK (detail IS NULL OR length(detail) <= 500),
    result jsonb CHECK (result IS NULL OR octet_length(result::text) <= 2000000),
    created_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz
);
CREATE INDEX IF NOT EXISTS console_jobs_queue
    ON console_jobs (source, not_before, created_at) WHERE status <> 'done';
CREATE INDEX IF NOT EXISTS console_jobs_project
    ON console_jobs (project_id, created_at DESC);

-- Each source's worker's last word: when it last asked for work and whether its sign-in holds.
CREATE TABLE IF NOT EXISTS console_workers (
    source text PRIMARY KEY CHECK (source IN ('bing', 'chatgpt')),
    seen_at timestamptz NOT NULL,
    signed_in boolean NOT NULL,
    account text CHECK (account IS NULL OR length(account) <= 320)
);
