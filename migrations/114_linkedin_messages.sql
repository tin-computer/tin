-- LinkedIn messages a member asked Tin to send to their own connections
-- (social.linkedin_messages): one row per person a run names, in the order named, and what
-- became of the message. Pacing is per member across projects, like connection requests. The
-- message's words stay on the run's input; a row keeps the digest that says which words it was.
CREATE TABLE IF NOT EXISTS linkedin_messages (
    id uuid PRIMARY KEY,
    project_id uuid NOT NULL REFERENCES projects(id),
    run_id uuid NOT NULL REFERENCES workflow_runs(id),
    -- The member whose LinkedIn sends.
    member text NOT NULL CHECK (length(member) BETWEEN 1 AND 200),
    position integer NOT NULL CHECK (position BETWEEN 0 AND 999),
    -- The person as the run named them: a profile ID (ACo…) or a public profile slug.
    profile text NOT NULL CHECK (length(profile) BETWEEN 1 AND 100),
    -- Their profile ID once LinkedIn showed it, and the first name it showed.
    target text CHECK (target IS NULL OR target ~ '^ACo[A-Za-z0-9_-]{20,80}$'),
    first_name text CHECK (first_name IS NULL OR length(first_name) <= 100),
    digest text NOT NULL CHECK (digest ~ '^[0-9a-f]{64}$'),
    status text NOT NULL DEFAULT 'queued' CHECK (status IN (
        'queued', 'sending', 'sent', 'uncertain', 'not_connected', 'unknown_person', 'no_name',
        'refused', 'limit', 'not_sent', 'repeat', 'lapsed')),
    -- Turns taken: each has its own receipt, so one that never reached LinkedIn can go again.
    tries integer NOT NULL DEFAULT 0 CHECK (tries BETWEEN 0 AND 1000),
    attempted_at timestamptz,
    sent_at timestamptz,
    settled_at timestamptz,
    -- LinkedIn's thread with the person (2-…) and the message it created, when it said.
    thread text CHECK (thread IS NULL OR length(thread) <= 260),
    message_urn text CHECK (message_urn IS NULL OR length(message_urn) <= 460),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (run_id, position)
);
CREATE INDEX IF NOT EXISTS linkedin_messages_member_attempts
    ON linkedin_messages (member, attempted_at) WHERE attempted_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS linkedin_messages_person
    ON linkedin_messages (project_id, member, digest, lower(profile));
