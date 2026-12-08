-- Phase 5: money direction and exclusions on finance items, and leads (first contact from a possible client).
-- Every row is keyed by chat_jid and purged with the chat (permissions.DERIVED_BY_CHAT).
ALTER TABLE finance_items ADD COLUMN direction TEXT NOT NULL DEFAULT '';  -- in: money to the owner / out: she pays
ALTER TABLE finance_items ADD COLUMN excluded TEXT NOT NULL DEFAULT '';   -- "לא כולל ..." in a quote

CREATE TABLE IF NOT EXISTS leads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_jid TEXT NOT NULL UNIQUE,
    name TEXT DEFAULT '',
    text TEXT NOT NULL,
    source_message_id TEXT,
    status TEXT NOT NULL DEFAULT 'new' CHECK (status IN ('new','contacted','meeting','proposal','won','lost','dismissed')),
    project_id INTEGER,
    ts INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_leads_status ON leads(status);
