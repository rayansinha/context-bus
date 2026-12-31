CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS context_events (
  id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id         TEXT NOT NULL,
  agent_id        TEXT NOT NULL,
  session_id      TEXT NOT NULL,
  event_type      TEXT NOT NULL,
  title           TEXT NOT NULL DEFAULT '',
  content         TEXT NOT NULL,
  metadata        JSONB NOT NULL DEFAULT '{}',
  -- Both supported models produce 384 numbers, but they are not comparable with
  -- each other, so each row records which model made its embedding.
  embedding       VECTOR(384),
  embedding_model TEXT,
  search_text     TSVECTOR GENERATED ALWAYS AS
                    (to_tsvector('english', title || ' ' || content)) STORED,
  created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS context_events_user_recent
  ON context_events (user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS context_events_search
  ON context_events USING gin (search_text);

-- OAuth state, so ChatGPT and other apps stay signed in across restarts.
-- Only hashes of codes and tokens are stored.
CREATE TABLE IF NOT EXISTS oauth_clients (
  client_id  TEXT PRIMARY KEY,
  data       JSONB NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS oauth_grants (
  hash       TEXT PRIMARY KEY,
  kind       TEXT NOT NULL,  -- pending | code | access | refresh
  client_id  TEXT NOT NULL REFERENCES oauth_clients ON DELETE CASCADE,
  user_id    TEXT,
  family     TEXT NOT NULL,  -- groups the tokens that came from one sign-in
  data       JSONB NOT NULL,
  expires_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS oauth_grants_family ON oauth_grants (family);

-- RLS on with no policies: Supabase's public API can read nothing here. Only the
-- backend, connecting as the table owner, gets in; it filters every query by user.
ALTER TABLE context_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE oauth_clients  ENABLE ROW LEVEL SECURITY;
ALTER TABLE oauth_grants   ENABLE ROW LEVEL SECURITY;
