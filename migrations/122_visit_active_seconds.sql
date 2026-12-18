-- A visit's active time is its number (`active_seconds`, from PostHog), never words in its
-- summary. Visits kept before 2026-12-18 had it only in the words ("(2 pages, 25s active)"):
-- the number moves to the field where the field has none, then the words lose every time
-- they gave, the visit's own and their other visits' ("(16s active in all)").
UPDATE record_events
SET detail = jsonb_set(
    detail,
    '{active_seconds}',
    to_jsonb(
        COALESCE((m[1])::int, 0) * 60 + (m[2])::int
    )
)
FROM (
    SELECT id AS event_id,
           regexp_match(detail->>'summary', '\x28\d+ pages?, (?:(\d+)m )?(\d+)s active[,\x29]') AS m
    FROM record_events
    WHERE kind = 'visited' AND detail->>'summary' LIKE '%s active%'
) found
WHERE record_events.id = found.event_id
  AND found.m IS NOT NULL
  AND jsonb_typeof(record_events.detail->'active_seconds') IS DISTINCT FROM 'number';

UPDATE record_events
SET detail = jsonb_set(
    detail,
    '{summary}',
    to_jsonb(regexp_replace(
        regexp_replace(detail->>'summary', ', (?:\d+m )?\d+s active(?=[,\x29])', '', 'g'),
        ' \x28(?:\d+m )?\d+s active in (?:all|the \d+ recorded)\x29', '', 'g'
    ))
)
WHERE kind = 'visited' AND detail->>'summary' LIKE '%s active%';

UPDATE record_values
SET value_text = regexp_replace(
    regexp_replace(value_text, ', (?:\d+m )?\d+s active(?=[,\x29])', '', 'g'),
    ' \x28(?:\d+m )?\d+s active in (?:all|the \d+ recorded)\x29', '', 'g'
)
WHERE field = 'web_summary' AND value_text LIKE '%s active%';
