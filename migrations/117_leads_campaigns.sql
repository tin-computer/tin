-- Leads and Campaigns: every person in People is a lead with a status; a campaign is a row
-- with one sender, a saved sequence of steps and the people enrolled in it.

-- A lead's status is the record's own, not a People field: a field a member set is never
-- replaced by a run, and Tin must be able to hand over a lead a member reopened. The last
-- write wins, and every change is also a `status_changed` event on the timeline.
ALTER TABLE records ADD COLUMN IF NOT EXISTS lead_status text NOT NULL DEFAULT 'open'
    CHECK (lead_status IN ('open', 'handed_over', 'closed'));
ALTER TABLE records ADD COLUMN IF NOT EXISTS close_reason text
    CHECK (close_reason IS NULL
           OR close_reason IN ('not_a_fit', 'dont_contact', 'lost', 'excluded_company'));
ALTER TABLE records ADD COLUMN IF NOT EXISTS status_note text NOT NULL DEFAULT ''
    CHECK (length(status_note) <= 500);
ALTER TABLE records ADD COLUMN IF NOT EXISTS status_set_by_kind text
    CHECK (status_set_by_kind IS NULL OR status_set_by_kind IN ('run', 'member'));
ALTER TABLE records ADD COLUMN IF NOT EXISTS status_set_by text
    CHECK (status_set_by IS NULL OR length(status_set_by) BETWEEN 1 AND 200);
ALTER TABLE records ADD COLUMN IF NOT EXISTS status_set_at timestamptz;
ALTER TABLE records DROP CONSTRAINT IF EXISTS records_close_reason;
ALTER TABLE records ADD CONSTRAINT records_close_reason
    CHECK ((lead_status = 'closed') = (close_reason IS NOT NULL));

-- When the person last did something themselves, and what, so the Leads list sorts and pages
-- in SQL. Written with each event (people_records.add_event); what Tin or a member did to
-- them (a request, a message), an imported connection's date and a visit that was only their
-- company's don't count.
ALTER TABLE records ADD COLUMN IF NOT EXISTS last_engaged_at timestamptz;
ALTER TABLE records ADD COLUMN IF NOT EXISTS last_engaged_kind text
    CHECK (last_engaged_kind IS NULL OR length(last_engaged_kind) <= 40);

ALTER TABLE record_events DROP CONSTRAINT IF EXISTS record_events_kind_check;
ALTER TABLE record_events ADD CONSTRAINT record_events_kind_check
    CHECK (kind IN ('reacted', 'commented', 'viewed', 'visited', 'invited', 'accepted', 'withdrawn',
                    'connected', 'starred', 'new_connection', 'status_changed', 'messaged',
                    'replied'));

UPDATE records r SET last_engaged_at = newest.at, last_engaged_kind = newest.kind
FROM (
    SELECT DISTINCT ON (person) person, at, kind FROM (
        SELECT COALESCE(m.merged_into, m.id) AS person,
               COALESCE(e.occurred_at, e.recorded_at) AS at, e.kind
        FROM record_events e JOIN records m ON m.id = e.record_id
        WHERE e.kind IN ('reacted', 'commented', 'viewed', 'visited', 'accepted',
                         'new_connection', 'starred', 'replied')
          AND NOT (e.kind = 'visited' AND e.detail->>'source' = 'rb2b_company')
    ) did
    ORDER BY person, at DESC
) newest
WHERE r.id = newest.person AND r.last_engaged_at IS NULL;

CREATE INDEX IF NOT EXISTS records_last_engaged ON records (project_id, last_engaged_at DESC)
    WHERE merged_into IS NULL AND last_engaged_at IS NOT NULL;

