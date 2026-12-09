-- A client project's running log, as rows. Agents add lines with log_work and read the recent
-- ones with read_log; marking a task done adds its line. Tin renders the project's root log.md
-- from these rows and is its only writer, so two agents logging at once never overwrite each
-- other and no one sends the whole file back to add one line (work_log.py).
CREATE TABLE work_logs (
  project_id uuid PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
  -- What log.md says above its first day (its title and how to read it), kept as it was.
  header text NOT NULL DEFAULT '' CHECK (length(header) <= 4000),
  -- The log.md revision the rows were imported from, when the project had one.
  imported_from text,
  created_at timestamptz NOT NULL DEFAULT now(),
  -- When the rows last changed, and when log.md last showed them.
  changed_at timestamptz NOT NULL DEFAULT now(),
  rendered_at timestamptz
);

CREATE TABLE work_log_entries (
  id bigserial PRIMARY KEY,
  project_id uuid NOT NULL REFERENCES work_logs(project_id) ON DELETE CASCADE,
  -- The day it shows under, in the project's timezone.
  day date NOT NULL,
  -- "Ege's agent", "Emre". NULL for an imported line that named no one: text is then the
  -- line exactly as it was.
  author text CHECK (length(author) BETWEEN 1 AND 80),
  author_clerk_user_id text,
  text text NOT NULL CHECK (length(text) BETWEEN 1 AND 4000),
  -- web and mcp: a member through the page or their agent; tin: Tin itself (a filed meeting).
  via text NOT NULL CHECK (via IN ('web', 'mcp', 'tin', 'import')),
  client_id text CHECK (length(client_id) <= 200),
  -- What wrote it when that may be retried ("work-event:<id>", "circleback:<id>"), so a retry
  -- never logs twice.
  source text CHECK (length(source) <= 200),
  created_at timestamptz NOT NULL DEFAULT now(),
  edited_at timestamptz,
  removed_at timestamptz,
  UNIQUE (project_id, source)
);

CREATE INDEX work_log_entries_project_idx ON work_log_entries (project_id, day DESC, id DESC);
