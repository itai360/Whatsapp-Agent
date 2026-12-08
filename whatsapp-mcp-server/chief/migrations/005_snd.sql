-- 005: links between the assistant's tasks and the tasks it created in the owner's SND app (chief/snd.py).
-- Keyed by chat_jid so Permissions.purge_chat removes a chat's links with its other data; the task in
-- SND itself stays there (it is the owner's own app). Holds ids and statuses only - no message text.
CREATE TABLE IF NOT EXISTS snd_links (
    task_id INTEGER PRIMARY KEY,
    chat_jid TEXT NOT NULL DEFAULT '',
    snd_task_id TEXT NOT NULL UNIQUE,
    snd_project_id TEXT,
    local_closed INTEGER NOT NULL DEFAULT 0,
    snd_status TEXT NOT NULL DEFAULT 'open',
    created_at INTEGER NOT NULL,
    synced_at INTEGER
);
CREATE INDEX IF NOT EXISTS snd_links_chat ON snd_links(chat_jid);
