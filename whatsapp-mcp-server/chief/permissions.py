"""Per-chat permission policies and the deletion machinery behind them.

Policies (same values as the Go bridge):
  hidden      - the agent does not see the chat at all (default for new chats)
  read_only   - stored, indexed, summarised; the agent may never send there
  read_send   - like read_only, plus sending after explicit owner approval
  never_store - nothing is stored; existing data (and everything derived from
                it) is deleted

Enforcement happens in three places:
  1. the bridge drops content of non-readable chats at ingestion and refuses
     to download their media or send to them (whatsapp-bridge/ingest.go, api.go)
  2. every query in chief.store / chief.search joins on the policy at read time
     (`visible_sql`), so a chat hidden a second ago is already invisible
  3. changing a chat to hidden/never_store purges derived data (search index,
     transcripts, extracted tasks, caches, menus, conversation context)
"""

from __future__ import annotations

import hashlib
import logging
import shutil
from dataclasses import dataclass
from pathlib import Path

from .audit import Audit
from .db import Database
from .timeutil import now_ts

log = logging.getLogger("chief.permissions")

POLICIES = ("hidden", "read_only", "read_send", "never_store")
READABLE = ("read_only", "read_send")
RANK = {"never_store": 0, "hidden": 1, "read_only": 2, "read_send": 3}
LABELS_HE = {
    "hidden": "מוסתר",
    "read_only": "קריאה בלבד",
    "read_send": "קריאה ושליחה",
    "never_store": "לא לשמור",
}


# what the owner told the assistant herself (meeting summaries) - not a chat, always hers to see
OWNER_NOTES = "owner:notes"


def visible_sql(col: str, default_policy: str) -> str:
    """SQL predicate: chat `col` is readable by the agent. `default_policy` is
    validated in config to be one of the fixed policy names, so inlining it
    is safe."""
    assert default_policy in POLICIES
    return (
        f"({col} = '{OWNER_NOTES}' OR COALESCE((SELECT p.policy FROM chat_policy p WHERE p.jid = {col}), "
        f"'{default_policy}') IN ('read_only','read_send'))"
    )


# every table keyed by chat_jid that holds data derived from a chat's messages
DERIVED_BY_CHAT = ("chat_profile", "project_chats", "plan_rounds", "design_changes", "decisions", "finance_items",
                   "doc_meta", "personal_items", "snd_links", "leads")


def chat_media_dir(media_dir: Path, chat_jid: str) -> Path:
    # must match chatDirName() in whatsapp-bridge/media.go
    return media_dir / hashlib.sha256(chat_jid.encode()).hexdigest()[:16]


@dataclass
class ChatRow:
    jid: str
    name: str
    policy: str
    explicit: bool
    is_group: bool
    last_ts: int


