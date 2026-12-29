-- Each teammate's Slack user in Tin's own workspace, so a message about someone who came
-- through their LinkedIn tags them (`tin-lite slack-user`). One row per person: the same in
-- every project. The visitor alerts' senders carry over.
CREATE TABLE IF NOT EXISTS member_slack_users (
    member text PRIMARY KEY CHECK (length(member) BETWEEN 1 AND 200),
    slack_user text NOT NULL CHECK (slack_user ~ '^[UW][A-Z0-9]{1,31}$'),
    updated_at timestamptz NOT NULL DEFAULT now()
);
INSERT INTO member_slack_users (member, slack_user)
SELECT DISTINCT ON (alert_member) alert_member, alert_slack_user_id FROM rb2b_hooks
WHERE alert_member IS NOT NULL AND alert_slack_user_id ~ '^[UW][A-Z0-9]{1,31}$'
ORDER BY alert_member, created_at DESC
ON CONFLICT (member) DO NOTHING;
