-- What the ops alerts know (ops_watch.py, ops_issues.py, docs/ops-alerts.md): one row per
-- problem from the first time a check sees it until it passes, with the one Slack message that
-- tells the team about it. Problems used to be posted again each day they lasted.
CREATE TABLE ops_issues (
  number bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  -- "<check>:<subject>", without a day, and the check function that reports it.
  key text NOT NULL CHECK (length(key) BETWEEN 1 AND 200),
  source text NOT NULL,
  title text NOT NULL,
  detail text NOT NULL,
  fix text NOT NULL DEFAULT '',
  clients text[] NOT NULL DEFAULT '{}',
  -- post: its own Slack message as soon as it is seen. digest: a line in the morning digest.
  level text NOT NULL DEFAULT 'post' CHECK (level IN ('post', 'digest')),
  urgent boolean NOT NULL DEFAULT false,
  -- Something that happened once, not a state that lasts: it is never called fixed.
  event boolean NOT NULL DEFAULT false,
  -- watching: seen, but not yet for as long as its check asks before anyone is told.
  state text NOT NULL CHECK (state IN ('watching', 'open', 'resolved')),
  resolution text CHECK (resolution IN ('fixed', 'quiet')),
  first_seen_at timestamptz NOT NULL,
  -- When it last became open; null while it never was.
  opened_at timestamptz,
  last_seen_at timestamptz NOT NULL,
  resolved_at timestamptz,
  openings integer NOT NULL DEFAULT 0,
  -- Passes in a row in which its check ran and didn't see it.
  clean_sweeps integer NOT NULL DEFAULT 0,
  snoozed_until timestamptz,
  snooze_reason text CHECK (length(snooze_reason) <= 300),
  channel_id text,
  message_ts text,
  posted_at timestamptz,
  -- What the message says now, so it is edited only when that changes.
  shown_sha256 text,
  shown_at timestamptz,
  CHECK ((state = 'resolved') = (resolved_at IS NOT NULL AND resolution IS NOT NULL))
);
CREATE UNIQUE INDEX ops_issues_live ON ops_issues (key) WHERE state <> 'resolved';
CREATE INDEX ops_issues_recent ON ops_issues (key, resolved_at DESC);

-- The watcher's own pulse, which /healthz/ops answers from in any process.
CREATE TABLE ops_watch_state (
  id boolean PRIMARY KEY DEFAULT true CHECK (id),
  swept_at timestamptz,
  slack_failing_since timestamptz,
  digest_day date
);
INSERT INTO ops_watch_state (id) VALUES (true);
