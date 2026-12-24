-- What people.triggers knows about each company from earlier runs: digests of the rows it has read,
-- the lines that came of them, and the page, number and address it found. A run reads and asks
-- only what is new because of this table.
CREATE TABLE people_trigger_companies (
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    -- The company's name in its LinkedIn address, or its bare name when it has no known page.
    company_key text NOT NULL,
    state jsonb NOT NULL DEFAULT '{}'::jsonb,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, company_key)
);
