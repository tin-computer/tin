-- Which agents each person has connected to Tin's MCP server: one row per (Clerk user, client
-- name), written at the first `initialize`. Analytics marks that session `first_connection`, so
-- the team hears about a new connection once and not every time an agent comes back.
CREATE TABLE mcp_connections (
  clerk_user_id text NOT NULL CHECK (length(clerk_user_id) BETWEEN 1 AND 200),
  client_name text NOT NULL CHECK (length(client_name) BETWEEN 1 AND 100),
  first_connected_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (clerk_user_id, client_name)
);
