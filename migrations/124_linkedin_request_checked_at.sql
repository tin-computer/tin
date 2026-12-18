-- When the daily read of who accepted last asked LinkedIn about each waiting request. That read
-- takes 20 a day per member; it took the 20 oldest, so while they stayed pending it asked about
-- the same 20 every day and newer requests went unread until they aged out. It now takes the
-- least recently read first, so every waiting request comes round.
ALTER TABLE linkedin_requests ADD COLUMN IF NOT EXISTS checked_at timestamptz;

-- How each of a member's reads of who accepted last went, per project: the quick read
-- (rb2b_alerts.read_recent, every four hours) and the daily read (read_accepted). ops_watch
-- tells Tin's team when a member with requests waiting hasn't had a quick read work for a day,
-- or a daily read failed, so a lapsed session or a changed LinkedIn page never goes unseen.
CREATE TABLE IF NOT EXISTS linkedin_accept_reads (
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    member text NOT NULL CHECK (length(member) BETWEEN 1 AND 200),
    quick_ok_at timestamptz,
    quick_failed_at timestamptz,
    quick_reason text CHECK (quick_reason IS NULL OR length(quick_reason) <= 60),
    daily_ok_at timestamptz,
    daily_failed_at timestamptz,
    daily_reason text CHECK (daily_reason IS NULL OR length(daily_reason) <= 60),
    PRIMARY KEY (project_id, member)
);
