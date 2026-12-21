-- A campaign's description: the context whoever made it wants the team to read on its page,
-- such as who the people are and why the plan looks this way. Optional, plain text.
ALTER TABLE campaigns ADD COLUMN IF NOT EXISTS description text
    CHECK (description IS NULL OR length(description) <= 2000);
