-- A batch queued by a LinkedIn campaign (outreach.linkedin_campaign): the campaign (its saved
-- workflow, or the run for a one-off run) and the People tag it asked, as the tag read when the
-- batch was queued, so the campaign's numbers don't move when a CRM sync retags someone.
ALTER TABLE linkedin_request_batches ADD COLUMN IF NOT EXISTS campaign_id uuid;
ALTER TABLE linkedin_request_batches ADD COLUMN IF NOT EXISTS tag text
    CHECK (tag IS NULL OR length(tag) BETWEEN 1 AND 60);
ALTER TABLE linkedin_request_batches DROP CONSTRAINT IF EXISTS linkedin_request_batches_campaign;
ALTER TABLE linkedin_request_batches ADD CONSTRAINT linkedin_request_batches_campaign
    CHECK ((campaign_id IS NULL) = (tag IS NULL));
CREATE INDEX IF NOT EXISTS linkedin_request_batches_campaign_idx
    ON linkedin_request_batches (campaign_id) WHERE campaign_id IS NOT NULL;
