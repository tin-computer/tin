-- When LinkedIn says a connection request was accepted, beside when Tin noticed (`settled_at`).
-- Every count of who accepted goes by this date (outreach_numbers.py), so an acceptance Tin
-- reads a week late counts in the week it happened. Null while LinkedIn hasn't given Tin a
-- date; readers then use `settled_at`.
ALTER TABLE linkedin_requests ADD COLUMN IF NOT EXISTS accepted_at timestamptz;

-- The date is already here for everyone the member's connections list named: their `connected`
-- event. A connection dated before the request isn't an answer to it.
UPDATE linkedin_requests q
SET accepted_at = GREATEST(dated.at, q.sent_at)
FROM (
    SELECT q.id, min(e.occurred_at) AS at
    FROM linkedin_requests q
    JOIN records m ON m.id = q.record_id
    JOIN records r ON r.project_id = q.project_id
     AND COALESCE(r.merged_into, r.id) = COALESCE(m.merged_into, m.id)
    JOIN record_events e ON e.record_id = r.id AND e.kind = 'connected'
     AND split_part(e.event_key, ':', 3) = q.member
    WHERE q.status = 'accepted' AND e.occurred_at >= q.sent_at - interval '1 day'
    GROUP BY q.id
) dated
WHERE dated.id = q.id AND q.accepted_at IS NULL;

-- The same date on the person's own history.
UPDATE record_events e
SET occurred_at = q.accepted_at
FROM linkedin_requests q
WHERE e.project_id = q.project_id AND e.kind = 'accepted' AND q.accepted_at IS NOT NULL
  AND e.event_key = 'linkedin:accepted:' || q.id::text;
