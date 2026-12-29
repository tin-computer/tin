-- A campaign's rule: the open leads its sender's daily run puts in it by itself. `rule_sources`
-- says where they came from (profile_view: viewed the sender's LinkedIn profile; site_visit:
-- visited the site themselves), `rule_fit_min` the lowest ICP fit (null: the fit Tin calls
-- good, whatever scale fit is on), `rule_daily` how many a run takes. A campaign that takes a
-- People tag has no rule.
ALTER TABLE campaigns ADD COLUMN IF NOT EXISTS rule_sources text[];
ALTER TABLE campaigns ADD COLUMN IF NOT EXISTS rule_fit_min numeric;
ALTER TABLE campaigns ADD COLUMN IF NOT EXISTS rule_daily integer;
ALTER TABLE campaigns DROP CONSTRAINT IF EXISTS campaigns_rule_check;
ALTER TABLE campaigns ADD CONSTRAINT campaigns_rule_check CHECK (
    (rule_sources IS NULL AND rule_fit_min IS NULL AND rule_daily IS NULL)
    OR (
        tag IS NULL
        AND cardinality(rule_sources) BETWEEN 1 AND 2
        AND rule_sources <@ ARRAY['profile_view', 'site_visit']
        AND rule_daily BETWEEN 1 AND 25
    )
);
