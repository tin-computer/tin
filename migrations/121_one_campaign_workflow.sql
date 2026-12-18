-- outreach.campaigns was a second campaign workflow on this branch for a day, before its run
-- moved into outreach.linkedin_campaign 2.0.0. It never reached production and no run of it
-- started; a database that saw the branch (staging) keeps its registry row, which is archived
-- here so it no longer lists, resolves or starts. Elsewhere this changes nothing.
UPDATE workflows
SET status = 'archived', updated_at = now()
WHERE project_id IS NULL
  AND id = '3d9a1c64-52be-4f0a-8c1e-7b6f2d4a9e15'
  AND status <> 'archived';
UPDATE project_workflows
SET status = 'archived', updated_at = now()
WHERE workflow_id = '3d9a1c64-52be-4f0a-8c1e-7b6f2d4a9e15'
  AND status <> 'archived';