-- One sender sends every step. `tag` is set on a campaign that outreach.linkedin_campaign
-- still runs from a People tag: its id is that workflow's campaign id, so its request batches
-- (linkedin_request_batches.campaign_id) already point here.
CREATE TABLE IF NOT EXISTS campaigns (
    id uuid PRIMARY KEY,
    project_id uuid NOT NULL REFERENCES projects(id),
    name text NOT NULL CHECK (length(name) BETWEEN 1 AND 80),
    sender text NOT NULL CHECK (length(sender) BETWEEN 1 AND 200),
    status text NOT NULL DEFAULT 'paused'
        CHECK (status IN ('active', 'paused', 'finished', 'archived')),
    sequence_version integer NOT NULL DEFAULT 0 CHECK (sequence_version >= 0),
    tag text CHECK (tag IS NULL OR length(tag) BETWEEN 1 AND 60),
    created_by text NOT NULL CHECK (length(created_by) BETWEEN 1 AND 200),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS campaigns_name ON campaigns (project_id, lower(name))
    WHERE status <> 'archived';
CREATE INDEX IF NOT EXISTS campaigns_project ON campaigns (project_id, created_at DESC);

-- A sequence is saved whole: one Save writes every step under a new version, and people
-- already past a step keep what they got.
CREATE TABLE IF NOT EXISTS campaign_steps (
    campaign_id uuid NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    version integer NOT NULL CHECK (version >= 1),
    position integer NOT NULL CHECK (position BETWEEN 1 AND 10),
    kind text NOT NULL CHECK (kind IN ('connection_request', 'message_after_accept', 'follow_up')),
    -- Days after the step before it; the first step goes out when the lead joins.
    delay_days integer CHECK (delay_days IS NULL OR delay_days BETWEEN 0 AND 90),
    only_if_no_reply boolean NOT NULL DEFAULT false,
    body text NOT NULL DEFAULT '' CHECK (length(body) <= 2000),
    saved_by text NOT NULL CHECK (length(saved_by) BETWEEN 1 AND 200),
    saved_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (campaign_id, version, position),
    CHECK ((position = 1) = (delay_days IS NULL))
);

-- One lead, one campaign at a time: a lead with no open row is in no campaign. A row a
-- member ended (`removed_by_member`) keeps Tin from enrolling that lead again on its own.
CREATE TABLE IF NOT EXISTS campaign_enrollments (
    id uuid PRIMARY KEY,
    project_id uuid NOT NULL,
    record_id uuid NOT NULL,
    campaign_id uuid NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    enrolled_by_kind text NOT NULL CHECK (enrolled_by_kind IN ('run', 'member')),
    enrolled_by text NOT NULL CHECK (length(enrolled_by) BETWEEN 1 AND 200),
    reason text NOT NULL DEFAULT '' CHECK (length(reason) <= 500),
    enrolled_at timestamptz NOT NULL DEFAULT now(),
    ended_at timestamptz,
    end_reason text CHECK (end_reason IS NULL OR end_reason IN (
        'replied', 'moved', 'closed', 'handed_over', 'removed_by_member', 'campaign_deleted',
        'merged')),
    CHECK ((ended_at IS NULL) = (end_reason IS NULL)),
    FOREIGN KEY (project_id, record_id) REFERENCES records (project_id, id) ON DELETE CASCADE
);
CREATE UNIQUE INDEX IF NOT EXISTS campaign_enrollments_open
    ON campaign_enrollments (project_id, record_id) WHERE ended_at IS NULL;
CREATE INDEX IF NOT EXISTS campaign_enrollments_campaign
    ON campaign_enrollments (campaign_id, enrolled_at DESC);
CREATE INDEX IF NOT EXISTS campaign_enrollments_record
    ON campaign_enrollments (record_id, enrolled_at DESC);

-- The tag campaigns that already ran: a row each, named by its tag (a second campaign on the
-- same tag gets its number), and an enrollment for everyone it asked.
INSERT INTO campaigns (id, project_id, name, sender, status, tag, created_by, created_at)
SELECT c.campaign_id, c.project_id,
       left(c.tag, 76) || CASE WHEN c.n > 1 THEN ' ' || c.n ELSE '' END,
       c.member, 'active', c.tag, c.member, c.first_at
FROM (
    SELECT g.*, row_number() OVER (
               PARTITION BY g.project_id, lower(g.tag) ORDER BY g.first_at, g.campaign_id) AS n
    FROM (
        SELECT DISTINCT ON (b.campaign_id) b.campaign_id, b.project_id, b.tag, b.member,
               min(b.created_at) OVER (PARTITION BY b.campaign_id) AS first_at
        FROM linkedin_request_batches b
        WHERE b.campaign_id IS NOT NULL AND b.tag IS NOT NULL
        ORDER BY b.campaign_id, b.created_at DESC
    ) g
) c
ON CONFLICT DO NOTHING;

INSERT INTO campaign_enrollments (id, project_id, record_id, campaign_id, enrolled_by_kind,
    enrolled_by, reason, enrolled_at)
SELECT DISTINCT ON (q.project_id, COALESCE(m.merged_into, m.id))
       gen_random_uuid(), q.project_id, COALESCE(m.merged_into, m.id), b.campaign_id, 'run',
       b.campaign_id::text, 'Has the campaign''s tag', COALESCE(q.queued_at, q.created_at)
FROM linkedin_requests q
JOIN linkedin_request_batches b ON b.id = q.batch_id
JOIN campaigns c ON c.id = b.campaign_id
JOIN records m ON m.id = q.record_id
WHERE q.status NOT IN ('proposed', 'declined')
ORDER BY q.project_id, COALESCE(m.merged_into, m.id), COALESCE(q.queued_at, q.created_at) DESC
ON CONFLICT DO NOTHING;
