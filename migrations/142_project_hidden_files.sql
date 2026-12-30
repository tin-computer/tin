-- Files whose older versions only the Tin team reads (hidden_files.py, `tin-lite hidden-files`).
-- `path_pattern` is a project path, a folder ending in "/", or a glob whose * crosses folders.
-- No `before` hides matching files at every version; a date hides only the versions last changed
-- before it, so the file as it is now stays readable. A file is hidden when any row hides it.
CREATE TABLE IF NOT EXISTS project_hidden_files (
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    path_pattern text NOT NULL CHECK (length(path_pattern) BETWEEN 1 AND 512),
    before timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, path_pattern)
);
