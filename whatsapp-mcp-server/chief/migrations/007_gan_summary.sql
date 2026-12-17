-- Kindergarten / school chats: items are collected into one summary instead of a message per item.
-- personal_items gains the kind 'event' (a party, a trip, a pyjama day) and summarized_at (when the item went
-- out in a summary). SQLite cannot change a CHECK constraint, so the table is rebuilt; rows and ids are kept.
CREATE TABLE personal_items_new (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_jid TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL CHECK (kind IN ('bring','pickup_change','package','birthday','appointment','errand','payment',
                                       'event')),
    text TEXT NOT NULL,
    due_at INTEGER,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','done','dismissed')),
    quote TEXT DEFAULT '',
    source_message_id TEXT,
    created_at INTEGER NOT NULL,
    summarized_at INTEGER,
    UNIQUE (chat_jid, source_message_id, kind)
);
INSERT INTO personal_items_new(id, chat_jid, kind, text, due_at, status, quote, source_message_id, created_at, summarized_at)
    SELECT id, chat_jid, kind, text, due_at, status, quote, source_message_id, created_at, created_at FROM personal_items;
DROP TABLE personal_items;
ALTER TABLE personal_items_new RENAME TO personal_items;
CREATE INDEX IF NOT EXISTS idx_personal_chat ON personal_items(chat_jid);
CREATE INDEX IF NOT EXISTS idx_personal_summary ON personal_items(summarized_at, status);
