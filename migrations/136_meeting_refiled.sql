-- A call's file is written again when a much longer recording of it arrives after it was filed
-- (circleback.py); its tasks then get a second run, on the whole call.
ALTER TABLE circleback_meetings ADD COLUMN IF NOT EXISTS refiled_at timestamptz;
