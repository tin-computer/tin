-- Tin asks Google to index a daily blog post it merged (blog_indexing.py), as its own source
-- beside a member over MCP and an operator on the CLI.
ALTER TABLE search_indexing_requests
    DROP CONSTRAINT IF EXISTS search_indexing_requests_source_check;
ALTER TABLE search_indexing_requests
    ADD CONSTRAINT search_indexing_requests_source_check
    CHECK (source IN ('mcp', 'cli', 'blog'));
