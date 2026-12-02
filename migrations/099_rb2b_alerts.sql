-- Visitor alerts that say one action (rb2b_alerts.py). An operator sets them per project on its
-- RB2B hook (`tin-lite rb2b-alerts`); every column unset keeps today's posts without requests.
-- - alert_member: the member (Clerk user) whose LinkedIn sends a connection request to each
--   strong or good fit Tin posts, through their own queue, caps and consent.
-- - alert_member_name: their first name, as the posts say it ("sent from Jake").
-- - alert_slack_user_id: their Slack user in Tin's workspace, mentioned when someone accepts.
-- - alert_pages: the path prefixes that make a visit worth a post. A good fit, or a company-only
--   visit, posts only when a page of the visit starts with one; NULL lets every page count.
ALTER TABLE rb2b_hooks
    ADD COLUMN IF NOT EXISTS alert_member text
        CHECK (alert_member IS NULL OR length(alert_member) BETWEEN 1 AND 200),
    ADD COLUMN IF NOT EXISTS alert_member_name text NOT NULL DEFAULT ''
        CHECK (length(alert_member_name) <= 60),
    ADD COLUMN IF NOT EXISTS alert_slack_user_id text
        CHECK (alert_slack_user_id IS NULL OR alert_slack_user_id ~ '^[UW][A-Z0-9]{1,31}$'),
    ADD COLUMN IF NOT EXISTS alert_pages text[]
        CHECK (alert_pages IS NULL OR cardinality(alert_pages) <= 50);

-- One row per person Tin posted about in a project, so nobody is posted twice: the post that
-- named them, the request it asked (if any) and what the later posts read about them (name,
-- links, title, company, what they did and when). The request is followed until it goes out
-- (the post is edited to say so) and until it is accepted (a new post).
CREATE TABLE IF NOT EXISTS rb2b_alerts (
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    record_id uuid NOT NULL,
    post_key text NOT NULL CHECK (length(post_key) BETWEEN 1 AND 100),
    member text CHECK (member IS NULL OR length(member) BETWEEN 1 AND 200),
    request_id uuid REFERENCES linkedin_requests(id) ON DELETE SET NULL,
    person jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(person) = 'object'),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, record_id)
);
CREATE INDEX IF NOT EXISTS rb2b_alerts_request ON rb2b_alerts (request_id)
    WHERE request_id IS NOT NULL;

-- A 👋 post's parts, so it can be drawn again with the requests that have gone out since, and
-- the people it already says were sent a request.
ALTER TABLE rb2b_slack_posts
    ADD COLUMN IF NOT EXISTS alert jsonb CHECK (alert IS NULL OR jsonb_typeof(alert) = 'object'),
    ADD COLUMN IF NOT EXISTS alert_shown uuid[] NOT NULL DEFAULT '{}';
