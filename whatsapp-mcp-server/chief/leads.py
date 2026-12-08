"""Leads: a first message from someone who may become a client ("ראיתי את העבודות שלך", "מחפשים מעצבת
לדירה", "קיבלתי את המספר שלך מ...").

Only private chats the owner made readable, only when the chat is not a known client, supplier, family or
school chat and not linked to a project, and only on a first contact. The owner gets an alert with a ready
first reply - a draft that needs her approval code like every other message. Nobody gets an automatic answer.
"""

from __future__ import annotations

import re

from .extraction import short
from .timeutil import now_ts

LEAD = re.compile(
    r"מעוניינ(?:ת|ים)?\s+ב?(?:עיצוב|שירות|ליווי|הצעה|תכנון)|אשמח לשמוע (?:פרטים|על|עוד)|קיבלתי את המספר שלך|"
    r"קיבלתי את הטלפון שלך|הפנו אותי|המליצו (?:עלייך|עליך|לי עלייך)|ראיתי (?:את )?(?:העבודות|הפרויקטים|העמוד|האינסטגרם|"
    r"הפוסט|הדף)|כמה עולה (?:עיצוב|תכנון|ייעוץ|ליווי)|מחפש(?:ת|ים)? מעצב(?:ת)?|מחפש(?:ת|ים)? מישהי (?:ל|ש)|"
    r"ליווי (?:שיפוץ|פרויקט|בשיפוץ)|עיצוב (?:ל)?(?:דירה|בית|משרד|הדירה|הבית)|תכנון (?:ל)?(?:דירה|מטבח|הבית|הדירה)|"
    r"interior design|looking for a designer", re.IGNORECASE)
NOT_LEAD_ROLES = ("client", "supplier", "contractor", "family", "school", "friend")
STATUS_HE = {"new": "חדשה", "contacted": "ענית", "meeting": "נקבעה פגישה", "proposal": "נשלחה הצעה", "won": "נסגר 🎉",
             "lost": "לא נסגר", "dismissed": "לא רלוונטי"}
MAX_PRIOR = 4  # a first contact: at most this many earlier messages in the chat
MAX_AGE = 14 * 86400


def first_reply(name: str) -> str:
    first = (name or "").split(" ")[0]
    return (f"היי{(' ' + first) if first else ''}, תודה שפנית! 🙂\n"
            "אשמח לשמוע קצת על הפרויקט - איפה הנכס, מה הגודל ובאיזה שלב אתם (קנייה, שיפוץ, כניסה)?\n"
            "אם נוח, אפשר לקבוע שיחת היכרות קצרה.")


def call_offer(name: str) -> str:
    first = (name or "").split(" ")[0]
    return (f"היי{(' ' + first) if first else ''}, תודה על הפנייה! "
            "אשמח לשיחת היכרות קצרה כדי להבין את הפרויקט. מתי נוח לך השבוע?")


class Leads:
    def __init__(self, db, perms, store, domains, projects):
        self.db = db
        self.perms = perms
        self.store = store
        self.domains = domains
        self.projects = projects
        self.notifier = None

    # -- per message (an extractor analyzer) ------------------------------------------------
    def process(self, m, text: str) -> None:
        if m.is_group or not text:
            return
        if m.is_from_me:  # she answered: the lead is no longer new
            self.db.execute("UPDATE leads SET status = 'contacted', updated_at = ? WHERE chat_jid = ? AND status = 'new' "
                            "AND ts <= ?", (now_ts(), m.chat_jid, m.ts))
            return
        if not LEAD.search(text) or now_ts() - m.ts > MAX_AGE:
            return
        prof = self.domains.profile(m.chat_jid) if self.domains else {"domain": "unknown", "role": ""}
        if prof["domain"] == "personal" or prof["role"] in NOT_LEAD_ROLES:
            return
        if self.db.one("SELECT 1 FROM project_chats WHERE chat_jid = ? AND status = 'confirmed'", (m.chat_jid,)):
            return
        prior = self.db.scalar("SELECT COUNT(1) FROM messages WHERE chat_jid = ? AND ts < ?", (m.chat_jid, m.ts), 0)
        if prior > MAX_PRIOR:
            return
        name = m.sender_name or m.chat_name
        ts = now_ts()
        cur = self.db.execute(
            "INSERT OR IGNORE INTO leads(chat_jid, name, text, source_message_id, status, ts, created_at, updated_at) "
            "VALUES (?,?,?,?, 'new', ?,?,?)", (m.chat_jid, name, short(text, 400), m.id, m.ts, ts, ts))
        if not cur.rowcount or not self.notifier:
            return
        lid = cur.lastrowid
        self.notifier.add(
            "new_lead", f"🌱 *פנייה חדשה · {name}*\n\"{short(text, 200)}\"", f"lead:{lid}", chat_jid=m.chat_jid,
            level="high",
            data={"items": [["✍️ נסחי תשובה ראשונה", "lead_draft", {"lead_id": lid, "kind": "first"}],
                            ["📞 נסחי הצעה לשיחת היכרות", "lead_draft", {"lead_id": lid, "kind": "call"}],
                            ["🚫 לא ליד", "lead_set", {"lead_id": lid, "status": "dismissed"}]]})

    # -- reading / updating -------------------------------------------------------------------
    def get(self, lid: int) -> dict | None:
        r = self.db.one(f"SELECT * FROM leads l WHERE l.id = ? AND {self.perms.vis('l.chat_jid')}", (lid,))
        return dict(r) if r else None

    def list(self, statuses=("new", "contacted", "meeting", "proposal"), since: int = 0) -> list[dict]:
        marks = ",".join("?" * len(statuses))
        return [dict(r) for r in self.db.query(
            f"SELECT l.* FROM leads l WHERE l.status IN ({marks}) AND l.ts >= ? AND {self.perms.vis('l.chat_jid')} "
            "ORDER BY l.status = 'new' DESC, l.ts DESC LIMIT 50", (*statuses, since))]

    def set_status(self, lid: int, status: str) -> bool:
        if status not in STATUS_HE:
            raise ValueError(status)
        return self.db.execute("UPDATE leads SET status = ?, updated_at = ? WHERE id = ?", (status, now_ts(), lid)).rowcount == 1

    def won(self, lid: int) -> int | None:
        """A won lead becomes a project (the owner confirms the name later)."""
        lead = self.get(lid)
        if not lead:
            return None
        self.set_status(lid, "won")
        if lead["project_id"]:
            return lead["project_id"]
        pid = self.projects.create(f"פרויקט {lead['name']}" if lead["name"] else "פרויקט חדש", client_name=lead["name"],
                                   chat_jid=lead["chat_jid"], origin="lead", reason="ליד שנסגר")
        self.db.execute("UPDATE leads SET project_id = ? WHERE id = ?", (pid, lid))
        if self.domains:
            self.domains.set(lead["chat_jid"], domain="business", role="client")
        return pid
