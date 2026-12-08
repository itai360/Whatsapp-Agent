"""Persistent conversational state and interactive menus.

The state survives restarts (conv_state table). Menus are stored with the
entities they point at, so "2" always means the item that was shown as 2 -
even if the underlying list changed since. Old menus expire; a reply that
quotes an old menu message is resolved against that menu, and the action
re-checks the entity before acting.
"""

from __future__ import annotations

import json
import re
import secrets
from dataclasses import asdict, dataclass, field
from typing import Any

from .db import Database
from .timeutil import now_ts

MENU_TTL = 6 * 3600

APPROVAL_CODE = re.compile(r"((?:ת?אשר(?:י)?|אישור|מאשרת?|approve|ok)\s*(?:שליחה|send)?\*?\s*[:\-]?\s*)\d{4,8}",
                           re.I)  # redacted from stored turns


@dataclass
class MenuItem:
    label: str
    action: str
    args: dict = field(default_factory=dict)
    ver: int | None = None  # entity updated_at when shown (staleness check)


@dataclass
class Menu:
    id: str
    kind: str
    title: str
    items: list[MenuItem]
    context: dict
    created_at: int
    expires_at: int
    superseded: bool = False
    message_id: str = ""

    def item(self, n: int) -> MenuItem | None:
        if n == -1 and self.items:
            return self.items[-1]
        if 1 <= n <= len(self.items):
            return self.items[n - 1]
        return None

    @property
    def expired(self) -> bool:
        return now_ts() >= self.expires_at


@dataclass
class ConvState:
    focus_type: str = ""  # task | chat | approval | list
    focus_id: str = ""
    focus_label: str = ""
    focus_chat: str = ""
    last_list: dict = field(default_factory=dict)  # {"kind":..., "args":..., "offset":..}
    menu_stack: list[str] = field(default_factory=list)
    pending: dict = field(default_factory=dict)  # {"action":..., "expires":..., ...}
    elevated_until: int = 0
    continuation: list[str] = field(default_factory=list)
    last_menu_id: str = ""

    def set_focus(self, typ: str, ident: Any, label: str = "", chat: str = "") -> None:
        self.focus_type, self.focus_id, self.focus_label, self.focus_chat = typ, str(ident), label, chat

    def clear_focus(self) -> None:
        self.focus_type = self.focus_id = self.focus_label = self.focus_chat = ""

    @property
    def elevated(self) -> bool:
        return self.elevated_until > now_ts()

    def pending_action(self) -> dict:
        if self.pending and self.pending.get("expires", 0) > now_ts():
            return self.pending
        self.pending = {}
        return {}


class Conversation:
    def __init__(self, db: Database):
        self.db = db

    # -- state ------------------------------------------------------------------------
    def load(self) -> ConvState:
        row = self.db.one("SELECT state FROM conv_state WHERE id = 1")
        if not row:
            return ConvState()
        try:
            data = json.loads(row[0])
            return ConvState(**{k: v for k, v in data.items() if k in ConvState.__dataclass_fields__})
        except (ValueError, TypeError):
            return ConvState()

    def save(self, st: ConvState) -> None:
        self.db.execute(
            "INSERT INTO conv_state(id, state, updated_at) VALUES (1, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET state = excluded.state, updated_at = excluded.updated_at",
            (json.dumps(asdict(st), ensure_ascii=False), now_ts()),
        )

    # -- menus ------------------------------------------------------------------------
    def create_menu(self, kind: str, title: str, items: list[MenuItem], context: dict | None = None,
                    ttl: int = MENU_TTL) -> Menu:
        ts = now_ts()
        m = Menu(secrets.token_hex(6), kind, title, items, context or {}, ts, ts + ttl)
        self.db.execute("UPDATE menus SET superseded = 1 WHERE superseded = 0")
        self.db.execute(
            "INSERT INTO menus(id, kind, title, items, context, created_at, expires_at) VALUES (?,?,?,?,?,?,?)",
            (m.id, kind, title, json.dumps([asdict(i) for i in items], ensure_ascii=False),
             json.dumps(m.context, ensure_ascii=False), ts, m.expires_at),
        )
        self.db.execute("DELETE FROM menus WHERE expires_at < ?", (ts - 86400,))
        return m

    def attach_message(self, menu_id: str, message_id: str) -> None:
        if menu_id and message_id:
            self.db.execute("UPDATE menus SET message_id = ? WHERE id = ?", (message_id, menu_id))

    def _row(self, r) -> Menu:
        items = [MenuItem(**i) for i in json.loads(r["items"])]
        return Menu(r["id"], r["kind"], r["title"] or "", items, json.loads(r["context"] or "{}"), r["created_at"],
                    r["expires_at"], bool(r["superseded"]), r["message_id"] or "")

    def menu(self, menu_id: str) -> Menu | None:
        r = self.db.one("SELECT * FROM menus WHERE id = ?", (menu_id,))
        return self._row(r) if r else None

    def menu_by_message(self, message_id: str) -> Menu | None:
        r = self.db.one("SELECT * FROM menus WHERE message_id = ?", (message_id,))
        return self._row(r) if r else None

    def latest_menu(self) -> Menu | None:
        r = self.db.one("SELECT * FROM menus WHERE superseded = 0 ORDER BY created_at DESC LIMIT 1")
        return self._row(r) if r else None

    # -- turns (short conversational memory for the AI agent) ---------------------------------
    def add_turn(self, role: str, text: str, inbound_id: str = "", intent: str = "") -> None:
        text = APPROVAL_CODE.sub(r"\1******", text or "")
        self.db.execute("INSERT INTO assistant_turns(ts, role, text, inbound_id, intent) VALUES (?,?,?,?,?)",
                        (now_ts(), role, text[:4000], inbound_id, intent))
        self.db.execute("DELETE FROM assistant_turns WHERE id NOT IN (SELECT id FROM assistant_turns ORDER BY id DESC LIMIT 40)")

    def recent_turns(self, n: int = 8, max_age: int = 6 * 3600) -> list[dict]:
        rows = self.db.query("SELECT role, text, ts FROM assistant_turns WHERE ts >= ? ORDER BY id DESC LIMIT ?",
                             (now_ts() - max_age, n))
        return [dict(r) for r in reversed(rows)]

    # -- idempotency -------------------------------------------------------------------------------
    def mark_processed(self, inbound_id: str, channel: str) -> bool:
        """Returns False if this inbound message was already handled."""
        if not inbound_id:
            return True
        cur = self.db.execute("INSERT OR IGNORE INTO processed_inbound(id, channel, ts) VALUES (?,?,?)",
                              (inbound_id, channel, now_ts()))
        return cur.rowcount == 1
