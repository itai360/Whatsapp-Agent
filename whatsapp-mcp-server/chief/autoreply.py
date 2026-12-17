"""The owner's automatic replies are not promises and not answers.

WhatsApp Business sends an away / greeting message for her ("ההודעה התקבלה מחוץ לשעות הפעילות...") and she may
paste the same saved reply to many people. Such a message must never open "you promised" items, never count as
her answer to a client and never close a promise. Two signals, both local (no AI):

* the text says it is automatic: "מחוץ לשעות הפעילות", "הודעה אוטומטית", "ההודעה התקבלה", "out of office", ...
* the very same text (30+ characters) went from her to 3 or more different chats - a template.

When a template is recognised late (the third time it is sent), what the earlier copies did is undone: items they
opened are dismissed, a client's request they turned into a "promise" goes back to waiting for her answer, and a
request they "answered" in the last two weeks is reopened. Items she touched herself are never changed.
"""

from __future__ import annotations

import json
import re

from .hebrew import to
from .timeutil import now_ts

AUTO_PHRASES = re.compile(
    r"(מחוץ ל?שעות (?:ה)?(?:פעילות|עבודה)|בשעות (?:ה)?פעילות|שעות (?:ה)?פעילות(?: של)?|הודעה אוטומטית|"
    r"מענה אוטומטי|תגובה אוטומטית|ההודעה (?:שלך |שלכם )?התקבלה|הודעתך התקבלה|הודעתכם התקבלה|פנייתך התקבלה|"
    r"פנייתכם התקבלה|out of (?:the )?office|auto(?:matic|-)? ?reply|automated (?:message|reply)|"
    r"outside (?:of )?(?:our )?(?:business|working|office) hours|thank(?:s| you) for (?:contacting|reaching out))",
    re.IGNORECASE)
MIN_TEMPLATE_LEN = 30
TEMPLATE_CHATS = 3
REOPEN_WITHIN = 14 * 86400
SWEEP_DAYS = 60
QUOTE_WORDS = re.compile(r"(הצעת מחיר|הצעה|כמה (?:זה )?עולה|מחיר|תמחור|quote|pricing|price|estimate)", re.IGNORECASE)


def says_automatic(text: str) -> bool:
    return bool(AUTO_PHRASES.search(text or ""))


class AutoReplies:
    def __init__(self, db, tasks):
        self.db = db
        self.tasks = tasks
        self._known: set[str] = set()

    def is_auto(self, text: str) -> bool:
        """For an outgoing message of the owner."""
        t = (text or "").strip()
        if not t:
            return False
        if t in self._known or says_automatic(t):
            return True
        if len(t) < MIN_TEMPLATE_LEN:
            return False
        n = self.db.scalar("SELECT COUNT(DISTINCT chat_jid) FROM messages WHERE is_from_me = 1 AND content = ?", (t,), 0)
        if n >= TEMPLATE_CHATS:
            self._known.add(t)
            return True
        return False

    def undo(self, text: str) -> int:
        """Undo what earlier copies of this automatic text did. Returns the number of items changed."""
        t = (text or "").strip()
        rows = self.db.query("SELECT id, chat_jid FROM messages WHERE is_from_me = 1 AND content = ?", (t,))
        changed = 0
        for r in rows:
            changed += self._undo_message(r["id"], r["chat_jid"])
        return changed

    def _undo_message(self, mid: str, chat_jid: str) -> int:
        ts = now_ts()
        changed = 0
        like = f'%"{mid}"%'
        for row in self.db.query(
                "SELECT * FROM tasks WHERE chat_jid = ? AND source_message_ids LIKE ? AND manual_lock = 0 "
                "AND kind IN ('commitment','client_wait','followup','quote','invoice') "
                "AND status NOT IN ('done','dismissed','cancelled')", (chat_jid, like)):
            ids = [i for i in json.loads(row["source_message_ids"] or "[]") if i != mid]
            if row["kind"] == "commitment" and ids:
                # a client's request that the automatic reply turned into "you promised": back to waiting for her
                kind = "quote" if QUOTE_WORDS.search(row["quote"] or "") else "followup"
                who = row["person_name"] or row["chat_name"]
                title = (f"הצעת מחיר {to(who)}: " if kind == "quote" else f"לענות {to(who)}: ") + _short(row["quote"], 60)
                since = self.db.scalar("SELECT MIN(ts) FROM messages WHERE chat_jid = ? AND id IN "
                                       f"({','.join('?' * len(ids))})", (chat_jid, *ids), None) or row["waiting_since"]
                self.tasks.history(row["id"], "auto", "kind", "commitment", kind, mid)
                self.db.execute(
                    "UPDATE tasks SET kind = ?, status = 'waiting_on_me', title = ?, source_message_ids = ?, "
                    "waiting_since = ?, due_at = NULL, due_text = '', updated_at = ? WHERE id = ?",
                    (kind, title[:200], json.dumps(ids), since, ts, row["id"]))
            elif ids and row["kind"] in ("followup", "quote", "client_wait", "invoice"):
                self.db.execute("UPDATE tasks SET source_message_ids = ?, updated_at = ? WHERE id = ?",
                                (json.dumps(ids), ts, row["id"]))
            else:
                self.tasks.history(row["id"], "auto", "status", row["status"], "dismissed", mid)
                self.db.execute(
                    "UPDATE tasks SET status = 'dismissed', closed_at = ?, closed_by = 'auto', "
                    "resolution_hint = 'הודעה אוטומטית', updated_at = ? WHERE id = ?", (ts, ts, row["id"]))
                self.db.execute("UPDATE reminders SET status = 'cancelled' WHERE task_id = ? AND status = 'pending'",
                                (row["id"],))
            changed += 1
        # requests the automatic reply "answered" / promises it "fulfilled": open again (recent ones only)
        for row in self.db.query(
                "SELECT * FROM tasks WHERE chat_jid = ? AND resolved_by_message_id = ? AND closed_by = 'auto' "
                "AND status = 'done' AND manual_lock = 0 AND waiting_since >= ?", (chat_jid, mid, ts - REOPEN_WITHIN)):
            status = "open" if row["kind"] in ("commitment", "invoice", "task") else (
                "waiting_on_me" if row["kind"] in ("followup", "quote") else row["status"])
            if status == "done":
                continue
            self.tasks.history(row["id"], "auto", "status", "done", status, mid)
            self.db.execute(
                "UPDATE tasks SET status = ?, closed_at = NULL, closed_by = NULL, resolved_by_message_id = NULL, "
                "resolution_hint = '', updated_at = ? WHERE id = ?", (status, ts, row["id"]))
            changed += 1
        return changed

    def sweep(self) -> int:
        """Once after an upgrade: find automatic replies already in the database and undo their items."""
        since = now_ts() - SWEEP_DAYS * 86400
        texts = {r["content"].strip() for r in self.db.query(
            "SELECT content, COUNT(DISTINCT chat_jid) AS n FROM messages WHERE is_from_me = 1 AND ts >= ? "
            "AND length(content) >= ? GROUP BY content HAVING n >= ?", (since, MIN_TEMPLATE_LEN, TEMPLATE_CHATS))}
        for r in self.db.query("SELECT DISTINCT content FROM messages WHERE is_from_me = 1 AND ts >= ? AND content != ''",
                               (since,)):
            if says_automatic(r["content"]):
                texts.add(r["content"].strip())
        self._known |= {t for t in texts if t}
        return sum(self.undo(t) for t in texts if t)


def _short(text: str, n: int) -> str:
    t = re.sub(r"\s+", " ", text or "").strip()
    return t if len(t) <= n else t[: n - 1] + "…"

