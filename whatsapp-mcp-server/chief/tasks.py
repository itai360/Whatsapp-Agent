"""Task / follow-up engine.

Kinds:
  followup     - someone is waiting for the owner's answer   (status waiting_on_me)
  quote        - a price-quote request                       (status waiting_on_me)
  commitment   - the owner promised something                (status open)
  client_wait  - the owner waits for someone else: a question she asked, a request
                 to a supplier / contractor / client, or their own promise
                 ("אשלח לך מחר את המידות"). Status by the other side's role:
                 waiting_on_client / waiting_on_supplier / waiting_on_contractor
  invoice      - an invoice the owner should issue           (status open)
  task         - anything else / created manually

Rules:
  * no duplicates: dedupe_key per source message, and new requests in a chat
    that already has an open item of the same kind are merged into it
  * due dates only from explicit text, never invented
  * manual decisions win: once the owner changed a task (manual_lock), the
    automatic resolver never reopens or closes it - it only adds a hint
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from .db import Database
from .timeutil import now_ts

STATUSES = ("open", "in_progress", "waiting_on_me", "waiting_on_client", "waiting_on_supplier", "waiting_on_contractor",
            "blocked", "done", "dismissed", "cancelled", "needs_clarification")
OPEN_STATUSES = ("open", "in_progress", "waiting_on_me", "waiting_on_client", "waiting_on_supplier",
                 "waiting_on_contractor", "blocked", "needs_clarification")
CLOSED_STATUSES = ("done", "dismissed", "cancelled")
WAITING_OTHERS = ("waiting_on_client", "waiting_on_supplier", "waiting_on_contractor")
STATUS_HE = {
    "open": "פתוחה",
    "in_progress": "בטיפול",
    "waiting_on_me": "מחכה לי",
    "waiting_on_client": "מחכה ללקוח",
    "waiting_on_supplier": "מחכה לספק",
    "waiting_on_contractor": "מחכה לקבלן",
    "blocked": "תקועה",
    "done": "הושלמה",
    "dismissed": "נדחתה",
    "cancelled": "בוטלה",
    "needs_clarification": "דורשת בירור",
}
ROLE_STATUS = {"supplier": "waiting_on_supplier", "contractor": "waiting_on_contractor"}
HE_TO_STATUS = {v: k for k, v in STATUS_HE.items()}
HE_TO_STATUS.update({"בוצע": "done", "בוצעה": "done", "טופל": "done", "סגור": "done", "הושלם": "done",
                     "לא רלוונטי": "dismissed", "בטל": "dismissed", "בירור": "needs_clarification"})
KIND_HE = {"followup": "מחכה לתשובה", "quote": "הצעת מחיר", "commitment": "הבטחת", "client_wait": "ממתינה לאחרים",
           "task": "משימה", "invoice": "חשבונית להוצאה"}
PRIORITY_RANK = {"urgent": 0, "high": 1, "normal": 2, "low": 3}
PRIORITY_HE = {"urgent": "דחוף", "high": "גבוהה", "normal": "רגילה", "low": "נמוכה"}


@dataclass
class Task:
    id: int
    kind: str
    title: str
    description: str
    person_name: str
    person_jid: str
    chat_jid: str
    chat_name: str
    client: str
    project: str
    source_message_ids: list[str]
    quote: str
    created_at: int
    waiting_since: int
    due_at: int | None
    due_text: str
    priority: str
    confidence: float
    status: str
    origin: str
    manual_lock: bool
    resolution_hint: str
    closed_at: int | None
    snoozed_until: int | None
    updated_at: int
    details: dict | None = None
    domain: str = "business"
    project_id: int | None = None

    @property
    def is_open(self) -> bool:
        return self.status in OPEN_STATUSES

    def as_dict(self) -> dict[str, Any]:
        d = dict(self.__dict__)
        d["status_he"] = STATUS_HE.get(self.status, self.status)
        return d


def _row(r) -> Task:
    return Task(
        id=r["id"], kind=r["kind"], title=r["title"], description=r["description"] or "",
        person_name=r["person_name"] or "", person_jid=r["person_jid"] or "", chat_jid=r["chat_jid"] or "",
        chat_name=r["chat_name"] or "", client=r["client"] or "", project=r["project"] or "",
        source_message_ids=json.loads(r["source_message_ids"] or "[]"), quote=r["quote"] or "",
        created_at=r["created_at"], waiting_since=r["waiting_since"] or r["created_at"], due_at=r["due_at"],
        due_text=r["due_text"] or "", priority=r["priority"], confidence=r["confidence"], status=r["status"],
        origin=r["origin"], manual_lock=bool(r["manual_lock"]), resolution_hint=r["resolution_hint"] or "",
        closed_at=r["closed_at"], snoozed_until=r["snoozed_until"], updated_at=r["updated_at"],
        details=_details(r), domain=_col(r, "domain", "business") or "business",
        project_id=_col(r, "project_id"),
    )


def _col(r, name: str, default=None):
    try:
        return r[name]
    except (IndexError, KeyError):
        return default


def _details(r) -> dict:
    try:
        raw = r["details"]
    except (IndexError, KeyError):
        return {}
    try:
        return json.loads(raw) if raw else {}
    except ValueError:
        return {}


class Tasks:
    def __init__(self, db: Database, perms=None):
        self.db = db
        self.perms = perms
        self.domains = None  # set by the agent core (domains.Domains): chat -> business / personal, role

    def history(self, task_id: int, actor: str, field: str, old, new, message_id: str = "") -> None:
        if str(old if old is not None else "") == str(new if new is not None else ""):
            return
        self.db.execute("INSERT INTO task_history(task_id, ts, actor, field, old, new, message_id) VALUES (?,?,?,?,?,?,?)",
                        (task_id, now_ts(), actor, field, None if old is None else str(old)[:300],
                         None if new is None else str(new)[:300], message_id))

    def history_of(self, task_id: int) -> list[dict]:
        return [dict(r) for r in self.db.query("SELECT * FROM task_history WHERE task_id = ? ORDER BY id", (task_id,))]

    def _vis(self) -> str:
        # tasks extracted from a chat disappear the moment it stops being readable
        if self.perms is None:
            return "1=1"
        return f"(t.chat_jid IS NULL OR t.chat_jid = '' OR {self.perms.vis('t.chat_jid')})"

    # -- create -------------------------------------------------------------------
    def create(self, title: str, kind: str = "task", *, description: str = "", person_name: str = "",
               person_jid: str = "", chat_jid: str = "", chat_name: str = "", client: str = "", project: str = "",
               source_message_ids: list[str] | None = None, quote: str = "", due_at: int | None = None,
               due_text: str = "", priority: str = "normal", confidence: float = 0.5, status: str | None = None,
               origin: str = "auto", dedupe_key: str | None = None, waiting_since: int | None = None,
               merge: bool = True, details: dict | None = None, domain: str | None = None) -> tuple[int, bool]:
        """Returns (task_id, created). Merges into an existing open item when
        appropriate instead of creating a duplicate."""
        prof = self.domains.profile(chat_jid) if (self.domains and chat_jid) else None
        if status is None:
            status = {"followup": "waiting_on_me", "quote": "waiting_on_me", "client_wait": "waiting_on_client"}.get(kind, "open")
            if kind == "client_wait" and prof:
                status = ROLE_STATUS.get(prof["role"], status)
        if domain is None:
            domain = "personal" if (prof and prof["domain"] == "personal") else "business"
        if domain not in ("business", "personal"):
            raise ValueError("bad domain")
        if status not in STATUSES or priority not in PRIORITY_RANK:
            raise ValueError("bad status/priority")
        ts = now_ts()
        if dedupe_key:
            row = self.db.one("SELECT id FROM tasks WHERE dedupe_key = ?", (dedupe_key,))
            if row:
                return row[0], False
        if merge and chat_jid and kind in ("followup", "quote", "client_wait", "commitment", "invoice"):
            existing = self.db.one(
                f"SELECT * FROM tasks WHERE chat_jid = ? AND kind = ? AND status IN ({','.join('?' * len(OPEN_STATUSES))}) "
                "AND created_at >= ? ORDER BY id DESC LIMIT 1",
                (chat_jid, kind, *OPEN_STATUSES, ts - 7 * 86400),
            )
            if existing:
                t = _row(existing)
                ids = list(dict.fromkeys(t.source_message_ids + (source_message_ids or [])))
                new_prio = min(t.priority, priority, key=lambda p: PRIORITY_RANK[p])
                desc = t.description
                if quote and quote not in (t.quote, desc):
                    desc = (desc + "\n" if desc else "") + quote
                self.db.execute(
                    "UPDATE tasks SET source_message_ids = ?, priority = ?, description = ?, quote = ?, "
                    "due_at = COALESCE(due_at, ?), due_text = CASE WHEN due_at IS NULL THEN ? ELSE due_text END, "
                    "updated_at = ? WHERE id = ?",
                    (json.dumps(ids), new_prio if not t.manual_lock else t.priority, desc[-1500:],
                     quote or t.quote, due_at, due_text, ts, t.id),
                )
                if details:
                    self.merge_details(t.id, details)
                if dedupe_key:
                    # remember the key so the same message never creates a new item later
                    self.db.execute(
                        "INSERT OR IGNORE INTO kv(key, value, updated_at) VALUES (?, ?, ?)",
                        ("dedupe:" + dedupe_key, json.dumps(t.id), ts),
                    )
                return t.id, False
        if dedupe_key and self.db.one("SELECT 1 FROM kv WHERE key = ?", ("dedupe:" + dedupe_key,)):
            return int(self.db.kv_get("dedupe:" + dedupe_key)), False
        cur = self.db.execute(
            """INSERT INTO tasks(kind, title, description, person_name, person_jid, chat_jid, chat_name, client, project,
                   source_message_ids, quote, created_at, waiting_since, due_at, due_text, priority, confidence, status,
                   origin, manual_lock, dedupe_key, updated_at, details, domain)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (kind, title[:200], description[:1500], person_name, person_jid, chat_jid, chat_name, client, project,
             json.dumps(source_message_ids or []), quote[:500], ts, waiting_since or ts, due_at, due_text, priority,
             confidence, status, origin, 1 if origin == "manual" else 0, dedupe_key, ts,
             json.dumps(details or {}, ensure_ascii=False), domain),
        )
        self.history(cur.lastrowid, origin, "created", None, status)
        return cur.lastrowid, True

    # -- read ---------------------------------------------------------------------
    def get(self, task_id: int) -> Task | None:
        r = self.db.one(f"SELECT * FROM tasks t WHERE t.id = ? AND {self._vis()}", (task_id,))
        return _row(r) if r else None

    def list(self, *, statuses: tuple[str, ...] | None = OPEN_STATUSES, kinds: tuple[str, ...] | None = None,
             chat_jid: str | None = None, waiting_longer_than: int | None = None, due_before: int | None = None,
             min_priority: str | None = None, query: str | None = None, include_snoozed: bool = False,
             domain: str | None = None, project_id: int | None = None, limit: int = 50,
             offset: int = 0) -> list[Task]:
        where, params = [self._vis()], []
        if domain:
            where.append("t.domain = ?")
            params.append(domain)
        if project_id is not None:
            where.append("t.project_id = ?")
            params.append(project_id)
        if statuses:
            where.append(f"t.status IN ({','.join('?' * len(statuses))})")
            params += list(statuses)
        if kinds:
            where.append(f"t.kind IN ({','.join('?' * len(kinds))})")
            params += list(kinds)
        if chat_jid:
            where.append("t.chat_jid = ?")
            params.append(chat_jid)
        if waiting_longer_than:
            where.append("t.waiting_since <= ?")
            params.append(now_ts() - waiting_longer_than)
        if due_before:
            where.append("t.due_at IS NOT NULL AND t.due_at <= ?")
            params.append(due_before)
        if min_priority:
            allowed = [p for p, rnk in PRIORITY_RANK.items() if rnk <= PRIORITY_RANK[min_priority]]
            where.append(f"t.priority IN ({','.join('?' * len(allowed))})")
            params += allowed
        if query:
            where.append("(t.title LIKE ? OR t.description LIKE ? OR t.person_name LIKE ? OR t.chat_name LIKE ? "
                         "OR t.client LIKE ? OR t.project LIKE ?)")
            params += [f"%{query}%"] * 6
        if not include_snoozed:
            where.append("(t.snoozed_until IS NULL OR t.snoozed_until <= ?)")
            params.append(now_ts())
        rows = self.db.query(
            f"""SELECT * FROM tasks t WHERE {' AND '.join(where)}
                ORDER BY CASE t.priority WHEN 'urgent' THEN 0 WHEN 'high' THEN 1 WHEN 'normal' THEN 2 ELSE 3 END,
                         CASE WHEN t.due_at IS NULL THEN 1 ELSE 0 END, t.due_at, t.waiting_since
                LIMIT ? OFFSET ?""",
            (*params, limit, offset),
        )
        return [_row(r) for r in rows]

    def counts(self, domain: str | None = None) -> dict[str, int]:
        ts = now_ts()
        open_sql = ",".join(f"'{s}'" for s in OPEN_STATUSES)
        dom = f"AND t.domain = '{domain}'" if domain in ("business", "personal") else ""
        q = lambda extra, p=(): self.db.scalar(  # noqa: E731
            f"SELECT COUNT(1) FROM tasks t WHERE {self._vis()} AND t.status IN ({open_sql}) {dom} "
            f"AND (t.snoozed_until IS NULL OR t.snoozed_until <= {ts}) {extra}", p, 0)
        return {
            "waiting_on_me": q("AND t.kind IN ('followup','quote')"),
            "quotes": q("AND t.kind = 'quote'"),
            "commitments": q("AND t.kind = 'commitment'"),
            "tasks": q("AND t.kind IN ('task','commitment')"),
            "urgent": q("AND t.priority IN ('urgent','high')"),
            "due_soon": q("AND t.due_at IS NOT NULL AND t.due_at <= ?", (ts + 3 * 86400,)),
            "overdue": q("AND t.due_at IS NOT NULL AND t.due_at < ?", (ts,)),
            "waiting_client": q("AND t.kind = 'client_wait'"),
            "waiting_others": q("AND t.kind = 'client_wait'"),
            "personal": q("AND t.domain = 'personal'") if not dom else 0,
            "invoices": q("AND t.kind = 'invoice'"),
            "all_open": q(""),
        }

    # -- update -------------------------------------------------------------------
    def set_status(self, task_id: int, status: str, actor: str = "owner") -> Task | None:
        if status not in STATUSES:
            raise ValueError(status)
        ts = now_ts()
        closed = status in CLOSED_STATUSES
        before = self.get(task_id)
        if before:
            self.history(task_id, actor, "status", before.status, status)
        self.db.execute(
            "UPDATE tasks SET status = ?, manual_lock = CASE WHEN ? = 'owner' THEN 1 ELSE manual_lock END, "
            "closed_at = ?, closed_by = ?, updated_at = ?, snoozed_until = NULL WHERE id = ?",
            (status, actor, ts if closed else None, actor if closed else None, ts, task_id),
        )
        if closed:
            self.db.execute("UPDATE reminders SET status = 'cancelled' WHERE task_id = ? AND status = 'pending'", (task_id,))
        return self.get(task_id)

    def update(self, task_id: int, actor: str = "owner", **fields) -> Task | None:
        allowed = {"title", "description", "due_at", "due_text", "priority", "client", "project", "snoozed_until",
                   "person_name", "kind", "domain", "assignee", "project_id"}
        before = self.get(task_id)
        sets, params = [], []
        for k, v in fields.items():
            if k not in allowed:
                raise ValueError(f"field {k} not editable")
            if k == "priority" and v not in PRIORITY_RANK:
                raise ValueError("bad priority")
            if k == "domain" and v not in ("business", "personal"):
                raise ValueError("bad domain")
            if before and k in ("title", "due_at", "priority", "kind", "domain", "assignee", "project_id"):
                self.history(task_id, actor, k, getattr(before, k, None), v)
            sets.append(f"{k} = ?")
            params.append(v)
        if not sets:
            return self.get(task_id)
        sets += ["updated_at = ?", "manual_lock = CASE WHEN ? = 'owner' THEN 1 ELSE manual_lock END"]
        params += [now_ts(), actor, task_id]
        self.db.execute(f"UPDATE tasks SET {', '.join(sets)} WHERE id = ?", params)
        return self.get(task_id)

    def merge_details(self, task_id: int, new: dict) -> dict:
        """Fill empty detail fields (never overwrite what is already known)."""
        t = self.get(task_id)
        if not t:
            return {}
        merged = dict(t.details or {})
        changed = False
        for k, v in (new or {}).items():
            if v and not merged.get(k):
                merged[k] = v
                changed = True
        if changed:
            self.db.execute("UPDATE tasks SET details = ?, updated_at = ? WHERE id = ?",
                            (json.dumps(merged, ensure_ascii=False), now_ts(), task_id))
        return merged

    def snooze(self, task_id: int, until: int) -> Task | None:
        return self.update(task_id, snoozed_until=until)

    def auto_resolve(self, task_id: int, message_id: str, hint: str) -> bool:
        """Close an automatically detected item because a later message resolved
        it - unless the owner touched it manually, then only leave a hint."""
        t = self.get(task_id)
        if not t or not t.is_open:
            return False
        ts = now_ts()
        if t.manual_lock:
            self.db.execute("UPDATE tasks SET resolution_hint = ?, updated_at = ? WHERE id = ?", (hint, ts, task_id))
            return False
        self.history(task_id, "auto", "status", t.status, "done", message_id)
        self.db.execute(
            "UPDATE tasks SET status = 'done', closed_at = ?, closed_by = 'auto', resolved_by_message_id = ?, "
            "resolution_hint = ?, updated_at = ? WHERE id = ?",
            (ts, message_id, hint, ts, task_id),
        )
        self.db.execute("UPDATE reminders SET status = 'cancelled' WHERE task_id = ? AND status = 'pending'", (task_id,))
        return True

    def convert(self, task_id: int, kind: str, status: str, title: str | None = None, add_message_id: str = "",
                due_at: int | None = None, due_text: str = "", waiting_since: int | None = None) -> bool:
        """Turn an automatically detected item into another kind (e.g. a
        follow-up the owner answered with "I'll send it Thursday" becomes a
        commitment). Keeps the original quote; never touches manual items."""
        t = self.get(task_id)
        if not t or t.manual_lock:
            return False
        ids = list(t.source_message_ids)
        if add_message_id and add_message_id not in ids:
            ids.append(add_message_id)
        self.db.execute(
            "UPDATE tasks SET kind = ?, status = ?, title = COALESCE(?, title), source_message_ids = ?, "
            "due_at = COALESCE(?, due_at), due_text = CASE WHEN ? != '' THEN ? ELSE due_text END, "
            "waiting_since = COALESCE(?, waiting_since), updated_at = ? WHERE id = ?",
            (kind, status, title, json.dumps(ids), due_at, due_text, due_text, waiting_since, now_ts(), task_id))
        return True
