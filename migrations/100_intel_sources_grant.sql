-- intel.sources_seed's run-bound grant: source checks on Tin's own servers, X search through
-- Tin's own X session and, when the run names one, the client's Slack channel
-- (intel_sources_tools.py; procedures that declare `intel_sources`).
ALTER TABLE run_tool_grants DROP CONSTRAINT run_tool_grants_provider_key_check;
ALTER TABLE run_tool_grants ADD CONSTRAINT run_tool_grants_provider_key_check
    CHECK (provider_key IN (
        'workspace.google', 'tin.studio', 'tin.services', 'tin.intel', 'tin.x',
        'tin.intel_sources'
    ));
ALTER TABLE run_tool_grants DROP CONSTRAINT run_tool_grants_connection_matches_provider_check;
ALTER TABLE run_tool_grants ADD CONSTRAINT run_tool_grants_connection_matches_provider_check
    CHECK ((provider_key IN (
        'tin.studio', 'tin.services', 'tin.intel', 'tin.x', 'tin.intel_sources'
    )) = (connection_id IS NULL));

-- A client's X List, created and seeded by intel.sources_seed through Tin's own X session
-- (intel_x_seed.py). One per client, and at most one seeding a day across Tin: `day` is the
-- UTC day it last added members, and no two seedings share one. Members are added one at a
-- time, far apart, by the intel.x_list_seed workflow; `added` is how far it got.
CREATE TABLE IF NOT EXISTS intel_x_seeds (
    id uuid PRIMARY KEY,
    project_id uuid NOT NULL UNIQUE REFERENCES projects(id) ON DELETE CASCADE,
    run_id uuid REFERENCES workflow_runs(id) ON DELETE SET NULL,
    day date NOT NULL UNIQUE,
    list_name text NOT NULL CHECK (length(list_name) BETWEEN 1 AND 25),
    list_id text CHECK (list_id ~ '^[0-9]{1,19}$'),
    user_ids text[] NOT NULL CHECK (cardinality(user_ids) BETWEEN 1 AND 119),
    added integer NOT NULL DEFAULT 0 CHECK (added >= 0),
    refused jsonb NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(refused) = 'array'),
    status text NOT NULL DEFAULT 'creating'
        CHECK (status IN ('creating', 'adding', 'done', 'stopped', 'unknown')),
    reason text CHECK (length(reason) <= 300),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
