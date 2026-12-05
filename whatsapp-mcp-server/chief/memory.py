"""Conversation memory, kept in three separate kinds:
  preference - stated explicitly by the owner ("תזכור ש...")  -> used in prompts
  fact       - stored data about contacts (client name, project)  -> used in prompts
  inference  - guessed by the AI                                  -> shown, never trusted
Everything is listable ("מה אתה זוכר") and deletable ("שכח ...", "שכח הכל")."""

from __future__ import annotations

from .db import Database
from .timeutil import now_ts

KIND_HE = {"preference": "העדפה", "fact": "עובדה", "inference": "הסקה של ה-AI (לא מאומת)"}


class Memory:
    def __init__(self, db: Database):
        self.db = db

    def add(self, kind: str, text: str, subject: str = "", source: str = "owner", chat_jid: str = "",
            confidence: float | None = None) -> int:
        text = text.strip()[:500]
        row = self.db.one("SELECT id FROM memory WHERE kind = ? AND text = ?", (kind, text))
        if row:
            return row[0]
        cur = self.db.execute(
            "INSERT INTO memory(kind, subject, text, source, chat_jid, confidence, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?)", (kind, subject, text, source, chat_jid, confidence, now_ts(), now_ts()))
        return cur.lastrowid

    def list(self) -> list[dict]:
        return [dict(r) for r in self.db.query("SELECT * FROM memory ORDER BY kind, id")]

    def forget(self, query: str = "") -> int:
        if not query or query in ("הכל", "הכול", "all", "everything"):
            return self.db.execute("DELETE FROM memory").rowcount
        if query.isdigit():
            return self.db.execute("DELETE FROM memory WHERE id = ?", (int(query),)).rowcount
        return self.db.execute("DELETE FROM memory WHERE text LIKE ? OR subject LIKE ?",
                               (f"%{query}%", f"%{query}%")).rowcount

    def preferences_text(self) -> str:
        rows = self.db.query("SELECT text FROM memory WHERE kind IN ('preference','fact') ORDER BY id DESC LIMIT 20")
        return "; ".join(r[0] for r in rows)
