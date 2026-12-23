-- Blog posts that ended as an open pull request while the project's main channel has the
-- "post needs a merge" message on (main_channel_blog.py). The weekly message names them; a
-- post leaves this table once its pull request is merged or closed. Empty for every project
-- that hasn't turned the message on.
CREATE TABLE IF NOT EXISTS waiting_blog_posts (
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    run_id uuid NOT NULL,
    title text NOT NULL CHECK (length(title) BETWEEN 1 AND 300),
    summary text NOT NULL DEFAULT '' CHECK (length(summary) <= 300),
    repository text NOT NULL,
    pull_request_number integer NOT NULL CHECK (pull_request_number > 0),
    pull_request_url text NOT NULL CHECK (pull_request_url ~ '^https://'),
    preview_url text CHECK (preview_url IS NULL OR preview_url ~ '^https://'),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, run_id)
);
