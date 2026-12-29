-- A campaign's rule can also take who reacted to the sender's LinkedIn posts (post_reaction).
ALTER TABLE campaigns DROP CONSTRAINT IF EXISTS campaigns_rule_check;
ALTER TABLE campaigns ADD CONSTRAINT campaigns_rule_check CHECK (
    (rule_sources IS NULL AND rule_fit_min IS NULL AND rule_daily IS NULL)
    OR (
        tag IS NULL
        AND cardinality(rule_sources) BETWEEN 1 AND 3
        AND rule_sources <@ ARRAY['profile_view', 'post_reaction', 'site_visit']
        AND rule_daily BETWEEN 1 AND 25
    )
);
