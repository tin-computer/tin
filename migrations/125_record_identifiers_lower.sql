-- A campaign's replies are found by matching the people in the sender's LinkedIn threads to
-- People records, by profile ID or by slug. The slug match compares lower() on both sides, so
-- the primary key on (project_id, kind, value) can't serve it, and every thread a campaign read
-- scanned the project's identifiers. This index serves that match.
CREATE INDEX IF NOT EXISTS record_identifiers_lower_value
    ON record_identifiers (project_id, kind, lower(value));