class Permissions:
    def __init__(self, db: Database, audit: Audit, media_dir: Path, default_policy: str = "hidden"):
        self.db = db
        self.audit = audit
        self.media_dir = Path(media_dir)
        self.default_policy = default_policy
        self.on_change = None  # callback(jid, old, new) - set by the service (bridge reload, reindex)

    def vis(self, col: str) -> str:
        return visible_sql(col, self.default_policy)

    # -- read -------------------------------------------------------------------
    def get(self, jid: str) -> str:
        if jid == OWNER_NOTES:
            return "read_only"
        row = self.db.one("SELECT policy FROM chat_policy WHERE jid = ?", (jid,))
        return row[0] if row else self.default_policy

    def is_readable(self, jid: str) -> bool:
        return self.get(jid) in READABLE

    def can_send(self, jid: str) -> bool:
        return self.get(jid) == "read_send"

    def list_chats(self, policy: str | None = None, only_new: bool = False, query: str = "",
                   limit: int = 50, offset: int = 0) -> list[ChatRow]:
        where, params = ["1=1"], []
        if only_new:
            where.append("p.jid IS NULL")
        if policy:
            if policy == self.default_policy:
                where.append("(p.policy = ? OR p.jid IS NULL)")
            else:
                where.append("p.policy = ?")
            params.append(policy)
        if query:
            where.append("(c.name LIKE ? OR c.jid LIKE ?)")
            params += [f"%{query}%", f"%{query}%"]
        rows = self.db.query(
            f"""SELECT c.jid, COALESCE(NULLIF(c.name,''), c.jid) AS name, p.policy, p.jid IS NOT NULL AS explicit,
                       COALESCE(c.is_group, c.jid LIKE '%@g.us') AS is_group,
                       COALESCE(c.last_ts, CAST(strftime('%s', substr(c.last_message_time,1,19)) AS INTEGER), 0) AS last_ts
                FROM chats c LEFT JOIN chat_policy p ON p.jid = c.jid
                WHERE {' AND '.join(where)}
                ORDER BY last_ts DESC LIMIT ? OFFSET ?""",
            (*params, limit, offset),
        )
        return [ChatRow(r["jid"], r["name"], r["policy"] or self.default_policy, bool(r["explicit"]),
                        bool(r["is_group"]), r["last_ts"] or 0) for r in rows]

    def count_new_chats(self) -> int:
        return self.db.scalar(
            "SELECT COUNT(1) FROM chats c LEFT JOIN chat_policy p ON p.jid = c.jid WHERE p.jid IS NULL", (), 0
        )

    def find_chats(self, name: str, limit: int = 8) -> list[ChatRow]:
        """Owner-facing lookup for permission commands (includes hidden chats -
        only ever shown to the owner, never passed to the AI model)."""
        name = name.strip().strip('"\'')
        if not name:
            return []
        exact = self.list_chats(query=name, limit=limit)
        if exact:
            return exact
        digits = "".join(ch for ch in name if ch.isdigit())
        if len(digits) >= 6:
            return self.list_chats(query=digits[-9:], limit=limit)
        # try each word
        out: dict[str, ChatRow] = {}
        for w in name.split():
            if len(w) >= 2:
                for r in self.list_chats(query=w, limit=limit):
                    out[r.jid] = r
        return list(out.values())[:limit]

    # -- write ------------------------------------------------------------------
    def is_widening(self, jid: str, new: str) -> bool:
        return new in READABLE and RANK[new] > RANK[self.get(jid)]

    def set(self, jid: str, policy: str, actor: str = "owner") -> str:
        if policy not in POLICIES:
            raise ValueError(f"unknown policy {policy}")
        old = self.get(jid)
        self.db.execute(
            "INSERT INTO chat_policy(jid, policy, updated_at, updated_by) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(jid) DO UPDATE SET policy = excluded.policy, updated_at = excluded.updated_at, "
            "updated_by = excluded.updated_by",
            (jid, policy, now_ts(), actor),
        )
        self.audit.log(actor, "permission.set", jid, {"from": old, "to": policy})
        if policy == "never_store":
            self.purge_chat(jid, delete_raw=True, actor=actor)
        elif policy == "hidden" and old != "hidden":
            self.purge_chat(jid, delete_raw=False, actor=actor)
        if self.on_change:
            try:
                self.on_change(jid, old, policy)
            except Exception:
                log.exception("permission change hook failed")
        return old

    def purge_chat(self, jid: str, delete_raw: bool, actor: str = "owner") -> dict:
        """Delete everything derived from a chat (and the raw messages and media
        files when delete_raw). WhatsApp itself and other linked devices keep
        their copies - we can only delete what this system stored."""
        counts: dict[str, int] = {}
        with self.db.tx() as c:
            counts["index"] = c.execute("DELETE FROM search_fts WHERE chat_jid = ?", (jid,)).rowcount
            counts["media_index"] = c.execute("DELETE FROM media_index WHERE chat_jid = ?", (jid,)).rowcount
            task_ids = [r[0] for r in c.execute("SELECT id FROM tasks WHERE chat_jid = ? OR person_jid = ?", (jid, jid))]
            if task_ids:
                q = ",".join("?" * len(task_ids))
                c.execute(f"DELETE FROM reminders WHERE task_id IN ({q})", task_ids)
                c.execute(f"DELETE FROM notifications WHERE task_id IN ({q})", task_ids)
                c.execute(f"DELETE FROM task_history WHERE task_id IN ({q})", task_ids)
            counts["tasks"] = c.execute("DELETE FROM tasks WHERE chat_jid = ? OR person_jid = ?", (jid, jid)).rowcount
            c.execute("DELETE FROM reminders WHERE chat_jid = ?", (jid,))
            c.execute("DELETE FROM notifications WHERE chat_jid = ?", (jid,))
            c.execute("DELETE FROM llm_cache WHERE chat_jids LIKE ?", (f"%{jid}%",))
            c.execute("DELETE FROM memory WHERE chat_jid = ? OR subject = ?", (jid, jid))
            counts["calendar_events"] = c.execute("DELETE FROM calendar_events WHERE chat_jid = ?", (jid,)).rowcount
            # chief-of-staff data derived from this chat (migration 004)
            for table in DERIVED_BY_CHAT:
                n = c.execute(f"DELETE FROM {table} WHERE chat_jid = ?", (jid,)).rowcount
                if n:
                    counts[table] = n
            c.execute("DELETE FROM menus WHERE items LIKE ? OR context LIKE ?", (f"%{jid}%", f"%{jid}%"))
            c.execute(
                "UPDATE approvals SET status = 'cancelled', decided_at = ?, error = 'chat permission changed' "
                "WHERE (recipient_jid = ? OR media_chat_jid = ?) AND status = 'pending'",
                (now_ts(), jid, jid),
            )
            # Conversation context may quote the chat; drop it rather than risk a leak.
            c.execute("DELETE FROM assistant_turns")
            c.execute("DELETE FROM conv_state")
            if delete_raw:
                counts["messages"] = c.execute("DELETE FROM messages WHERE chat_jid = ?", (jid,)).rowcount
        if delete_raw:
            d = chat_media_dir(self.media_dir, jid)
            if d.exists():
                shutil.rmtree(d, ignore_errors=True)
                counts["media_dir"] = 1
        self.audit.log(actor, "data.purge_chat", jid, {"raw": delete_raw, **counts})
        return counts

    def apply_retention(self, days: int, actor: str = "scheduler") -> int:
        """Delete messages (and derived data) older than `days`. 0 = keep all."""
        if not days:
            return 0
        cutoff = now_ts() - days * 86400
        rows = self.db.query("SELECT id, chat_jid, local_path FROM messages WHERE ts < ?", (cutoff,))
        if not rows:
            return 0
        with self.db.tx() as c:
            c.execute("DELETE FROM search_fts WHERE CAST(ts AS INTEGER) < ?", (cutoff,))
            c.execute(
                "DELETE FROM media_index WHERE EXISTS (SELECT 1 FROM messages m WHERE m.id = media_index.message_id "
                "AND m.chat_jid = media_index.chat_jid AND m.ts < ?)",
                (cutoff,),
            )
            c.execute("DELETE FROM doc_meta WHERE EXISTS (SELECT 1 FROM messages m WHERE m.id = doc_meta.message_id "
                      "AND m.chat_jid = doc_meta.chat_jid AND m.ts < ?)", (cutoff,))
            n = c.execute("DELETE FROM messages WHERE ts < ?", (cutoff,)).rowcount
        for r in rows:
            if r["local_path"]:
                p = (self.media_dir / r["local_path"]).resolve()
                if str(p).startswith(str(self.media_dir.resolve())) and p.is_file():
                    p.unlink(missing_ok=True)
        self.audit.log(actor, "data.retention", "", {"days": days, "messages": n})
        return n

    def wipe_all(self, actor: str = "cli") -> None:
        with self.db.tx() as c:
            for t in ("search_fts", "media_index", "tasks", "reminders", "notifications", "llm_cache", "memory",
                      "menus", "assistant_turns", "conv_state", "approvals", "messages", "assistant_messages",
                      "digest_runs", "contacts_meta", "mock_outbox", "jobs", "calendar_events", "task_history",
                      "projects", "meeting_notes", "shopping_list", *DERIVED_BY_CHAT):
                c.execute(f"DELETE FROM {t}")
        if self.media_dir.exists():
            for child in self.media_dir.iterdir():
                if child.is_dir():
                    shutil.rmtree(child, ignore_errors=True)
                else:
                    child.unlink(missing_ok=True)
        self.audit.log(actor, "data.wipe_all", "")
