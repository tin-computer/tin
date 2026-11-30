-- A managed client's daily brief can post through the client's own Slack connection instead of
-- the host project's (Tin's workspace), for a client whose channel is in its own workspace.
-- Set by an operator with `tin-lite intel-channel ... --client-slack`.
ALTER TABLE intel_projects ADD COLUMN IF NOT EXISTS slack_via_client boolean NOT NULL DEFAULT false;
