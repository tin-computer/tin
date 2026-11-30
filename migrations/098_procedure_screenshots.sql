-- Screenshots an agent took of its finished work, shown in the Slack note about it
-- (blog_announce.py). Slack shows an image only from a public address, so each is served
-- at an unguessable token; rows older than 60 days are deleted when new ones are kept.
CREATE TABLE IF NOT EXISTS procedure_screenshots (
    token text PRIMARY KEY CHECK (token ~ '^[A-Za-z0-9_-]{43}$'),
    run_id uuid NOT NULL REFERENCES workflow_runs(id) ON DELETE CASCADE,
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    position integer NOT NULL CHECK (position BETWEEN 0 AND 31),
    name text NOT NULL CHECK (name ~ '^[a-z0-9][a-z0-9-]{0,48}\.png$'),
    png bytea NOT NULL CHECK (octet_length(png) BETWEEN 8 AND 5000000),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (run_id, name)
);
CREATE INDEX IF NOT EXISTS procedure_screenshots_created_idx ON procedure_screenshots (created_at);
