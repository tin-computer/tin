-- A managed client's notifications channel in Tin's own Slack workspace (tin-<client>-notifications),
-- set by an operator (`tin-lite notifications-channel`): where Tin posts that someone accepted a
-- connection request (linkedin_accepts.py), and the RB2B visitor posts too when it is set.
-- Posted through Tin's own Slack connection, the one TIN_LITE_RB2B_SLACK_PROJECT_ID names.
CREATE TABLE IF NOT EXISTS notification_channels (
    project_id uuid PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
    channel_id text NOT NULL CHECK (channel_id ~ '^[A-Z0-9]{1,32}$'),
    channel_name text NOT NULL DEFAULT '' CHECK (length(channel_name) <= 100),
    updated_at timestamptz NOT NULL DEFAULT now()
);
