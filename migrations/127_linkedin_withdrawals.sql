-- LinkedIn sending every day of the week, up to 20 a day: 140 a week.
ALTER TABLE linkedin_sending DROP CONSTRAINT IF EXISTS linkedin_sending_weekly_cap_check;
ALTER TABLE linkedin_sending ADD CONSTRAINT linkedin_sending_weekly_cap_check
    CHECK (weekly_cap BETWEEN 1 AND 140);

-- Requests nobody answered in three weeks are withdrawn on LinkedIn (linkedin_withdrawals). A
-- withdrawn request reads `not_pending`; `withdrawn_at` says Tin withdrew it, and holds the
-- person back until LinkedIn lets the member ask them again. `withdraw_tried_at` is when Tin
-- last tried, whatever came of it.
ALTER TABLE linkedin_requests ADD COLUMN IF NOT EXISTS withdrawn_at timestamptz;
ALTER TABLE linkedin_requests ADD COLUMN IF NOT EXISTS withdraw_tried_at timestamptz;
