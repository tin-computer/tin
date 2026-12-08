-- social.linkedin_inbox: conversations and messages from members' LinkedIn inboxes.
-- - linkedin_inbox_conversations: one row per conversation per member on a project, carrying
--   participants, unread state, latest activity time and when its messages were last synced.
-- - linkedin_inbox_messages: individual messages inside each conversation, deduplicated by
--   LinkedIn's event ID.
CREATE TABLE IF NOT EXISTS linkedin_inbox_conversations (
    project_id uuid NOT NULL REFERENCES projects(id),
    member text NOT NULL,
    conversation_id text NOT NULL,
    url text NOT NULL,
    title text,
    group_chat boolean NOT NULL DEFAULT false,
    unread_count integer NOT NULL DEFAULT 0,
    read boolean NOT NULL DEFAULT true,
    muted boolean NOT NULL DEFAULT false,
    participants jsonb NOT NULL DEFAULT '[]'::jsonb,
    last_activity_at timestamptz NOT NULL,
    messages_read_at timestamptz,
    messages_since timestamptz,
    last_run_id uuid,
    first_seen_at timestamptz NOT NULL DEFAULT now(),
    last_seen_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, member, conversation_id)
);

CREATE INDEX IF NOT EXISTS linkedin_inbox_conversations_activity
    ON linkedin_inbox_conversations (project_id, member, last_activity_at DESC);

CREATE TABLE IF NOT EXISTS linkedin_inbox_messages (
    project_id uuid NOT NULL,
    member text NOT NULL,
    conversation_id text NOT NULL,
    message_id text NOT NULL,
    created_at timestamptz NOT NULL,
    direction text NOT NULL,
    sender jsonb,
    subject text,
    body text NOT NULL,
    subtype text,
    attachments jsonb NOT NULL DEFAULT '[]'::jsonb,
    first_seen_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, member, conversation_id, message_id),
    FOREIGN KEY (project_id, member, conversation_id)
        REFERENCES linkedin_inbox_conversations (project_id, member, conversation_id)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS linkedin_inbox_messages_created
    ON linkedin_inbox_messages (project_id, member, created_at DESC);
