-- Sending for campaigns made in Campaigns (outreach.campaigns): a campaign's messages, who Tin
-- left out of every campaign, and what happened to each sender's sending.

-- A campaign's message is a row of the run that sent it, like a message a member asked for,
-- plus the enrollment and step it belongs to and the words that went: the lead's pane shows
-- them, and each person's are their own.
ALTER TABLE linkedin_messages
    ADD COLUMN IF NOT EXISTS campaign_id uuid REFERENCES campaigns(id),
    ADD COLUMN IF NOT EXISTS enrollment_id uuid
        REFERENCES campaign_enrollments(id) ON DELETE CASCADE,
    -- Which message of the enrollment this is, from 1: the sequence's message steps in order,
    -- whatever version they were saved in.
    ADD COLUMN IF NOT EXISTS step integer CHECK (step IS NULL OR step BETWEEN 1 AND 10),
    ADD COLUMN IF NOT EXISTS step_kind text
        CHECK (step_kind IS NULL OR step_kind IN ('message_after_accept', 'follow_up')),
    ADD COLUMN IF NOT EXISTS body text CHECK (body IS NULL OR length(body) <= 2000);
ALTER TABLE linkedin_messages DROP CONSTRAINT IF EXISTS linkedin_messages_campaign_step;
ALTER TABLE linkedin_messages ADD CONSTRAINT linkedin_messages_campaign_step
    CHECK ((enrollment_id IS NULL) = (step IS NULL) AND (enrollment_id IS NULL) = (body IS NULL)
           AND (enrollment_id IS NULL) = (campaign_id IS NULL));
-- A lead gets each message of their campaign once: one that went, may have gone or is on its
-- way holds the step.
CREATE UNIQUE INDEX IF NOT EXISTS linkedin_messages_enrollment_step
    ON linkedin_messages (enrollment_id, step)
    WHERE enrollment_id IS NOT NULL AND status IN ('queued', 'sending', 'sent', 'uncertain');
CREATE INDEX IF NOT EXISTS linkedin_messages_enrollment
    ON linkedin_messages (enrollment_id) WHERE enrollment_id IS NOT NULL;

-- Whether Tin adapts each message's saved words to the person before it goes.
ALTER TABLE campaigns ADD COLUMN IF NOT EXISTS personalize boolean NOT NULL DEFAULT true;

-- An enrollment also ends when LinkedIn won't take the lead's next step (not found, refused).
ALTER TABLE campaign_enrollments DROP CONSTRAINT IF EXISTS campaign_enrollments_end_reason_check;
ALTER TABLE campaign_enrollments ADD CONSTRAINT campaign_enrollments_end_reason_check
    CHECK (end_reason IS NULL OR end_reason IN (
        'replied', 'moved', 'closed', 'handed_over', 'removed_by_member', 'campaign_deleted',
        'merged', 'undeliverable'));

-- A lead Tin looked at for a sender's campaigns and left out, so the next run doesn't ask
-- again until the sender's campaigns change (`campaigns_digest`) or the lead does something.
CREATE TABLE IF NOT EXISTS campaign_passes (
    project_id uuid NOT NULL REFERENCES projects(id),
    record_id uuid NOT NULL,
    sender text NOT NULL CHECK (length(sender) BETWEEN 1 AND 200),
    campaigns_digest text NOT NULL CHECK (campaigns_digest ~ '^[0-9a-f]{16,64}$'),
    reason text NOT NULL DEFAULT '' CHECK (length(reason) <= 500),
    decided_at timestamptz NOT NULL DEFAULT now(),
    run_id uuid,
    PRIMARY KEY (record_id, sender),
    FOREIGN KEY (project_id, record_id) REFERENCES records (project_id, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS campaign_passes_project ON campaign_passes (project_id, sender);

-- What happened to a member's sending: `linkedin_sending` keeps only the current pause.
CREATE TABLE IF NOT EXISTS linkedin_sending_events (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    -- A pause holds the member's sending on every project, so its event has no project.
    project_id uuid REFERENCES projects(id),
    member text NOT NULL CHECK (length(member) BETWEEN 1 AND 200),
    at timestamptz NOT NULL DEFAULT now(),
    kind text NOT NULL CHECK (kind IN (
        'limit_hit', 'warning', 'paused', 'resumed', 'cap_changed', 'target_changed')),
    detail jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS linkedin_sending_events_member
    ON linkedin_sending_events (member, at DESC);

-- A campaign made in Campaigns queues its connection requests in batches of its own, which
-- name the campaign and no tag. A tag still never comes without its campaign.
ALTER TABLE linkedin_request_batches DROP CONSTRAINT IF EXISTS linkedin_request_batches_campaign;
ALTER TABLE linkedin_request_batches ADD CONSTRAINT linkedin_request_batches_campaign
    CHECK (tag IS NULL OR campaign_id IS NOT NULL);
