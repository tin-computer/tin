-- One daily post in a managed client's notifications channel (notifications_daily.py): every day
-- at 9:00 in the project's time zone, the connection requests sent, who replied, who accepted,
-- who visited the site and which blog posts went live since the last one. Off by default; an
-- operator turns it on (`tin-lite notifications-channel <project> <channel> --daily-post on`).
-- While it is on, the post per accepted request, the evening visitor digest and the note about
-- a merged blog post stop for that project: the daily post carries them.
ALTER TABLE notification_channels
    ADD COLUMN IF NOT EXISTS daily_post boolean NOT NULL DEFAULT false;

-- What the next daily post lists that no other table holds with a time: a blog post that went
-- live, with its page and Tin's LinkedIn draft for it. Written when the post is merged, read by
-- the daily post whose window holds created_at.
CREATE TABLE IF NOT EXISTS daily_post_items (
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    item_key text NOT NULL CHECK (length(item_key) BETWEEN 1 AND 100),
    kind text NOT NULL CHECK (kind IN ('blog')),
    title text NOT NULL CHECK (length(title) BETWEEN 1 AND 300),
    url text CHECK (url IS NULL OR (url ~ '^https://' AND length(url) <= 2000)),
    draft_url text CHECK (draft_url IS NULL OR (draft_url ~ '^https://' AND length(draft_url) <= 2000)),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, item_key)
);

CREATE INDEX IF NOT EXISTS daily_post_items_window
    ON daily_post_items (project_id, created_at);
