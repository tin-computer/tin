-- effect_receipts had only its primary key, so every lookup by operation and run, by key
-- prefix, or for unfinished receipts read the whole table (about 140k rows and 340 MB in
-- December 2026). Studio's fal reconcile does one such read every 15 seconds and the Codex
-- relay one per model request; together they kept the production database's CPU at its limit.

-- Receipts of one operation for one run: the Codex and agent relays on each request, run
-- usage, the intel judge.
CREATE INDEX IF NOT EXISTS effect_receipts_operation_run_idx
    ON effect_receipts (operation, (result->>'run_id'));

-- Keys by prefix (`<run>:model:%`, `phones:<project>:%`, `rb2b:warm:<project>:%`). The
-- database collation isn't C, so a plain btree can't serve LIKE 'prefix%'.
CREATE INDEX IF NOT EXISTS effect_receipts_key_prefix_idx
    ON effect_receipts (execution_key text_pattern_ops);

-- Unfinished receipts are few; recovery loops look for them by operation and age.
CREATE INDEX IF NOT EXISTS effect_receipts_unfinished_idx
    ON effect_receipts (operation, updated_at) WHERE status <> 'completed';
