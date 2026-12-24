-- People scoring from 0 to 99. Fit is kept in the new field `fit_score` and intent in
-- `intent_score`: the 1 to 4 ratings, hot/warm/cold and the engagement score stay where they
-- are, unread, so one is never taken for the other while two releases run side by side.

-- What a value was worked out from, such as a fit's levels with why each was picked.
ALTER TABLE record_values ADD COLUMN IF NOT EXISTS detail jsonb;

-- When Tin last worked out how much interest a person shows; NULL when something happened since.
ALTER TABLE records ADD COLUMN IF NOT EXISTS intent_at timestamptz;
CREATE INDEX IF NOT EXISTS records_intent_due ON records (project_id)
    WHERE merged_into IS NULL AND intent_at IS NULL;

-- A customer isn't a lead any more: their fit stays and their status says so.
ALTER TABLE records DROP CONSTRAINT IF EXISTS records_close_reason_check;
ALTER TABLE records ADD CONSTRAINT records_close_reason_check
    CHECK (close_reason IS NULL OR close_reason IN
           ('not_a_fit', 'dont_contact', 'lost', 'excluded_company', 'customer'));

-- People already marked a customer whose lead is still open or handed over.
UPDATE records r SET lead_status = 'closed', close_reason = 'customer', status_set_at = now(),
    status_set_by_kind = v.set_by_kind, status_set_by = v.set_by
FROM record_values v
WHERE v.record_id = r.id AND v.field = 'customer' AND v.value_text = 'yes'
  AND r.merged_into IS NULL AND r.lead_status <> 'closed';

-- What someone did under a record merged into theirs is read with their own.
CREATE INDEX IF NOT EXISTS records_merged_into ON records (merged_into)
    WHERE merged_into IS NOT NULL;
