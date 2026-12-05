-- 003: invoice details on tasks, calendar event suggestions
ALTER TABLE tasks ADD COLUMN details TEXT DEFAULT '';
CREATE TABLE IF NOT EXISTS calendar_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_jid TEXT DEFAULT '',
    chat_name TEXT DEFAULT '',
    person_name TEXT DEFAULT '',
    title TEXT NOT NULL,
    start_ts INTEGER NOT NULL,
    end_ts INTEGER,
    all_day INTEGER NOT NULL DEFAULT 0,
    location TEXT DEFAULT '',
    quote TEXT DEFAULT '',
    source_message_id TEXT DEFAULT '',
    origin TEXT NOT NULL DEFAULT 'auto',
    status TEXT NOT NULL DEFAULT 'suggested' CHECK (status IN ('suggested','added','dismissed')),
    dedupe_key TEXT UNIQUE,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_calendar_events_status ON calendar_events(status, start_ts);
CREATE INDEX IF NOT EXISTS idx_calendar_events_chat ON calendar_events(chat_jid);
