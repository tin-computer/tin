-- Work items from each filed call (meeting_tasks.py): the run Tin started for it, or why not.
ALTER TABLE circleback_meetings
  ADD COLUMN tasks_run_id uuid REFERENCES workflow_runs(id) ON DELETE SET NULL,
  ADD COLUMN tasks_error text CHECK (length(tasks_error) BETWEEN 1 AND 500),
  ADD COLUMN tasks_attempts integer NOT NULL DEFAULT 0;

-- A project can turn the tasks off and keep filing calls.
ALTER TABLE circleback_hooks ADD COLUMN tasks boolean NOT NULL DEFAULT true;

-- Calls filed before this had their tasks filed by people.
UPDATE circleback_meetings SET tasks_error = 'filed before Tin filed tasks from calls'
WHERE filed_at IS NOT NULL;
