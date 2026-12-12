-- Promotional credits an operator grants, such as a hackathon's. Each grant is one ledger
-- row whose event_key (already UNIQUE) is derived from the grant's reference, so a reference
-- is granted at most once across all workspaces. Like welcome credits, the amount is added to
-- welcome_remaining_nanos: spent before paid top-ups and never refundable.
ALTER TABLE billing_ledger DROP CONSTRAINT billing_ledger_kind_check;
ALTER TABLE billing_ledger ADD CONSTRAINT billing_ledger_kind_check
    CHECK (kind IN (
        'topup', 'charge', 'refund', 'dispute', 'adjustment', 'welcome_credit', 'promo_credit'
    ));
