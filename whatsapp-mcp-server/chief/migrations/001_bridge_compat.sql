-- Bridge-owned tables, created here only if they do not exist yet, so that the
-- agent, the MCP server and the tests can run against a fresh database (mock
-- mode) before the Go bridge ever started. The Go bridge's own migrations
-- (whatsapp-bridge/store.go) are idempotent against this schema.
-- Never add triggers to these tables.
CREATE TABLE IF NOT EXISTS chats (
    jid TEXT PRIMARY KEY,
    name TEXT,
    last_message_time TIMESTAMP,
    is_group INTEGER DEFAULT 0,
    first_seen_at INTEGER,
    last_ts INTEGER
);
CREATE TABLE IF NOT EXISTS messages (
    id TEXT,
    chat_jid TEXT,
    sender TEXT,
    content TEXT,
    timestamp TIMESTAMP,
    is_from_me BOOLEAN,
    media_type TEXT,
    filename TEXT,
    url TEXT,
    media_key BLOB,
    file_sha256 BLOB,
    file_enc_sha256 BLOB,
    file_length INTEGER,
    sender_jid TEXT,
    sender_name TEXT,
    ts INTEGER,
    mime_type TEXT,
    direct_path TEXT,
    quoted_id TEXT,
    mentions_me INTEGER DEFAULT 0,
    source TEXT DEFAULT 'live',
    edited_at INTEGER,
    deleted INTEGER DEFAULT 0,
    local_path TEXT,
    PRIMARY KEY (id, chat_jid),
    FOREIGN KEY (chat_jid) REFERENCES chats(jid)
);
-- upgrade path for an upstream (v1-only) database
ALTER TABLE chats ADD COLUMN is_group INTEGER DEFAULT 0;
ALTER TABLE chats ADD COLUMN first_seen_at INTEGER;
ALTER TABLE chats ADD COLUMN last_ts INTEGER;
ALTER TABLE messages ADD COLUMN sender_jid TEXT;
ALTER TABLE messages ADD COLUMN sender_name TEXT;
ALTER TABLE messages ADD COLUMN ts INTEGER;
ALTER TABLE messages ADD COLUMN mime_type TEXT;
ALTER TABLE messages ADD COLUMN direct_path TEXT;
ALTER TABLE messages ADD COLUMN quoted_id TEXT;
ALTER TABLE messages ADD COLUMN mentions_me INTEGER DEFAULT 0;
ALTER TABLE messages ADD COLUMN source TEXT DEFAULT 'live';
ALTER TABLE messages ADD COLUMN edited_at INTEGER;
ALTER TABLE messages ADD COLUMN deleted INTEGER DEFAULT 0;
ALTER TABLE messages ADD COLUMN local_path TEXT;
CREATE INDEX IF NOT EXISTS idx_messages_chat_ts ON messages(chat_jid, ts);
CREATE INDEX IF NOT EXISTS idx_messages_ts ON messages(ts);
CREATE TABLE IF NOT EXISTS chat_policy (
    jid TEXT PRIMARY KEY,
    policy TEXT NOT NULL CHECK (policy IN ('hidden','read_only','read_send','never_store')),
    updated_at INTEGER NOT NULL,
    updated_by TEXT NOT NULL DEFAULT 'owner'
);
CREATE TABLE IF NOT EXISTS assistant_messages (
    id TEXT NOT NULL,
    chat_jid TEXT NOT NULL,
    sender_jid TEXT,
    content TEXT,
    ts INTEGER NOT NULL,
    is_from_me INTEGER NOT NULL,
    from_agent INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'live',
    media_type TEXT, filename TEXT, mime_type TEXT, url TEXT, direct_path TEXT,
    media_key BLOB, file_sha256 BLOB, file_enc_sha256 BLOB, file_length INTEGER,
    quoted_id TEXT,
    local_path TEXT,
    PRIMARY KEY (id, chat_jid)
);
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    chat_jid TEXT,
    ref_id TEXT,
    ts INTEGER,
    payload TEXT,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS outbound_messages (
    id TEXT PRIMARY KEY,
    chat_jid TEXT NOT NULL,
    kind TEXT NOT NULL,
    approval_id TEXT UNIQUE,
    content_sha256 TEXT,
    status TEXT NOT NULL,
    server_ts INTEGER,
    error TEXT,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS bridge_kv (
    key TEXT PRIMARY KEY,
    value TEXT,
    updated_at INTEGER NOT NULL
);
