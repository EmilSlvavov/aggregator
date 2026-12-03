-- Idempotent: runs on every start of the api and worker.

-- A source is only processed after you enable it (explicit opt-in).
CREATE TABLE IF NOT EXISTS sources (
    id               BIGSERIAL PRIMARY KEY,
    kind             TEXT NOT NULL,              -- 'messenger', 'classroom', ...
    external_ref     TEXT NOT NULL,              -- group name, course id, ...
    name             TEXT NOT NULL,
    enabled          BOOLEAN NOT NULL DEFAULT FALSE,
    interest_profile TEXT NOT NULL DEFAULT '',   -- what the AI should look for
    config           JSONB NOT NULL DEFAULT '{}',
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_run_at      TIMESTAMPTZ,
    last_status      TEXT,
    UNIQUE (kind, external_ref)
);

-- Original content, append-only. Never rewritten by the AI.
CREATE TABLE IF NOT EXISTS raw_items (
    id            BIGSERIAL PRIMARY KEY,
    source_id     BIGINT NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    external_id   TEXT NOT NULL,
    author        TEXT,
    published_at  TIMESTAMPTZ,
    collected_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    body          TEXT NOT NULL,
    url           TEXT,
    metadata      JSONB NOT NULL DEFAULT '{}',
    content_hash  TEXT NOT NULL,
    UNIQUE (source_id, external_id)
);
CREATE INDEX IF NOT EXISTS raw_items_source_hash ON raw_items (source_id, content_hash);
CREATE INDEX IF NOT EXISTS raw_items_source_time ON raw_items (source_id, collected_at DESC);

