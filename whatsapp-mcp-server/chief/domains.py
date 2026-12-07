"""Business / personal separation and the role of the other side of a chat.

Every chat has a profile (chat_profile, keyed by chat_jid, purged with the
chat): domain business / personal / unknown and a role (client, supplier,
contractor, family, school, ...). The first guess comes from the chat name
only (never from message content) and is marked unconfirmed; the owner's
choice ("סמני את גן שקד כאישי") is confirmed and never overwritten.

Unknown chats count as business: this is a studio account, and a personal
item that lands in the business list is visible and fixable, while business
work hidden in "personal" could be missed.
"""

from __future__ import annotations

import re

from .db import Database
from .timeutil import now_ts

ROLE_HE = {"client": "לקוח", "supplier": "ספק", "contractor": "קבלן / בעל מקצוע", "family": "משפחה",
           "school": "גן / בית ספר", "friend": "חברים", "": "לא ידוע"}
DOMAIN_HE = {"business": "עסקי", "personal": "אישי", "unknown": "לא סווג"}

_PERSONAL = [
    ("school", r"(גן |גן$|^גן|גננת|הורי|הורים|כיתה|כתה|בית ספר|בי\"ס|צהרון|חוג|ועד הורים|מסיבת סיום)"),
    ("family", r"(משפחה|אמא|אבא|סבתא|סבא|אחים|אחיות|דודה|דוד |בני דודים|💕|❤️|👨‍👩)"),
    ("friend", r"(חברות|חברים|בנות|הבנות|יום הולדת|מסיבה|טיול|ועד בית|בניין|שכנים)"),
]
_BUSINESS = [
    ("contractor", (r"(קבלן|נגר|נגרות|חשמלאי|חשמל|אינסטלטור|אינסטלציה|שיפוצ|צבעי|צבע |גבס|רצף|ריצוף|מסגר|אלומיניום|"
                    r"מיזוג|מזגנים|הנדסאי|מהנדס|מפקח|פועלים|עבודות)")),
    ("supplier", (r"(ספק|תאורה|שיש|קרמיקה|אריחים|ריהוט|רהיטים|וילונות|טפטים|פרקט|מטבחים|ברזים|כלים סניטריים|"
                  r"נירלט|טמבור|אולם תצוגה|showroom|בע\"מ|בעמ|ltd)")),
    ("client", r"(פרויקט|פרוייקט|דירה|דירת|וילה|בית |משרד|שיפוץ|עיצוב|תכנון|לקוח|לקוחה|קומה|פנטהאוז)"),
]


def guess(name: str, is_group: bool = False) -> tuple[str, str]:
    """(domain, role) from a chat name, or ("unknown", "")."""
    n = (name or "").strip()
    # kindergarten / school first ("בית ספר" is not a client's "בית"), then the
    # studio's own vocabulary, then family / friends. "משפחת לוי" alone stays
    # unknown: client groups are often named after the family.
    order = [("personal", _PERSONAL[0])] + [("business", b) for b in _BUSINESS] + [("personal", p) for p in _PERSONAL[1:]]
    for domain, (role, rx) in order:
        if re.search(rx, n, re.I):
            return domain, role
    return "unknown", ""


class Domains:
    def __init__(self, db: Database, store=None):
        self.db = db
        self.store = store

    def profile(self, chat_jid: str) -> dict:
        r = self.db.one("SELECT domain, role, confirmed FROM chat_profile WHERE chat_jid = ?", (chat_jid,))
        if r:
            return {"domain": r["domain"], "role": r["role"], "confirmed": bool(r["confirmed"])}
        name = self.store.chat_name(chat_jid) if self.store else ""
        domain, role = guess(name, chat_jid.endswith("@g.us"))
        if name and domain != "unknown":
            self.db.execute("INSERT OR IGNORE INTO chat_profile(chat_jid, domain, role, confirmed, updated_at) "
                            "VALUES (?,?,?,0,?)", (chat_jid, domain, role, now_ts()))
        return {"domain": domain, "role": role, "confirmed": False}

    def set(self, chat_jid: str, domain: str | None = None, role: str | None = None) -> dict:
        """Owner's decision: confirmed, applied to the chat's open tasks."""
        cur = self.profile(chat_jid)
        domain = domain or (cur["domain"] if cur["domain"] != "unknown" else "business")
        if domain not in ("business", "personal"):
            raise ValueError(domain)
        role = cur["role"] if role is None else role
        if role not in ROLE_HE:
            raise ValueError(role)
        if role in ("family", "school", "friend"):
            domain = "personal"
        elif role in ("client", "supplier", "contractor"):
            domain = "business"
        self.db.execute(
            "INSERT INTO chat_profile(chat_jid, domain, role, confirmed, updated_at) VALUES (?,?,?,1,?) "
            "ON CONFLICT(chat_jid) DO UPDATE SET domain = excluded.domain, role = excluded.role, confirmed = 1, "
            "updated_at = excluded.updated_at", (chat_jid, domain, role, now_ts()))
        self.db.execute("UPDATE tasks SET domain = ? WHERE chat_jid = ? AND status NOT IN ('done','dismissed','cancelled')",
                        (domain, chat_jid))
        status = {"supplier": "waiting_on_supplier", "contractor": "waiting_on_contractor"}.get(role, "waiting_on_client")
        self.db.execute("UPDATE tasks SET status = ? WHERE chat_jid = ? AND kind = 'client_wait' AND status IN "
                        "('waiting_on_client','waiting_on_supplier','waiting_on_contractor')", (status, chat_jid))
        return {"domain": domain, "role": role, "confirmed": True}

    def domain_of(self, chat_jid: str) -> str:
        d = self.profile(chat_jid)["domain"] if chat_jid else "business"
        return "personal" if d == "personal" else "business"
