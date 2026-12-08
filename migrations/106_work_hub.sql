-- Work's hub: the client-work pages inside Tin (team overview, a client's overview, a stream's
-- tracker). Tracker files (structure and content) are the team project's files under
-- client-work/. What people and agents set on the pages is stored here and wins over the files:
-- the circles (work_marks, newest per key), each client's streams and their owners
-- (work_streams), and the tasks (work_items without a stream).

-- A Tin project shown on the hub as a client: its slug in the page addresses and the folder of
-- its tracker files, the name and logo the pages show, and its place in the list.
CREATE TABLE work_clients (
  project_id uuid PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
  slug text NOT NULL UNIQUE CHECK (slug ~ '^[a-z0-9-]{1,60}$' AND slug NOT IN ('templates', 'growth-stack', 'system')),
  name text NOT NULL CHECK (length(name) BETWEEN 1 AND 80),
  -- A file under client-work/logos/ in the team project's files.
  logo text CHECK (logo ~ '^[a-z0-9-]{1,60}\.(svg|png|jpg|webp)$'),
  position integer NOT NULL DEFAULT 0,
  since date,
  created_at timestamptz NOT NULL DEFAULT now()
);

-- A client's streams (Onboarding, AEO/SEO, ...), each with its owner. A stream's state is a
-- circle like any other: the mark "_state" when someone set it, else what its steps add up to.
CREATE TABLE work_streams (
  project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  stream text NOT NULL CHECK (stream ~ '^[a-z0-9-]{1,60}$'),
  name text NOT NULL CHECK (length(name) BETWEEN 1 AND 60),
  assignee_clerk_user_id text CHECK (assignee_clerk_user_id ~ '^user_[A-Za-z0-9]+$'),
  position integer NOT NULL DEFAULT 0,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (project_id, stream)
);

-- Every click on a circle, kept as history; the newest per (project, stream, key) wins over the
-- file. Keys follow the tracker files: "<page>", "<page>:<section>", "r:<page>:<row>",
-- "s:<page>:<row>:<stage>", "i:<page>:<item>", "x:<row>" (crossed out) and "_state" (the
-- stream's own circle).
CREATE TABLE work_marks (
  id bigserial PRIMARY KEY,
  project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  stream text NOT NULL CHECK (stream ~ '^[a-z0-9-]{1,60}$'),
  key text NOT NULL CHECK (key ~ '^[A-Za-z0-9:._-]{1,120}$'),
  status text NOT NULL CHECK (status IN ('none', 'yellow', 'red', 'green', 'closed')),
  actor_clerk_user_id text NOT NULL,
  via text NOT NULL CHECK (via IN ('web', 'mcp')),
  created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE INDEX work_marks_newest_idx ON work_marks (project_id, stream, key, id DESC);

-- Tasks keep the day of the meeting they came from (or the day they were added), and a task
-- can be set from its circle (done, waiting, closed) without a result, a waiting_on or a note;
-- agents still give them (the MCP tools ask for them).
ALTER TABLE work_items ADD COLUMN meeting_on date;

DO $$
DECLARE name text;
BEGIN
  FOR name IN
    SELECT conname FROM pg_constraint
    WHERE conrelid = 'work_items'::regclass AND contype = 'c'
      AND (pg_get_constraintdef(oid) LIKE '%result IS NOT NULL%'
           OR pg_get_constraintdef(oid) LIKE '%waiting_on IS NOT NULL%')
  LOOP
    EXECUTE format('ALTER TABLE work_items DROP CONSTRAINT %I', name);
  END LOOP;
END $$;
