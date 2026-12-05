-- Agent-owned tables (Python). All timestamps are unix seconds (UTC).
CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT,
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at INTEGER NOT NULL,
    updated_by TEXT NOT NULL DEFAULT 'owner'
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts INTEGER NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    target TEXT,
    detail TEXT,
    ok INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log(ts);
CREATE TABLE IF NOT EXISTS contacts_meta (
    jid TEXT PRIMARY KEY,
    display_name TEXT,
    client_name TEXT,
    project TEXT,
    notes TEXT,
    updated_at INTEGER
);
CREATE VIRTUAL TABLE IF NOT EXISTS search_fts USING fts5(
    text, chat_name, sender_name,
    doc_type UNINDEXED, ref_id UNINDEXED, chat_jid UNINDEXED, ts UNINDEXED,
    tokenize='{{FTS_TOKENIZER}}'
);
CREATE TABLE IF NOT EXISTS media_index (
    message_id TEXT NOT NULL,
    chat_jid TEXT NOT NULL,
    media_type TEXT,
    filename TEXT,
    mime_type TEXT,
    local_path TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    kind TEXT,
    text TEXT,
    language TEXT,
    error TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER,
    updated_at INTEGER,
    PRIMARY KEY (message_id, chat_jid)
);
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL DEFAULT 'task',
    title TEXT NOT NULL,
    description TEXT,
    person_name TEXT,
    person_jid TEXT,
    chat_jid TEXT,
    chat_name TEXT,
    client TEXT,
    project TEXT,
    source_message_ids TEXT,
    quote TEXT,
    created_at INTEGER NOT NULL,
    waiting_since INTEGER,
    due_at INTEGER,
    due_text TEXT,
    priority TEXT NOT NULL DEFAULT 'normal' CHECK (priority IN ('low','normal','high','urgent')),
    confidence REAL NOT NULL DEFAULT 0.5,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','in_progress','waiting_on_me','waiting_on_client','done','dismissed','needs_clarification')),
    origin TEXT NOT NULL DEFAULT 'auto',
    manual_lock INTEGER NOT NULL DEFAULT 0,
    resolution_hint TEXT,
    resolved_by_message_id TEXT,
    closed_at INTEGER,
    closed_by TEXT,
    snoozed_until INTEGER,
    dedupe_key TEXT UNIQUE,
    updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status, kind);
CREATE INDEX IF NOT EXISTS idx_tasks_chat ON tasks(chat_jid);
CREATE TABLE IF NOT EXISTS reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER,
    chat_jid TEXT,
    text TEXT NOT NULL,
    due_at INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','sent','cancelled')),
    source TEXT,
    created_at INTEGER NOT NULL,
    sent_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_reminders_due ON reminders(status, due_at);
CREATE TABLE IF NOT EXISTS digest_runs (
    kind TEXT NOT NULL,
    local_date TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at INTEGER,
    finished_at INTEGER,
    message_id TEXT,
    error TEXT,
    PRIMARY KEY (kind, local_date)
);
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    dedupe_key TEXT UNIQUE,
    chat_jid TEXT,
    task_id INTEGER,
    text TEXT NOT NULL,
    urgent INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','sent','suppressed','failed')),
    created_at INTEGER NOT NULL,
    send_after INTEGER NOT NULL DEFAULT 0,
    sent_at INTEGER,
    message_id TEXT
);
CREATE INDEX IF NOT EXISTS idx_notifications_status ON notifications(status, send_after);
CREATE TABLE IF NOT EXISTS mutes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope TEXT NOT NULL CHECK (scope IN ('kind','chat','client','task')),
    value TEXT NOT NULL,
    until_ts INTEGER,
    created_at INTEGER NOT NULL,
    UNIQUE (scope, value)
);
CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY,
    code_hash TEXT NOT NULL,
    recipient_jid TEXT NOT NULL,
    recipient_name TEXT,
    text TEXT NOT NULL,
    media_chat_jid TEXT,
    media_message_id TEXT,
    task_id INTEGER,
    origin TEXT NOT NULL DEFAULT 'owner',
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','sending','sent','failed','unknown','cancelled','expired','superseded')),
    wrong_attempts INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    decided_at INTEGER,
    message_id TEXT,
    error TEXT,
    superseded_by TEXT
);
CREATE INDEX IF NOT EXISTS idx_approvals_status ON approvals(status);
CREATE TABLE IF NOT EXISTS conv_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    state TEXT NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS menus (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    title TEXT,
    items TEXT NOT NULL,
    context TEXT,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    superseded INTEGER NOT NULL DEFAULT 0,
    message_id TEXT
);
CREATE INDEX IF NOT EXISTS idx_menus_msg ON menus(message_id);
CREATE TABLE IF NOT EXISTS assistant_turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts INTEGER NOT NULL,
    role TEXT NOT NULL,
    text TEXT,
    inbound_id TEXT,
    intent TEXT
);
CREATE TABLE IF NOT EXISTS processed_inbound (
    id TEXT PRIMARY KEY,
    channel TEXT,
    ts INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS memory (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('fact','inference','preference')),
    subject TEXT,
    text TEXT NOT NULL,
    source TEXT,
    chat_jid TEXT,
    confidence REAL,
    created_at INTEGER NOT NULL,
    updated_at INTEGER
);
CREATE TABLE IF NOT EXISTS llm_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts INTEGER NOT NULL,
    purpose TEXT,
    model TEXT,
    input_tokens INTEGER,
    output_tokens INTEGER,
    cache_read_tokens INTEGER,
    cache_write_tokens INTEGER,
    cost_usd REAL
);
CREATE TABLE IF NOT EXISTS llm_cache (
    key TEXT PRIMARY KEY,
    purpose TEXT,
    chat_jids TEXT,
    value TEXT,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    payload TEXT,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','done','failed')),
    result TEXT,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS mock_outbox (
    id TEXT PRIMARY KEY,
    chat_jid TEXT NOT NULL,
    kind TEXT NOT NULL,
    text TEXT,
    media TEXT,
    ts INTEGER NOT NULL
);
