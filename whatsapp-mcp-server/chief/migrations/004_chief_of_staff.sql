-- 004: proactive chief of staff (projects, design changes, finance, personal life)
-- tasks is rebuilt only to widen the status CHECK; every row and id is copied.
CREATE TABLE tasks_v4 (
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
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','in_progress','waiting_on_me','waiting_on_client',
        'waiting_on_supplier','waiting_on_contractor','blocked','done','dismissed','cancelled','needs_clarification')),
    origin TEXT NOT NULL DEFAULT 'auto',
    manual_lock INTEGER NOT NULL DEFAULT 0,
    resolution_hint TEXT,
    resolved_by_message_id TEXT,
    closed_at INTEGER,
    closed_by TEXT,
    snoozed_until INTEGER,
    dedupe_key TEXT UNIQUE,
    updated_at INTEGER NOT NULL,
    details TEXT DEFAULT '',
    domain TEXT NOT NULL DEFAULT 'business' CHECK (domain IN ('business','personal')),
    project_id INTEGER,
    importance TEXT NOT NULL DEFAULT 'normal' CHECK (importance IN ('low','normal','high')),
    assignee TEXT DEFAULT 'me',
    depends_on TEXT DEFAULT '[]',
    due_suggested INTEGER NOT NULL DEFAULT 0
);
INSERT INTO tasks_v4(id, kind, title, description, person_name, person_jid, chat_jid, chat_name, client, project,
    source_message_ids, quote, created_at, waiting_since, due_at, due_text, priority, confidence, status, origin,
    manual_lock, resolution_hint, resolved_by_message_id, closed_at, closed_by, snoozed_until, dedupe_key, updated_at, details)
SELECT id, kind, title, description, person_name, person_jid, chat_jid, chat_name, client, project,
    source_message_ids, quote, created_at, waiting_since, due_at, due_text, priority, confidence, status, origin,
    manual_lock, resolution_hint, resolved_by_message_id, closed_at, closed_by, snoozed_until, dedupe_key, updated_at,
    COALESCE(details, '')
FROM tasks;
DROP TABLE tasks;
ALTER TABLE tasks_v4 RENAME TO tasks;
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status, kind);
CREATE INDEX IF NOT EXISTS idx_tasks_chat ON tasks(chat_jid);
CREATE INDEX IF NOT EXISTS idx_tasks_project ON tasks(project_id);

CREATE TABLE IF NOT EXISTS task_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL,
    ts INTEGER NOT NULL,
    actor TEXT NOT NULL,
    field TEXT NOT NULL,
    old TEXT,
    new TEXT,
    message_id TEXT
);
CREATE INDEX IF NOT EXISTS idx_task_history ON task_history(task_id);

-- per chat: business / personal and the role of the other side
CREATE TABLE IF NOT EXISTS chat_profile (
    chat_jid TEXT PRIMARY KEY,
    domain TEXT NOT NULL DEFAULT 'unknown' CHECK (domain IN ('business','personal','unknown')),
    role TEXT NOT NULL DEFAULT '',
    confirmed INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS projects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    client_name TEXT DEFAULT '',
    address TEXT DEFAULT '',
    keywords TEXT DEFAULT '[]',
    stage TEXT DEFAULT '',
    stage_source TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'suggested' CHECK (status IN ('suggested','active','paused','done','rejected')),
    max_revision_rounds INTEGER,
    notes TEXT DEFAULT '',
    origin TEXT NOT NULL DEFAULT 'auto',
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS project_chats (
    project_id INTEGER NOT NULL,
    chat_jid TEXT NOT NULL,
    role TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'suggested' CHECK (status IN ('suggested','confirmed','rejected')),
    reason TEXT DEFAULT '',
    created_at INTEGER NOT NULL,
    PRIMARY KEY (project_id, chat_jid)
);
CREATE INDEX IF NOT EXISTS idx_project_chats_chat ON project_chats(chat_jid);

CREATE TABLE IF NOT EXISTS plan_rounds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL,
    plan_set TEXT NOT NULL,
    round_no INTEGER NOT NULL,
    chat_jid TEXT NOT NULL,
    delivered_at INTEGER NOT NULL,
    delivered_message_id TEXT,
    filename TEXT DEFAULT '',
    approved_at INTEGER,
    approved_message_id TEXT,
    final INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_plan_rounds ON plan_rounds(project_id, plan_set);
CREATE INDEX IF NOT EXISTS idx_plan_rounds_chat ON plan_rounds(chat_jid);

CREATE TABLE IF NOT EXISTS design_changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER,
    chat_jid TEXT NOT NULL,
    space TEXT DEFAULT '',
    plan_set TEXT DEFAULT '',
    item TEXT DEFAULT '',
    request TEXT NOT NULL,
    requested_by TEXT DEFAULT '',
    requested_at INTEGER NOT NULL,
    source_message_id TEXT,
    round_id INTEGER,
    status TEXT NOT NULL DEFAULT 'requested' CHECK (status IN ('requested','approved','done','superseded',
        'rejected','needs_clarification')),
    contradicts_id INTEGER,
    after_approval INTEGER NOT NULL DEFAULT 0,
    scope_risk TEXT DEFAULT '',
    confidence REAL NOT NULL DEFAULT 0.6,
    origin TEXT NOT NULL DEFAULT 'auto',
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    UNIQUE (chat_jid, source_message_id, item)
);
CREATE INDEX IF NOT EXISTS idx_design_changes ON design_changes(project_id, status);
CREATE INDEX IF NOT EXISTS idx_design_changes_chat ON design_changes(chat_jid);

CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER,
    chat_jid TEXT NOT NULL,
    subject TEXT DEFAULT '',
    text TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'decision' CHECK (kind IN ('decision','selection','approval')),
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','superseded','rejected')),
    decided_by TEXT DEFAULT '',
    source_message_id TEXT,
    ts INTEGER NOT NULL,
    superseded_by INTEGER,
    origin TEXT NOT NULL DEFAULT 'auto',
    created_at INTEGER NOT NULL,
    UNIQUE (chat_jid, source_message_id, subject)
);
CREATE INDEX IF NOT EXISTS idx_decisions_chat ON decisions(chat_jid);

CREATE TABLE IF NOT EXISTS finance_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER,
    chat_jid TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('quote_in','quote_out','payment_due','payment_reported','order',
        'delivery','installation')),
    counterparty TEXT DEFAULT '',
    subject TEXT DEFAULT '',
    amount REAL,
    currency TEXT DEFAULT 'ILS',
    vat TEXT DEFAULT '',
    due_at INTEGER,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','done','cancelled','superseded')),
    version INTEGER NOT NULL DEFAULT 1,
    quote TEXT DEFAULT '',
    source_message_id TEXT,
    ts INTEGER NOT NULL,
    domain TEXT NOT NULL DEFAULT 'business',
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    UNIQUE (chat_jid, source_message_id, kind)
);
CREATE INDEX IF NOT EXISTS idx_finance_chat ON finance_items(chat_jid);
CREATE INDEX IF NOT EXISTS idx_finance_kind ON finance_items(kind, status);

CREATE TABLE IF NOT EXISTS doc_meta (
    message_id TEXT NOT NULL,
    chat_jid TEXT NOT NULL,
    doc_type TEXT NOT NULL,
    plan_set TEXT DEFAULT '',
    version TEXT DEFAULT '',
    sender TEXT DEFAULT '',
    ts INTEGER,
    PRIMARY KEY (message_id, chat_jid)
);

CREATE TABLE IF NOT EXISTS personal_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_jid TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL CHECK (kind IN ('bring','pickup_change','package','birthday','appointment','errand','payment')),
    text TEXT NOT NULL,
    due_at INTEGER,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','done','dismissed')),
    quote TEXT DEFAULT '',
    source_message_id TEXT,
    created_at INTEGER NOT NULL,
    UNIQUE (chat_jid, source_message_id, kind)
);
CREATE INDEX IF NOT EXISTS idx_personal_chat ON personal_items(chat_jid);

CREATE TABLE IF NOT EXISTS shopping_list (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item TEXT NOT NULL,
    done INTEGER NOT NULL DEFAULT 0,
    added_at INTEGER NOT NULL,
    done_at INTEGER
);

CREATE TABLE IF NOT EXISTS meeting_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER,
    event_id INTEGER,
    title TEXT DEFAULT '',
    summary TEXT NOT NULL,
    data TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','applied','discarded')),
    created_at INTEGER NOT NULL
);

ALTER TABLE notifications ADD COLUMN level TEXT DEFAULT 'high';
ALTER TABLE notifications ADD COLUMN data TEXT DEFAULT '';
