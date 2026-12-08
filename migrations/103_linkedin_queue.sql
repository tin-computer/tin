-- LinkedIn's posting queue: approved posts the project's posting slots post one at a time, in
-- order, one per slot. Queueing a post is its approval: the approval it names freezes the
-- text, images, first comment and account. The slot that posts it, or a member taking it out,
-- deletes the row. It replaces the single post up next (082), whose row becomes the head of
-- the queue.
CREATE TABLE linkedin_queue (
  project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  position bigint NOT NULL,
  approval_id uuid NOT NULL,
  draft_path text NOT NULL CHECK (length(draft_path) BETWEEN 1 AND 512),
  post_id text NOT NULL CHECK (post_id ~ '^p([1-9]|1[0-2])$'),
  fingerprint text NOT NULL CHECK (fingerprint ~ '^[0-9a-f]{64}$'),
  queued_by_clerk_user_id text NOT NULL,
  queued_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (project_id, position),
  UNIQUE (project_id, draft_path, post_id)
);

INSERT INTO linkedin_queue (
  project_id, position, approval_id, draft_path, post_id, fingerprint, queued_by_clerk_user_id,
  queued_at
)
SELECT project_id, 1, approval_id, draft_path, post_id, fingerprint, picked_by_clerk_user_id,
  picked_at
FROM linkedin_up_next;

DROP TABLE linkedin_up_next;
