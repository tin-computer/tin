-- A connection request may carry a note, sent as LinkedIn's custom message with the request.
-- LinkedIn takes up to 300 characters; a request without one sends no note, as before.
ALTER TABLE linkedin_requests ADD COLUMN IF NOT EXISTS note text
    CHECK (note IS NULL OR length(note) BETWEEN 1 AND 300);
