-- A procedure's run-bound grant for public X search through Tin's own X connection
-- (x_search_tools.py; procedures that declare `x_search`).
ALTER TABLE run_tool_grants DROP CONSTRAINT run_tool_grants_provider_key_check;
ALTER TABLE run_tool_grants ADD CONSTRAINT run_tool_grants_provider_key_check
    CHECK (provider_key IN ('workspace.google', 'tin.studio', 'tin.services', 'tin.intel', 'tin.x'));
ALTER TABLE run_tool_grants DROP CONSTRAINT run_tool_grants_connection_matches_provider_check;
ALTER TABLE run_tool_grants ADD CONSTRAINT run_tool_grants_connection_matches_provider_check
    CHECK ((provider_key IN ('tin.studio', 'tin.services', 'tin.intel', 'tin.x')) = (connection_id IS NULL));
