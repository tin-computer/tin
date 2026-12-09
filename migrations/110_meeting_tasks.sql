-- Work items from each filed call (meeting_tasks.py): the run Tin started for it, or why not.
-- Written to run again safely: staging ran it once as 109_meeting_tasks.sql.
ALTER TABLE circleback_meetings
  ADD COLUMN IF NOT EXISTS tasks_run_id uuid REFERENCES workflow_runs(id) ON DELETE SET NULL,
  ADD COLUMN IF NOT EXISTS tasks_error text CHECK (length(tasks_error) BETWEEN 1 AND 500),
  ADD COLUMN IF NOT EXISTS tasks_attempts integer NOT NULL DEFAULT 0;

-- A project can turn the tasks off and keep filing calls.
ALTER TABLE circleback_hooks ADD COLUMN IF NOT EXISTS tasks boolean NOT NULL DEFAULT true;

-- Calls filed before this had their tasks filed by people.
UPDATE circleback_meetings SET tasks_error = 'filed before Tin filed tasks from calls'
WHERE filed_at IS NOT NULL AND tasks_run_id IS NULL AND tasks_error IS NULL;

-- Tin itself writes the Work items it files from a call: via 'tin', shown as Tin, not as the
-- member whose access it acted under (who stays the recorded actor).
ALTER TABLE work_items DROP CONSTRAINT IF EXISTS work_items_created_via_check,
  ADD CONSTRAINT work_items_created_via_check CHECK (created_via IN ('web', 'mcp', 'tin'));
ALTER TABLE work_events DROP CONSTRAINT IF EXISTS work_events_via_check,
  ADD CONSTRAINT work_events_via_check CHECK (via IN ('web', 'mcp', 'tin'));
