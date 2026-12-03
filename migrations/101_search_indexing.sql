-- Asking Google to index a page (search_indexing.py). Search Console's Request indexing button
-- has no API, so an operator-run worker clicks it in a browser signed in to the operator's
-- Google account and pulls its work from Tin.
--
-- search_indexing_properties: the Search Console properties an operator opened to a project
-- (`tin-lite search-indexing property`). Only URLs inside one of them can be requested.
CREATE TABLE IF NOT EXISTS search_indexing_properties (
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    property text NOT NULL CHECK (
        length(property) <= 500
        AND (property ~ '^sc-domain:[a-z0-9.-]+$' OR property ~ '^https?://[^\s]+/$')
    ),
    added_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, property)
);

-- One row per URL a member asked for, written before the worker sees it (the receipt). The
-- worker claims the oldest waiting row with a lease; a lease that runs out puts the row back.
-- outcome is what Search Console answered, or why Tin did not ask:
--   requested          the page is in Google's crawl queue
--   already_indexed    on Google already and no recrawl was asked for, so nothing was sent
--   quota_exceeded     the property's daily requests are used up; asked again tomorrow
--   not_indexable      the live test says Google can't index the page (reason in detail)
--   no_access          the signed-in account can't open the property
--   failed             anything else, with a bounded reason in detail
CREATE TABLE IF NOT EXISTS search_indexing_requests (
    id uuid PRIMARY KEY,
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    url text NOT NULL CHECK (url ~ '^https?://' AND length(url) <= 2000),
    property text NOT NULL CHECK (length(property) BETWEEN 1 AND 520),
    recrawl boolean NOT NULL DEFAULT false,
    requested_by text NOT NULL CHECK (length(requested_by) BETWEEN 1 AND 200),
    source text NOT NULL CHECK (source IN ('mcp', 'cli')),
    status text NOT NULL DEFAULT 'waiting' CHECK (status IN ('waiting', 'working', 'done')),
    not_before timestamptz NOT NULL DEFAULT now(),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    lease_until timestamptz,
    outcome text CHECK (
        outcome IS NULL OR outcome IN (
            'requested', 'already_indexed', 'quota_exceeded', 'not_indexable', 'no_access',
            'failed'
        )
    ),
    verdict text CHECK (verdict IS NULL OR length(verdict) <= 300),
    detail text CHECK (detail IS NULL OR length(detail) <= 500),
    created_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz
);
CREATE INDEX IF NOT EXISTS search_indexing_requests_queue
    ON search_indexing_requests (not_before, created_at) WHERE status <> 'done';
CREATE INDEX IF NOT EXISTS search_indexing_requests_url
    ON search_indexing_requests (project_id, url, created_at DESC);

-- The worker's last word: when it last asked for work and whether its Google sign-in holds.
CREATE TABLE IF NOT EXISTS search_indexing_worker (
    id boolean PRIMARY KEY DEFAULT true CHECK (id),
    seen_at timestamptz NOT NULL,
    signed_in boolean NOT NULL,
    account text CHECK (account IS NULL OR length(account) <= 320)
);
