-- Everyone rated from 1 to 4 gets the fit a member gives with the same word (people_icp.BY_HAND):
-- strong 85, good 75, weak 45, not a fit 0. Nobody is rated again for the change of scale. The
-- reason, who set it and when stay, so the usual rules say when a rating is due again: a new job,
-- a note, or something new from someone rated over 90 days ago. `about` is the job they hold now,
-- as people_icp.ABOUT works it out. A fit already given on the new scale stays.
INSERT INTO record_fields (project_id, key, type, label, built_in)
SELECT DISTINCT v.project_id, 'fit_score', 'number', 'Fit', true
FROM record_values v WHERE v.field = 'icp_fit' AND v.value_number IS NOT NULL
ON CONFLICT (project_id, key) DO NOTHING;

INSERT INTO record_values (project_id, record_id, field, value_number, reason, set_by_kind,
    set_by, definition, set_at, detail)
SELECT old.project_id, old.record_id, 'fit_score',
    CASE WHEN old.value_number >= 4 THEN 85 WHEN old.value_number >= 3 THEN 75
         WHEN old.value_number >= 2 THEN 45 ELSE 0 END,
    old.reason, old.set_by_kind, old.set_by,
    regexp_replace(old.definition, ':v[0-9]+$', ':v4'), old.set_at,
    jsonb_build_object('about', md5(lower(regexp_replace(
        COALESCE(
            NULLIF(concat_ws('|',
                (SELECT value_text FROM record_values a WHERE a.record_id = old.record_id
                 AND a.field = 'position'),
                (SELECT value_text FROM record_values a WHERE a.record_id = old.record_id
                 AND a.field = 'company')), ''),
            (SELECT value_text FROM record_values a WHERE a.record_id = old.record_id
             AND a.field = 'headline'), ''),
        '[^[:alnum:]|]', '', 'g'))))
FROM record_values old
WHERE old.field = 'icp_fit' AND old.value_number IS NOT NULL
ON CONFLICT (record_id, field) DO NOTHING;
