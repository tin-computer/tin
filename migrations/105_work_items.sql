-- Work: a project's open work, shared by its members' agents (MCP list_work, add_work,
-- update_work) and the /work page. An item is open, doing, waiting (on someone, with a reason),
-- done (with a result) or dropped. Every change is an event, written in the same transaction,
-- that names who made it and whether through the page or an agent. `version` lets a write say
-- which version it read, so two agents never overwrite each other unnoticed.
CREATE TABLE work_items (
  id uuid PRIMARY KEY,
  project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  number integer NOT NULL CHECK (number > 0),
  title text NOT NULL CHECK (length(title) BETWEEN 1 AND 200),
  detail text NOT NULL DEFAULT '' CHECK (length(detail) <= 4000),
  stream text CHECK (length(stream) BETWEEN 1 AND 60),
  side text NOT NULL DEFAULT 'us' CHECK (side IN ('us', 'client')),
  state text NOT NULL DEFAULT 'open'
    CHECK (state IN ('open', 'doing', 'waiting', 'done', 'dropped')),
  waiting_on text CHECK (length(waiting_on) BETWEEN 1 AND 200),
  assignee_clerk_user_id text CHECK (assignee_clerk_user_id ~ '^user_[A-Za-z0-9]+$'),
  due_on date,
  result text CHECK (length(result) BETWEEN 1 AND 2000),
  result_url text CHECK (result_url ~ '^https?://' AND length(result_url) <= 2000),
  source_kind text NOT NULL DEFAULT 'person'
    CHECK (source_kind IN ('person', 'agent', 'meeting', 'slack', 'import')),
  source_ref text CHECK (length(source_ref) BETWEEN 1 AND 500),
  idempotency_key text CHECK (length(idempotency_key) BETWEEN 1 AND 200),
  version integer NOT NULL DEFAULT 1,
  created_by_clerk_user_id text NOT NULL,
  created_via text NOT NULL CHECK (created_via IN ('web', 'mcp')),
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  state_changed_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (project_id, number),
  UNIQUE (project_id, idempotency_key),
  CHECK (state <> 'waiting' OR waiting_on IS NOT NULL),
  CHECK (state <> 'done' OR result IS NOT NULL)
);

CREATE INDEX work_items_project_state_idx ON work_items (project_id, state, updated_at DESC);
CREATE INDEX work_items_assignee_idx ON work_items (assignee_clerk_user_id, state);

CREATE TABLE work_events (
  id bigserial PRIMARY KEY,
  item_id uuid NOT NULL REFERENCES work_items(id) ON DELETE CASCADE,
  project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  kind text NOT NULL CHECK (kind IN ('created', 'changed', 'note')),
  -- {"field": [before, after]} for each field the write changed.
  changes jsonb NOT NULL DEFAULT '{}'::jsonb,
  note text CHECK (length(note) BETWEEN 1 AND 2000),
  actor_clerk_user_id text NOT NULL,
  via text NOT NULL CHECK (via IN ('web', 'mcp')),
  client_id text CHECK (length(client_id) <= 200),
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX work_events_item_idx ON work_events (item_id, id);
CREATE INDEX work_events_project_idx ON work_events (project_id, created_at);

-- When a member's agent last listed their work, so the next list marks what others filed for
-- them since.
CREATE TABLE work_reads (
  clerk_user_id text PRIMARY KEY,
  read_at timestamptz NOT NULL
);
