-- A person's PostHog ids, so Tin can read their later visits without RB2B naming them again.
-- Kept apart from the timeline: a distinct id can be an address the product gave PostHog, and
-- event details are read by the rater. `read_at` is when Tin last read their visits; the daily
-- refresh takes the longest unread first.
CREATE TABLE IF NOT EXISTS record_posthog (
    record_id uuid PRIMARY KEY REFERENCES records(id) ON DELETE CASCADE,
    project_id uuid NOT NULL REFERENCES projects(id),
    person_ids text[] NOT NULL DEFAULT '{}' CHECK (cardinality(person_ids) <= 20),
    distinct_ids text[] NOT NULL DEFAULT '{}' CHECK (cardinality(distinct_ids) <= 20),
    read_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS record_posthog_due ON record_posthog (project_id, read_at);

-- A visit's event is found by its PostHog session, so the same session is never kept twice.
CREATE INDEX IF NOT EXISTS record_events_session ON record_events (project_id, (detail->>'session_id'))
    WHERE kind = 'visited' AND detail ? 'session_id';
