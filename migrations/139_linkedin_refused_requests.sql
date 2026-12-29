-- LinkedIn refusing one request is about that person, most often one the member withdrew a
-- request to lately, not about the account. `refusal` is what LinkedIn answered (its status and
-- error code; the full answer is on the send's receipt). `ask_again_at` is when the person can be
-- asked once more; none after a second refusal.
ALTER TABLE linkedin_requests ADD COLUMN IF NOT EXISTS refusal text
    CHECK (refusal IS NULL OR length(refusal) BETWEEN 1 AND 120);
ALTER TABLE linkedin_requests ADD COLUMN IF NOT EXISTS ask_again_at timestamptz;

-- Requests refused before this come back too, and their leads return to the campaign they left.
UPDATE linkedin_requests SET ask_again_at = settled_at + interval '22 days'
WHERE status = 'refused' AND ask_again_at IS NULL AND settled_at IS NOT NULL;

UPDATE campaign_enrollments e SET ended_at = NULL, end_reason = NULL
FROM (
    SELECT DISTINCT ON (x.project_id, x.record_id) x.id
    FROM campaign_enrollments x
    JOIN records r ON r.id = x.record_id AND r.merged_into IS NULL AND r.lead_status = 'open'
    JOIN linkedin_request_batches b ON b.campaign_id = x.campaign_id
    JOIN linkedin_requests q ON q.batch_id = b.id AND q.record_id = x.record_id
    WHERE x.end_reason = 'undeliverable' AND q.status = 'refused'
      AND q.ask_again_at IS NOT NULL
      AND NOT EXISTS (SELECT 1 FROM campaign_enrollments o
                      WHERE o.project_id = x.project_id AND o.record_id = x.record_id
                        AND o.id <> x.id AND o.enrolled_at > x.enrolled_at)
      AND NOT EXISTS (SELECT 1 FROM campaign_enrollments o
                      WHERE o.project_id = x.project_id AND o.record_id = x.record_id
                        AND o.ended_at IS NULL)
    ORDER BY x.project_id, x.record_id, x.enrolled_at DESC
) back
WHERE e.id = back.id;
