-- Two LinkedIn searches read a whole result card as the person's name ("Ada Park • 2nd Founder at
-- Acme London ..."). The reader has been fixed; this keeps the name, which stands before the badge,
-- and the card's text beside it in `detail`. A name a member set is theirs.
UPDATE record_values
SET detail = COALESCE(detail, '{}'::jsonb) || jsonb_build_object('card', value_text),
    value_text = btrim(substring(value_text from '^(.+?) • (?:1st|2nd|3rd\+?)(?: |$)'))
WHERE field = 'name' AND set_by_kind = 'run'
  AND value_text ~ '^(.+?) • (?:1st|2nd|3rd\+?)(?: |$)';

-- Intent now says a company's news apart from what others there did: work it out again.
UPDATE records SET intent_at = NULL
WHERE merged_into IS NULL AND id IN (
    SELECT record_id FROM record_values
    WHERE field = 'intent_score' AND detail->'why'->>'company' <> '');
