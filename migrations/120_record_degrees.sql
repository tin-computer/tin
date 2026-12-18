-- How far each member is from a person on LinkedIn (1st, 2nd or 3rd degree) and, for a 2nd
-- degree, who they know in common. One row per person and member, from the newest read;
-- record_degrees.set_degree is the only writer. A 1st degree mirrors record_relationships'
-- `connected`.
CREATE TABLE IF NOT EXISTS record_degrees (
    project_id uuid NOT NULL,
    record_id uuid NOT NULL,
    member text NOT NULL CHECK (length(member) BETWEEN 1 AND 200),
    degree smallint NOT NULL CHECK (degree IN (1, 2, 3)),
    -- Everyone they know in common, when the read showed a count; `mutuals` names up to ten of
    -- them: name, profile_url when the read gave one, record_id when they are in People.
    mutual_count integer CHECK (mutual_count IS NULL OR mutual_count BETWEEN 0 AND 100000),
    mutuals jsonb NOT NULL DEFAULT '[]'::jsonb
        CHECK (jsonb_typeof(mutuals) = 'array' AND jsonb_array_length(mutuals) <= 10),
    source text NOT NULL CHECK (source IN ('connections_collect', 'rb2b_warm',
        'linkedin_connections', 'request_accepted', 'profile_read', 'tag')),
    read_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (record_id, member),
    FOREIGN KEY (project_id, record_id) REFERENCES records (project_id, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS record_degrees_project ON record_degrees (project_id, degree);

-- Everyone a member is already connected to is their 1st degree.
INSERT INTO record_degrees (project_id, record_id, member, degree, source, read_at)
SELECT x.project_id, x.record_id, x.member, 1,
       CASE WHEN EXISTS (SELECT 1 FROM linkedin_requests q
                         WHERE q.record_id = x.record_id AND q.member = x.member
                           AND q.status = 'accepted') THEN 'request_accepted'
            WHEN x.reason LIKE 'In your LinkedIn connections%' THEN 'linkedin_connections'
            ELSE 'profile_read' END,
       x.set_at
FROM record_relationships x
JOIN records r ON r.id = x.record_id AND r.merged_into IS NULL
WHERE x.state = 'connected'
ON CONFLICT (record_id, member) DO NOTHING;

-- Tags the team wrote by hand, such as "2nd-degree · Jake": a row for the one member of the
-- project whose connected LinkedIn account has that first name. A tag that names nobody, or
-- a first name two members share, is left for record_degrees.from_tags with the members'
-- names. The tags stay.
INSERT INTO record_degrees (project_id, record_id, member, degree, source, read_at)
SELECT DISTINCT ON (person, member) project_id, person, member, degree, 'tag', added_at
FROM (
    SELECT t.project_id, COALESCE(r.merged_into, r.id) AS person, t.added_at,
           left(t.parts[1], 1)::smallint AS degree,
           (SELECT min(c.connected_by_clerk_user_id) FROM integration_connections c
            WHERE c.project_id = t.project_id AND c.provider_key = 'network.linkedin'
              AND c.connected_by_clerk_user_id IS NOT NULL
              AND lower(split_part(btrim(c.configuration->'actor'->>'name'), ' ', 1))
                  = lower(t.parts[2])
            HAVING count(DISTINCT c.connected_by_clerk_user_id) = 1) AS member
    FROM (SELECT g.*, regexp_match(g.tag,
                     '^([123])(?:st|nd|rd)[ -]degree\s*[·•:|/–—-]\s*(\S+)$', 'i') AS parts
          FROM record_tags g) t
    JOIN records r ON r.id = t.record_id
    WHERE t.parts IS NOT NULL
) named
WHERE member IS NOT NULL AND length(member) BETWEEN 1 AND 200
ORDER BY person, member, degree, added_at DESC
ON CONFLICT (record_id, member) DO NOTHING;
