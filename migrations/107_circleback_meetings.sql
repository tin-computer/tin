-- Circleback posts each meeting a team's automation matches to a project's own webhook URL
-- (circleback.py). The URL's token finds the project; Tin keeps only its hash, so the URL is
-- shown once when it is made. Circleback signs each request with the webhook step's secret
-- (HMAC-SHA256 of the body); once that secret is stored, unsigned requests are refused.
CREATE TABLE IF NOT EXISTS circleback_hooks (
    project_id uuid PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
    token_hash text NOT NULL UNIQUE CHECK (length(token_hash) = 64),
    secret_ciphertext bytea,
    -- The member the meeting files are committed as: they set it up.
    created_by text NOT NULL CHECK (length(created_by) BETWEEN 1 AND 200),
    created_at timestamptz NOT NULL DEFAULT now(),
    last_received_at timestamptz
);

-- Every meeting Circleback posted. One call recorded by several members arrives once per
-- recorder; the first is filed and the rest point at it (duplicate_of). The payload, with its
-- transcript, is kept only until the meeting is filed in the project's files.
CREATE TABLE IF NOT EXISTS circleback_meetings (
    id uuid PRIMARY KEY,
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    meeting_id text NOT NULL CHECK (length(meeting_id) BETWEEN 1 AND 200),
    ical_uid text CHECK (length(ical_uid) <= 1000),
    name text NOT NULL CHECK (length(name) <= 500),
    started_at timestamptz NOT NULL,
    duration_seconds integer NOT NULL DEFAULT 0 CHECK (duration_seconds >= 0),
    payload jsonb CHECK (payload IS NULL OR jsonb_typeof(payload) = 'object'),
    received_at timestamptz NOT NULL DEFAULT now(),
    duplicate_of uuid REFERENCES circleback_meetings(id) ON DELETE SET NULL,
    folder text CHECK (length(folder) <= 40),
    path text CHECK (length(path) <= 512),
    filed_at timestamptz,
    attempts integer NOT NULL DEFAULT 0,
    -- Why the file couldn't be written, Tin's own words; the sweep tries again.
    file_error text CHECK (length(file_error) <= 500),
    UNIQUE (project_id, meeting_id)
);
CREATE INDEX IF NOT EXISTS circleback_meetings_started
    ON circleback_meetings (project_id, started_at);
CREATE INDEX IF NOT EXISTS circleback_meetings_waiting
    ON circleback_meetings (received_at) WHERE filed_at IS NULL AND duplicate_of IS NULL;
