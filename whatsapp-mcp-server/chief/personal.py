"""Personal life, kept apart from the studio: what to bring to the kindergarten, pickup changes, packages,
birthdays, appointments and small payments - plus the owner's shopping list.

* Kindergarten / school / family / friends chats (domain "personal") give "bring", "pickup change",
  "birthday" and "payment" items. Packages and appointments are also read from chats that are not business
  chats (a courier, a clinic) - never from a client, supplier or project chat.
* Reminders only from an explicit day in the message: the evening before for things to bring, birthdays and
  appointments; the morning of for pickup changes and payments. Nothing personal appears in the business
  review, a project or a client draft.
* Everything is keyed by chat_jid (purged with the chat) and read through the permission filter. The shopping
  list is the owner's own and has no chat.
"""

from __future__ import annotations

import re
from datetime import timedelta

from .dates import parse_when
from .extraction import short
from .finance import amounts, money
from .timeutil import local_dt_at, now_ts, parse_hhmm, to_local

BRING = re.compile(r"(?:להביא|יש להביא|נא להביא|תביאו|תביאי|לשלוח עם (?:הילד|הילדה|הילדים)|לא לשכוח (?:להביא|לשלוח))\s+"
                   r"(?:את\s+)?([^.!?\n]{2,70})")
PICKUP = re.compile(r"איסוף|האיסוף|שחרור|הגן (?:ייסגר|נסגר|יסגר|סגור)|יום קצר|סיום מוקדם|נסיים ב|מסיימים ב|"
                    r"הצהרון (?:לא )?(?:יפעל|פועל|ייפתח)|אין (?:גן|צהרון|לימודים)|הגן (?:לא )?(?:יפעל|פועל)")
BIRTHDAY = re.compile(r"יום הולדת|יומולדת|יום-הולדת|יום־הולדת|מסיבת יום הולדת|birthday", re.IGNORECASE)
APPOINTMENT = re.compile(r"תור (?:ל|אצל|ב|למרפאה)|התור שלך|תזכורת לתור|נקבע לך תור|זימון תור|תורך|לרופא|לרופאה|"
                         r"רופא שיניים|רופאת שיניים|קופת חולים|מרפאה|מכבי|כללית|מאוחדת|לאומית|וטרינר|appointment",
                         re.IGNORECASE)
PACKAGE = re.compile(r"החבילה|חבילה (?:ממתינה|הגיעה|נמסרה)|המשלוח שלך|ממתינה לאיסוף|נקודת איסוף|לוקר|קוד איסוף|"
                     r"מספר מעקב|ההזמנה שלך (?:נשלחה|יצאה|בדרך)|יצאה למשלוח|השליח (?:יגיע|בדרך)|דואר ישראל|"
                     r"your (?:package|parcel|order)", re.IGNORECASE)
PAY = re.compile(r"(?:לשלם|תשלום|להעביר|העברה)\b.{0,30}(?:לגן|לוועד|לצהרון|לחוג|לטיול|למסיבה|למתנה|לגננת)|"
                 r"תשלום (?:לוועד|לגן|לצהרון|לחוג)|בביט|בפייבוקס|paybox|bit ל")
DAY_WORD = re.compile(r"(?<![א-ת])[שוכ]?(?:מחר|מחרתיים|היום|ביום\s|יום\s+(?:ראשון|שני|שלישי|רביעי|חמישי|שישי|[א-ו]['׳])|בשבוע הבא|"
                      r"ב-?\d{1,2}[./]\d{1,2}|\d{1,2}[./]\d{1,2})")
KIND_HE = {"bring": "להביא", "pickup_change": "שינוי באיסוף", "package": "חבילה", "birthday": "יום הולדת",
           "appointment": "תור", "errand": "סידור", "payment": "תשלום"}
KIND_ICON = {"bring": "🎒", "pickup_change": "🚸", "package": "📦", "birthday": "🎂", "appointment": "🩺", "errand": "📝",
             "payment": "💳"}
NOT_PERSONAL_ROLES = ("client", "supplier", "contractor")


