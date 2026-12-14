-- Promotional credits a person claims for themselves, such as a hackathon's $300, without an
-- operator granting each one. An operator opens a campaign; a signed-in person claims it once.
-- A claim is granted at once when the campaign's gate passes; otherwise it waits, with the
-- reason, until the gate passes or an operator decides it. Grants post promo_credit ledger
-- rows (migration 112) whose event key comes from the campaign and the Clerk user.
CREATE TABLE promo_campaigns (
    slug text PRIMARY KEY CHECK (slug ~ '^[a-z0-9][a-z0-9-]{0,119}$'),
    name text NOT NULL CHECK (length(name) BETWEEN 1 AND 120),
    amount_nanos bigint NOT NULL CHECK (amount_nanos > 0),
    -- Grants beyond this wait for an operator, so a leaked link has a bounded cost.
    max_claims integer NOT NULL CHECK (max_claims > 0),
    -- 'list': only people whose verified email is on the organizer's list are granted.
    -- 'open': anyone signed in is granted, up to max_claims.
    gate text NOT NULL CHECK (gate IN ('list', 'open')),
    -- Grants wait until the sponsor's side of the deal is done.
    sponsorship_confirmed boolean NOT NULL DEFAULT false,
    opens_at timestamptz,
    closes_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CHECK (opens_at IS NULL OR closes_at IS NULL OR opens_at < closes_at)
);

-- The organizer's participant list, as SHA-256 digests of lowercased emails: Tin keeps no
-- email addresses.
CREATE TABLE promo_campaign_entrants (
    slug text NOT NULL REFERENCES promo_campaigns(slug) ON DELETE CASCADE,
    email_digest text NOT NULL CHECK (email_digest ~ '^[0-9a-f]{64}$'),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (slug, email_digest)
);

CREATE TABLE promo_claims (
    slug text NOT NULL REFERENCES promo_campaigns(slug),
    clerk_user_id text NOT NULL REFERENCES tin_users(clerk_user_id),
    -- held: waiting on `reason`; granted: credited (ledger_event_key); refused: by an operator.
    state text NOT NULL CHECK (state IN ('held', 'granted', 'refused')),
    reason text CHECK (
        reason IN ('sponsorship_pending', 'not_on_list', 'over_cap', 'no_workspace')
    ),
    -- Whether one of the person's verified emails was on the list when last checked.
    on_list boolean NOT NULL DEFAULT false,
    -- Set when an operator approves a held claim: the list and cap no longer apply to it.
    approved_by_operator boolean NOT NULL DEFAULT false,
    ledger_event_key text UNIQUE,
    workspace_id uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    granted_at timestamptz,
    PRIMARY KEY (slug, clerk_user_id),
    CHECK ((state = 'held') = (reason IS NOT NULL)),
    CHECK ((state = 'granted') = (ledger_event_key IS NOT NULL AND granted_at IS NOT NULL))
);
CREATE INDEX promo_claims_held_by_user ON promo_claims (clerk_user_id) WHERE state = 'held';
CREATE INDEX promo_claims_by_campaign ON promo_claims (slug, state);
