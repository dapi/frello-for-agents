CREATE TABLE IF NOT EXISTS cassettes(
 id text PRIMARY KEY, project text NOT NULL,
 card jsonb NOT NULL, lease_until timestamptz,
 created_at timestamptz NOT NULL DEFAULT now(),
 updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS cassettes_project_id ON cassettes(project,id);
CREATE TABLE IF NOT EXISTS events(
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 cassette text REFERENCES cassettes NOT NULL,
 event jsonb NOT NULL, at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS events_card ON events(cassette,id);
CREATE OR REPLACE VIEW cards AS
SELECT id,project,card || jsonb_build_object('id',id,'project',project,'created_at',created_at,'updated_at',updated_at,'lease_until',lease_until) AS data FROM cassettes;

-- Derive the deck without rewriting historical cards or changing the old view.
CREATE INDEX IF NOT EXISTS cassette_parent ON cassettes(project, (card->>'parent'));
CREATE OR REPLACE VIEW cassette_edges AS
SELECT project,id AS dependent,jsonb_array_elements_text(card->'depends_on') AS prerequisite
FROM cassettes
UNION ALL
SELECT project,card->>'parent',id FROM cassettes
WHERE coalesce(card->>'parent','') <> '' AND coalesce(card->>'phase','ready') <> 'cancelled';
CREATE OR REPLACE VIEW deck AS
SELECT c.id,c.project,c.data || jsonb_build_object(
 'code','CAS-'||upper(left(c.id,8)),
 'kind',coalesce(c.data->>'kind','task'),
 'phase',coalesce(c.data->>'phase','ready'),
 'blocked_by',b.ids,'children',b.children,
 'available', (c.data->>'state'='open' OR (c.data->>'state'='claimed' AND (c.data->>'lease_until')::timestamptz<=now()))
  AND coalesce(c.data->>'phase','ready')='ready' AND NOT coalesce((c.data->>'pending')::boolean,false)
  AND b.ids='[]'::jsonb,
 'priority_score',coalesce((c.data->>'priority')::int,2)*100
   +least(30,extract(day from now()-(c.data->>'created_at')::timestamptz)::int)
   -least(30,coalesce((c.data->>'fail_count')::int,0)*5)
) AS data FROM cards c
CROSS JOIN LATERAL (
 SELECT coalesce(jsonb_agg(d.id ORDER BY d.id) FILTER (WHERE d.card->>'state'<>'verified'
     AND (d.id IN (SELECT jsonb_array_elements_text(c.data->'depends_on'))
          OR coalesce(d.card->>'phase','ready')<>'cancelled')),'[]') ids,
 coalesce(jsonb_agg(d.id ORDER BY d.id) FILTER (WHERE d.card->>'parent'=c.id),'[]') children
 FROM cassettes d WHERE d.project=c.project AND
 (d.card->>'parent'=c.id OR d.id IN (SELECT jsonb_array_elements_text(c.data->'depends_on')))
) b;

ALTER TABLE cassettes ADD COLUMN IF NOT EXISTS review_after timestamptz;
CREATE INDEX IF NOT EXISTS pending_reviews ON cassettes(updated_at)
 WHERE card @> '{"state":"submitted","auto_review":true}';
CREATE INDEX IF NOT EXISTS pending_rework ON cassettes(updated_at)
 WHERE card @> '{"state":"open","rework_pending":true}';
ALTER TABLE cassettes ADD COLUMN IF NOT EXISTS code_source jsonb;

-- One irreversible send permit per review event, even across notebook restarts.
-- Notes may change card.revision without creating another review.
CREATE TABLE IF NOT EXISTS delivery_reservations(
 review_id bigint PRIMARY KEY REFERENCES events(id),
 reservation text UNIQUE NOT NULL,
 host text NOT NULL,
 thread_ref text NOT NULL,
 reserved_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
