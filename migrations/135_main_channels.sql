-- A managed client's main channel in Tin's own Slack workspace (tin-<client>), who is tagged
-- there, and which of Tin's messages post in it. Every message is off until an operator
-- names it (`tin-lite main-channel`), so nothing changes for a project when this lands.
-- `posts_since` is when the messages were last chosen: what happened before isn't posted.
CREATE TABLE IF NOT EXISTS main_channels (
    project_id uuid PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
    channel_id text NOT NULL CHECK (channel_id ~ '^[A-Z0-9]{1,32}$'),
    channel_name text NOT NULL DEFAULT '' CHECK (length(channel_name) <= 100),
    tag_slack_user text CHECK (tag_slack_user IS NULL OR tag_slack_user ~ '^[UW][A-Z0-9]{1,31}$'),
    posts text[] NOT NULL DEFAULT '{}'
        CHECK (posts <@ ARRAY['new_lead', 'asked']::text[]),
    posts_since timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
