-- LinkedIn analytics: each connected account's own numbers, read daily by
-- social.linkedin_results. A page's come from its organization statistics, a profile's from the
-- member's analytics across all their posts. `day` rows hold one day each; `week` rows hold a
-- Monday-to-Sunday total, because reach, unique impressions and page views count people once
-- per span and can't be summed from days. Each read replaces a row's numbers: LinkedIn fills
-- in the latest two days late.
CREATE TABLE IF NOT EXISTS linkedin_account_stats (
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    account_urn text NOT NULL CHECK (length(account_urn) BETWEEN 1 AND 200),
    period text NOT NULL CHECK (period IN ('day', 'week')),
    starts_on date NOT NULL,
    metrics jsonb NOT NULL CHECK (jsonb_typeof(metrics) = 'object'),
    read_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, account_urn, period, starts_on)
);

-- LinkedIn's count of a member's profile views over the last 90 days, as each run of
-- social.linkedin_profile_viewers read it with their saved session: one row per member and day.
CREATE TABLE IF NOT EXISTS linkedin_profile_views (
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    member text NOT NULL CHECK (length(member) BETWEEN 1 AND 200),
    day date NOT NULL,
    views integer NOT NULL CHECK (views >= 0),
    PRIMARY KEY (project_id, member, day)
);

-- The counts earlier viewer runs already read, from their first read's receipt.
INSERT INTO linkedin_profile_views (project_id, member, day, views)
SELECT DISTINCT ON (runs.project_id, member, day)
       runs.project_id,
       COALESCE(NULLIF(runs.input->>'account', ''), runs.started_by_clerk_user_id) AS member,
       receipts.updated_at::date AS day,
       (receipts.result->>'total_views')::integer
FROM effect_receipts AS receipts
JOIN workflow_runs AS runs ON receipts.execution_key = runs.id::text || ':viewers:read:0'
WHERE runs.executor = 'social.linkedin_profile_viewers'
  AND receipts.status = 'completed'
  AND receipts.result->>'total_views' ~ '^[0-9]{1,9}$'
  AND COALESCE(NULLIF(runs.input->>'account', ''), runs.started_by_clerk_user_id) IS NOT NULL
ORDER BY runs.project_id, member, day, receipts.updated_at DESC
ON CONFLICT DO NOTHING;