def split_items(text: str) -> list[str]:
    """"חלב, ביצים ולחם" -> ["חלב", "ביצים", "לחם"]."""
    parts = re.split(r"\s*[,،\n;]\s*|\s+וגם\s+|\s+ו(?=[א-ת]{2,}(?:\s|$))", text or "")
    out = []
    for p in parts:
        p = p.strip(" .-–")
        if p and len(p) <= 60 and p not in out:
            out.append(p)
    return out[:20]


class Personal:
    def __init__(self, db, perms, store, domains, settings, tz):
        self.db = db
        self.perms = perms
        self.store = store
        self.domains = domains
        self.settings = settings
        self.tz = tz
        self.notifier = None

    # -- per message (an extractor analyzer) ------------------------------------------------
    def process(self, m, text: str) -> None:
        if not text or m.is_from_me:
            return
        prof = self.domains.profile(m.chat_jid) if self.domains else {"domain": "unknown", "role": ""}
        linked = bool(self.db.one("SELECT 1 FROM project_chats WHERE chat_jid = ? AND status = 'confirmed'", (m.chat_jid,)))
        if prof["domain"] == "business" or prof["role"] in NOT_PERSONAL_ROLES or linked:
            return
        personal = prof["domain"] == "personal"
        due = self._due(text, m.ts)
        if personal and BIRTHDAY.search(text) and due:
            return self._add(m, "birthday", short(text, 80), due, text)
        if personal and PICKUP.search(text) and due:
            iid = self._add(m, "pickup_change", short(text, 80), due, text)
            if iid and self.notifier and now_ts() - m.ts < 3 * 86400 and due > now_ts():
                self.notifier.add("pickup_change", f"🚸 *שינוי באיסוף · {m.chat_name}*\n\"{short(text, 160)}\"",
                                  f"pickup:{iid}", chat_jid=m.chat_jid, level="high",
                                  data={"items": [["👍 ראיתי", "pitem_done", {"item_id": iid}]]})
            return None
        if personal:
            b = BRING.search(text)
            if b:
                return self._add(m, "bring", "להביא " + b.group(1).strip(" ,"), due, text)
            if PAY.search(text):
                a = amounts(text)
                what = short(text, 60) + (f" ({money(max(a))})" if a else "")
                return self._add(m, "payment", what, due, text)
        if m.is_group and not personal:
            return None
        if APPOINTMENT.search(text) and due:
            return self._add(m, "appointment", short(text, 80), due, text)
        if PACKAGE.search(text):
            iid = self._add(m, "package", short(text, 80), None, text)
            if iid and self.notifier and now_ts() - m.ts < 3 * 86400:
                self.notifier.add("package", f"📦 *חבילה · {m.chat_name}*\n\"{short(text, 160)}\"", f"package:{iid}",
                                  chat_jid=m.chat_jid, level="normal",
                                  data={"items": [["✅ אספתי", "pitem_done", {"item_id": iid}]]})
        return None

    def _due(self, text: str, ts: int) -> int | None:
        if not DAY_WORD.search(text):
            return None
        w = parse_when(text, to_local(ts, self.tz), default_hour=8)
        return int(w.dt.timestamp()) if w else None

    def _add(self, m, kind: str, what: str, due: int | None, text: str) -> int | None:
        cur = self.db.execute(
            "INSERT OR IGNORE INTO personal_items(chat_jid, kind, text, due_at, status, quote, source_message_id, created_at) "
            "VALUES (?,?,?,?, 'open', ?,?,?)", (m.chat_jid, kind, what, due, short(text, 300), m.id, now_ts()))
        return cur.lastrowid if cur.rowcount else None

    # -- reading / updating -------------------------------------------------------------------
    def items(self, kinds: tuple | None = None, until: int | None = None, include_past_days: int = 1) -> list[dict]:
        where = ["p.status = 'open'", self.perms.vis("p.chat_jid"),
                 "(p.due_at IS NULL OR p.due_at >= ?)"]
        params: list = [now_ts() - include_past_days * 86400]
        if kinds:
            where.append(f"p.kind IN ({','.join('?' * len(kinds))})")
            params += list(kinds)
        if until:
            where.append("p.due_at IS NOT NULL AND p.due_at < ?")
            params.append(until)
        return [dict(r) for r in self.db.query(
            f"SELECT p.* FROM personal_items p WHERE {' AND '.join(where)} ORDER BY p.due_at IS NULL, p.due_at, p.id DESC "
            "LIMIT 40", tuple(params))]

    def get(self, iid: int) -> dict | None:
        r = self.db.one(f"SELECT * FROM personal_items p WHERE p.id = ? AND {self.perms.vis('p.chat_jid')}", (iid,))
        return dict(r) if r else None

    def set_status(self, iid: int, status: str) -> bool:
        return self.db.execute("UPDATE personal_items SET status = ? WHERE id = ?", (status, iid)).rowcount == 1

    # -- reminders --------------------------------------------------------------------------------
    def tick(self) -> int:
        if not self.notifier:
            return 0
        now = now_ts()
        hh, mm = parse_hhmm(self.settings.get("personal_evening_time") or "20:00")
        n = 0
        for p in self.db.query(
                f"SELECT p.* FROM personal_items p WHERE p.status = 'open' AND p.due_at BETWEEN ? AND ? "
                f"AND p.kind != 'package' AND {self.perms.vis('p.chat_jid')}", (now, now + 40 * 3600)):
            local = to_local(p["due_at"], self.tz)
            if p["kind"] in ("pickup_change", "payment"):
                at = local_dt_at(self.tz, local, 7, 30).timestamp()
                head = f"{KIND_ICON[p['kind']]} *היום: {KIND_HE[p['kind']]}*"
            else:
                at = local_dt_at(self.tz, local - timedelta(days=1), hh, mm).timestamp()
                head = {"bring": "🎒 *מחר:*", "birthday": "🎂 *מחר יום הולדת*",
                        "appointment": f"🩺 *מחר תור* · {local:%H:%M}"}.get(p["kind"], f"{KIND_ICON[p['kind']]} *מחר*")
            if now < at:
                continue
            body = p["text"] if p["kind"] == "bring" else f"\"{short(p['quote'], 140)}\""
            if self.notifier.add("personal_due", f"{head} {body}", f"personal:{p['id']}:{p['due_at']}",
                                 chat_jid=p["chat_jid"], level="normal",
                                 data={"items": [["✅ סגור", "pitem_done", {"item_id": p["id"]}]]}):
                n += 1
        return n

    # -- shopping list (the owner's own) ------------------------------------------------------------
    def shop_add(self, text: str) -> list[str]:
        added = []
        existing = {r["item"] for r in self.db.query("SELECT item FROM shopping_list WHERE done = 0")}
        for it in split_items(text):
            if it not in existing:
                self.db.execute("INSERT INTO shopping_list(item, done, added_at) VALUES (?, 0, ?)", (it, now_ts()))
                existing.add(it)
                added.append(it)
        return added

    def shop_list(self, include_done: bool = False) -> list[dict]:
        return [dict(r) for r in self.db.query(
            "SELECT * FROM shopping_list" + ("" if include_done else " WHERE done = 0") + " ORDER BY done, added_at, id")]

    def shop_done(self, text: str) -> list[str]:
        done = []
        rows = self.shop_list()
        for it in split_items(text):
            for r in rows:
                if r["item"] == it or it in r["item"] or r["item"] in it:
                    self.db.execute("UPDATE shopping_list SET done = 1, done_at = ? WHERE id = ?", (now_ts(), r["id"]))
                    done.append(r["item"])
        return done

    def shop_toggle(self, sid: int) -> None:
        self.db.execute("UPDATE shopping_list SET done = 1 - done, done_at = ? WHERE id = ?", (now_ts(), sid))

    def shop_clear(self, all_items: bool = False) -> int:
        return self.db.execute("DELETE FROM shopping_list" + ("" if all_items else " WHERE done = 1")).rowcount
