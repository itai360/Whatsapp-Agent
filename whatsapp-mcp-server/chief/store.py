"""Permission-filtered read access to WhatsApp data.

Ported from upstream whatsapp-mcp-server/whatsapp.py (list_messages,
list_chats, search_contacts, get_contact_chats, get_last_interaction,
get_chat, get_direct_chat_by_contact, get_message_context) with:
  * every query restricted to chats the owner made readable (visible_sql)
  * integer timestamps / indexed columns added by the bridge
  * deleted messages excluded, sender names resolved
Nothing here can read the assistant (self) chat - it lives in a separate
table that only the agent service uses.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .db import Database
from .permissions import Permissions

TS = "COALESCE(m.ts, CAST(strftime('%s', substr(m.timestamp,1,19)) AS INTEGER))"


@dataclass
class Msg:
    id: str
    chat_jid: str
    chat_name: str
    sender_jid: str
    sender_name: str
    content: str
    ts: int
    is_from_me: bool
    is_group: bool
    media_type: str = ""
    filename: str = ""
    mime_type: str = ""
    quoted_id: str = ""
    mentions_me: bool = False
    local_path: str = ""
    extra: dict = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        d = {k: v for k, v in self.__dict__.items() if k != "extra" and v not in ("", None)}
        d.update(self.extra)
        return d

    @property
    def who(self) -> str:
        return "אני" if self.is_from_me else (self.sender_name or self.chat_name)


def _phone_of(jid: str) -> str:
    user = (jid or "").split("@", 1)[0].split(":", 1)[0]
    return user if user.isdigit() else ""


class Store:
    def __init__(self, db: Database, perms: Permissions):
        self.db = db
        self.perms = perms

    # -- helpers ------------------------------------------------------------------
    def _row_to_msg(self, r) -> Msg:
        is_group = (r["chat_jid"] or "").endswith("@g.us")
        sender_name = r["sender_name"] or ""
        if not sender_name and not r["is_from_me"]:
            sender_name = self.contact_name(r["sender_jid"] or r["sender"] or "") if is_group else (r["chat_name"] or "")
        return Msg(
            id=r["id"], chat_jid=r["chat_jid"], chat_name=r["chat_name"] or r["chat_jid"],
            sender_jid=r["sender_jid"] or r["sender"] or "", sender_name=sender_name,
            content=r["content"] or "", ts=r["ts"] or 0, is_from_me=bool(r["is_from_me"]), is_group=is_group,
            media_type=r["media_type"] or "", filename=r["filename"] or "", mime_type=r["mime_type"] or "",
            quoted_id=r["quoted_id"] or "", mentions_me=bool(r["mentions_me"]), local_path=r["local_path"] or "",
        )

    _SELECT = f"""SELECT m.id, m.chat_jid, c.name AS chat_name, m.sender, m.sender_jid, m.sender_name, m.content,
        {TS} AS ts, m.is_from_me, m.media_type, m.filename, m.mime_type, m.quoted_id, m.mentions_me, m.local_path
        FROM messages m LEFT JOIN chats c ON c.jid = m.chat_jid"""

    def contact_name(self, jid: str) -> str:
        if not jid:
            return ""
        row = self.db.one("SELECT display_name FROM contacts_meta WHERE jid = ? AND display_name != ''", (jid,))
        if row:
            return row[0]
        row = self.db.one("SELECT name FROM chats WHERE jid = ? AND name IS NOT NULL AND name != ''", (jid,))
        if row and row[0] != _phone_of(jid):
            return row[0]
        row = self.db.one(
            "SELECT sender_name FROM messages WHERE (sender_jid = ? OR sender = ?) AND sender_name != '' "
            "ORDER BY ts DESC LIMIT 1", (jid, jid)
        )
        if row:
            return row[0]
        return _phone_of(jid) or jid

    def chat_name(self, jid: str) -> str:
        row = self.db.one("SELECT name FROM chats WHERE jid = ?", (jid,))
        return (row[0] if row and row[0] else "") or self.contact_name(jid)

    # -- messages -------------------------------------------------------------------
    def messages(self, chat_jid: str | None = None, since: int | None = None, until: int | None = None,
                 sender_jid: str | None = None, query: str | None = None, from_me: bool | None = None,
                 media_only: bool = False, limit: int = 50, offset: int = 0, newest_first: bool = True,
                 include_deleted: bool = False) -> list[Msg]:
        where = [self.perms.vis("m.chat_jid")]
        params: list[Any] = []
        if not include_deleted:
            where.append("COALESCE(m.deleted,0) = 0")
        if chat_jid:
            where.append("m.chat_jid = ?")
            params.append(chat_jid)
        if since is not None:
            where.append(f"{TS} >= ?")
            params.append(since)
        if until is not None:
            where.append(f"{TS} < ?")
            params.append(until)
        if sender_jid:
            where.append("(m.sender_jid = ? OR m.sender = ? OR m.sender = ?)")
            params += [sender_jid, sender_jid, _phone_of(sender_jid)]
        if query:
            where.append("m.content LIKE ?")
            params.append(f"%{query}%")
        if from_me is not None:
            where.append("m.is_from_me = ?")
            params.append(1 if from_me else 0)
        if media_only:
            where.append("COALESCE(m.media_type,'') != ''")
        order = "DESC" if newest_first else "ASC"
        rows = self.db.query(
            f"{self._SELECT} WHERE {' AND '.join(where)} ORDER BY ts {order} LIMIT ? OFFSET ?",
            (*params, limit, offset),
        )
        return [self._row_to_msg(r) for r in rows]

    def message(self, message_id: str, chat_jid: str | None = None) -> Msg | None:
        where = [self.perms.vis("m.chat_jid"), "m.id = ?"]
        params: list[Any] = [message_id]
        if chat_jid:
            where.append("m.chat_jid = ?")
            params.append(chat_jid)
        r = self.db.one(f"{self._SELECT} WHERE {' AND '.join(where)} LIMIT 1", params)
        return self._row_to_msg(r) if r else None

    def context(self, message_id: str, before: int = 5, after: int = 5, chat_jid: str | None = None) -> dict | None:
        target = self.message(message_id, chat_jid)
        if not target:
            return None
        prev = self.messages(chat_jid=target.chat_jid, until=target.ts, limit=before)
        nxt = self.messages(chat_jid=target.chat_jid, since=target.ts + 1, limit=after, newest_first=False)
        return {"message": target, "before": list(reversed(prev)), "after": nxt}

    def later_messages(self, chat_jid: str, after_ts: int, from_me: bool | None = None, limit: int = 20) -> list[Msg]:
        return self.messages(chat_jid=chat_jid, since=after_ts + 1, from_me=from_me, limit=limit, newest_first=False)

    # -- chats ------------------------------------------------------------------------
    def chats(self, query: str | None = None, limit: int = 20, offset: int = 0, groups: bool | None = None,
              active_since: int | None = None) -> list[dict]:
        where = [self.perms.vis("c.jid")]
        params: list[Any] = []
        if query:
            where.append("(c.name LIKE ? OR c.jid LIKE ?)")
            params += [f"%{query}%", f"%{query}%"]
        if groups is not None:
            where.append("c.jid LIKE '%@g.us'" if groups else "c.jid NOT LIKE '%@g.us'")
        last = "COALESCE(c.last_ts, CAST(strftime('%s', substr(c.last_message_time,1,19)) AS INTEGER), 0)"
        if active_since:
            where.append(f"{last} >= ?")
            params.append(active_since)
        rows = self.db.query(
            f"""SELECT c.jid, c.name, {last} AS last_ts,
                   (SELECT m.content FROM messages m WHERE m.chat_jid = c.jid AND COALESCE(m.deleted,0)=0 ORDER BY m.ts DESC LIMIT 1) AS last_message,
                   (SELECT m.is_from_me FROM messages m WHERE m.chat_jid = c.jid AND COALESCE(m.deleted,0)=0 ORDER BY m.ts DESC LIMIT 1) AS last_is_from_me
                FROM chats c WHERE {' AND '.join(where)} ORDER BY last_ts DESC LIMIT ? OFFSET ?""",
            (*params, limit, offset),
        )
        return [
            {"jid": r["jid"], "name": r["name"] or self.contact_name(r["jid"]), "is_group": r["jid"].endswith("@g.us"),
             "last_ts": r["last_ts"], "last_message": r["last_message"] or "",
             "last_is_from_me": bool(r["last_is_from_me"])}
            for r in rows
        ]

    def chat(self, jid: str) -> dict | None:
        if not self.perms.is_readable(jid):
            return None
        rows = [c for c in self.chats(query=jid, limit=5) if c["jid"] == jid]
        return rows[0] if rows else None

    def find_chat(self, name: str) -> list[dict]:
        """Visible chats matching a person / group name (for the agent)."""
        name = name.strip()
        if not name:
            return []
        res = self.chats(query=name, limit=8)
        if res:
            return res
        out: dict[str, dict] = {}
        for w in name.split():
            if len(w) >= 2:
                for c in self.chats(query=w, limit=8):
                    out[c["jid"]] = c
        meta = self.db.query(
            "SELECT jid FROM contacts_meta WHERE display_name LIKE ? OR client_name LIKE ? OR project LIKE ?",
            (f"%{name}%",) * 3,
        )
        for r in meta:
            c = self.chat(r[0])
            if c:
                out[c["jid"]] = c
        return list(out.values())

    def direct_chat_by_phone(self, phone: str) -> dict | None:
        digits = "".join(ch for ch in phone if ch.isdigit())
        if not digits:
            return None
        for c in self.chats(query=digits, limit=5, groups=False):
            return c
        return None

    def contact_chats(self, jid: str, limit: int = 20) -> list[dict]:
        rows = self.db.query(
            f"""SELECT DISTINCT m.chat_jid FROM messages m
                WHERE (m.sender_jid = ? OR m.sender = ? OR m.chat_jid = ?) AND {self.perms.vis('m.chat_jid')}
                LIMIT ?""",
            (jid, _phone_of(jid), jid, limit),
        )
        return [c for c in (self.chat(r[0]) for r in rows) if c]

    def last_interaction(self, jid: str) -> Msg | None:
        rows = self.db.query(
            f"""{self._SELECT} WHERE (m.sender_jid = ? OR m.sender = ? OR m.chat_jid = ?) AND
                {self.perms.vis('m.chat_jid')} AND COALESCE(m.deleted,0)=0 ORDER BY ts DESC LIMIT 1""",
            (jid, _phone_of(jid), jid),
        )
        return self._row_to_msg(rows[0]) if rows else None

    def search_contacts(self, query: str, limit: int = 20) -> list[dict]:
        q = f"%{query}%"
        rows = self.db.query(
            f"""SELECT c.jid, c.name FROM chats c
                WHERE c.jid NOT LIKE '%@g.us' AND (c.name LIKE ? OR c.jid LIKE ?) AND {self.perms.vis('c.jid')}
                ORDER BY c.name LIMIT ?""",
            (q, q, limit),
        )
        out = [{"jid": r["jid"], "name": r["name"] or "", "phone_number": _phone_of(r["jid"])} for r in rows]
        seen = {o["jid"] for o in out}
        for r in self.db.query(
            "SELECT jid, display_name FROM contacts_meta WHERE display_name LIKE ? OR client_name LIKE ? LIMIT ?",
            (q, q, limit),
        ):
            if r["jid"] not in seen and self.perms.is_readable(r["jid"]):
                out.append({"jid": r["jid"], "name": r["display_name"], "phone_number": _phone_of(r["jid"])})
        return out

    # -- aggregates ---------------------------------------------------------------------
    def activity(self, since: int, limit: int = 15) -> list[dict]:
        rows = self.db.query(
            f"""SELECT m.chat_jid, c.name, COUNT(1) AS n, SUM(CASE WHEN m.is_from_me THEN 0 ELSE 1 END) AS incoming,
                       MAX({TS}) AS last_ts, SUM(COALESCE(m.mentions_me,0)) AS mentions
                FROM messages m LEFT JOIN chats c ON c.jid = m.chat_jid
                WHERE {TS} >= ? AND {self.perms.vis('m.chat_jid')} AND COALESCE(m.deleted,0)=0
                GROUP BY m.chat_jid ORDER BY n DESC LIMIT ?""",
            (since, limit),
        )
        return [
            {"chat_jid": r["chat_jid"], "name": r["name"] or self.contact_name(r["chat_jid"]), "messages": r["n"],
             "incoming": r["incoming"] or 0, "last_ts": r["last_ts"], "mentions": r["mentions"] or 0,
             "is_group": r["chat_jid"].endswith("@g.us")}
            for r in rows
        ]

    def unanswered(self, older_than: int = 0, limit: int = 30, include_groups: bool = False) -> list[dict]:
        """Direct chats whose latest message is incoming (not from me).
        This is the raw signal; chief.extraction decides if it is a real
        request (questions / requests vs. "thanks!")."""
        group_filter = "" if include_groups else "AND c.jid NOT LIKE '%@g.us'"
        rows = self.db.query(
            f"""SELECT c.jid, c.name,
                    (SELECT MAX(ts) FROM messages WHERE chat_jid = c.jid AND is_from_me = 1 AND COALESCE(deleted,0)=0) AS my_last,
                    (SELECT MAX(ts) FROM messages WHERE chat_jid = c.jid AND is_from_me = 0 AND COALESCE(deleted,0)=0) AS their_last
                FROM chats c WHERE {self.perms.vis('c.jid')} {group_filter}""",
        )
        out = []
        for r in rows:
            their, mine = r["their_last"], r["my_last"] or 0
            if their and their > mine and their <= (older_than or 2**40):
                out.append({"chat_jid": r["jid"], "name": r["name"] or self.contact_name(r["jid"]),
                            "since": their, "my_last": mine})
        out.sort(key=lambda x: x["since"])
        return out[:limit]

    def documents(self, since: int | None = None, chat_jid: str | None = None, query: str | None = None,
                  limit: int = 20) -> list[Msg]:
        msgs = self.messages(chat_jid=chat_jid, since=since, media_only=True, limit=limit * 3)
        out = []
        for m in msgs:
            if m.media_type in ("document", "image", "video", "audio"):
                if query and query.lower() not in (m.filename + " " + m.content).lower():
                    continue
                out.append(m)
        return out[:limit]