-- AI results, versioned: re-running analysis adds rows, never replaces raw data.
CREATE TABLE IF NOT EXISTS analyses (
    id              BIGSERIAL PRIMARY KEY,
    raw_item_id     BIGINT NOT NULL REFERENCES raw_items(id) ON DELETE CASCADE,
    stage           TEXT NOT NULL,               -- 'triage' | 'extract'
    model           TEXT NOT NULL,
    prompt_version  TEXT NOT NULL,
    result          JSONB NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS analyses_item ON analyses (raw_item_id, created_at DESC);

-- Simple durable job queue (claimed with FOR UPDATE SKIP LOCKED).
CREATE TABLE IF NOT EXISTS jobs (
    id          BIGSERIAL PRIMARY KEY,
    kind        TEXT NOT NULL,
    payload     JSONB NOT NULL,
    status      TEXT NOT NULL DEFAULT 'queued',  -- queued | running | done | failed
    attempts    INT NOT NULL DEFAULT 0,
    run_after   TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_error  TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS jobs_ready ON jobs (status, run_after);
CREATE INDEX IF NOT EXISTS jobs_kind_status ON jobs (kind, status);

-- ---------- v0.2: notifications, Google, links, matching ----------

CREATE EXTENSION IF NOT EXISTS vector;

ALTER TABLE raw_items ADD COLUMN IF NOT EXISTS notified_at TIMESTAMPTZ;

-- Global agent settings editable from the phone (key -> JSON value).
CREATE TABLE IF NOT EXISTS app_settings (
    key    TEXT PRIMARY KEY,
    value  JSONB NOT NULL
);

-- Phones that receive push notifications (FCM registration tokens).
CREATE TABLE IF NOT EXISTS devices (
    token         TEXT PRIMARY KEY,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Connected Google accounts (Classroom + Gmail trigger). Refresh token is encrypted.
CREATE TABLE IF NOT EXISTS google_accounts (
    id                 BIGSERIAL PRIMARY KEY,
    email              TEXT NOT NULL UNIQUE,
    refresh_token_enc  TEXT NOT NULL,
    scopes             TEXT NOT NULL DEFAULT '',
    gmail_history_id   TEXT,
    last_polled_at     TIMESTAMPTZ,
    status             TEXT NOT NULL DEFAULT 'ok',
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Pages/repos the agent followed from an item's links (provenance: parent chain).
CREATE TABLE IF NOT EXISTS linked_resources (
    id           BIGSERIAL PRIMARY KEY,
    raw_item_id  BIGINT NOT NULL REFERENCES raw_items(id) ON DELETE CASCADE,
    parent_id    BIGINT REFERENCES linked_resources(id) ON DELETE CASCADE,
    url          TEXT NOT NULL,
    depth        INT NOT NULL,
    kind         TEXT,                          -- 'github' | 'web' | 'skipped'
    status       TEXT NOT NULL DEFAULT 'pending',
    title        TEXT,
    content      TEXT,
    summary      JSONB,
    fetched_at   TIMESTAMPTZ,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (raw_item_id, url)
);

-- Embeddings of relevant items, for finding the same fact across sources.
CREATE TABLE IF NOT EXISTS item_embeddings (
    raw_item_id  BIGINT PRIMARY KEY REFERENCES raw_items(id) ON DELETE CASCADE,
    embedding    vector(384) NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Confirmed relations between items: same fact, an update of it, or related.
CREATE TABLE IF NOT EXISTS item_links (
    item_id        BIGINT NOT NULL REFERENCES raw_items(id) ON DELETE CASCADE,
    other_item_id  BIGINT NOT NULL REFERENCES raw_items(id) ON DELETE CASCADE,
    relation       TEXT NOT NULL,               -- 'same' | 'update' | 'related'
    explanation    TEXT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (item_id, other_item_id)
);

-- v0.4: notifications are queued and sent in groups (imports become one summary push).
CREATE TABLE IF NOT EXISTS notifications (
    id           BIGSERIAL PRIMARY KEY,
    raw_item_id  BIGINT REFERENCES raw_items(id) ON DELETE CASCADE,
    source_id    BIGINT REFERENCES sources(id) ON DELETE CASCADE,
    title        TEXT NOT NULL,
    body         TEXT NOT NULL,
    backlog      BOOLEAN NOT NULL DEFAULT FALSE,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    sent_at      TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS notifications_pending ON notifications (created_at) WHERE sent_at IS NULL;

-- v0.4.1: usage meter (tokens + API-equivalent cost per Claude call)
CREATE TABLE IF NOT EXISTS ai_usage (
    id                  BIGSERIAL PRIMARY KEY,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    source_id           BIGINT REFERENCES sources(id) ON DELETE SET NULL,
    raw_item_id         BIGINT REFERENCES raw_items(id) ON DELETE SET NULL,
    purpose             TEXT NOT NULL,
    model               TEXT NOT NULL,
    input_tokens        INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens  INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens   INTEGER NOT NULL DEFAULT 0,
    output_tokens       INTEGER NOT NULL DEFAULT 0,
    cost_usd            NUMERIC(10, 6) NOT NULL DEFAULT 0,
    ok                  BOOLEAN NOT NULL DEFAULT TRUE
);
CREATE INDEX IF NOT EXISTS ai_usage_time ON ai_usage (created_at);

-- v0.4.2: deleting items. A deleted item is hidden at once and purged about a minute later
-- (so Undo works); a small tombstone remembers it so a re-sync of a course or website, or a
-- chat notification that re-posts older messages, doesn't bring it back.
ALTER TABLE raw_items ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS raw_items_deleted ON raw_items (deleted_at) WHERE deleted_at IS NOT NULL;
CREATE TABLE IF NOT EXISTS deleted_items (
    source_id     BIGINT NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    external_id   TEXT NOT NULL,
    content_hash  TEXT NOT NULL,
    author        TEXT,
    item_at       TIMESTAMPTZ,                  -- when the item was sent/published
    deleted_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (source_id, external_id)
);
CREATE INDEX IF NOT EXISTS deleted_items_hash ON deleted_items (source_id, content_hash);
