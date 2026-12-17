"""Personal life, kept apart from the studio: what to bring to the kindergarten, pickup changes, packages,
birthdays, appointments and small payments - plus the owner's shopping list.

* Kindergarten / school / family / friends chats (domain "personal") give "bring", "pickup change",
  "birthday" and "payment" items. Packages and appointments are also read from chats that are not business
  chats (a courier, a clinic) - never from a client, supplier or project chat.
* Reminders only from an explicit day in the message: the evening before for things to bring, birthdays and
  appointments; the morning of for pickup changes and payments. Nothing personal appears in the business
  review, a project or a client draft.
* Kindergarten / school chats (role "school") never send a message per item. What matters - what to bring, what
  to prepare or sign, an event, a payment, a pickup change - is collected and sent as one short summary, and only
  when there is something: in the evening at the owner's evening time, or soon after the messages stop when it is
  for today (or for tomorrow and the evening summary already went out). Questions and chatter are ignored, and the
  same thing posted twice is one item. The only other message is a pickup change on the morning itself.
* Everything is keyed by chat_jid (purged with the chat) and read through the permission filter. The shopping
  list is the owner's own and has no chat.
"""

from __future__ import annotations

import re
from datetime import timedelta

from .dates import parse_when
from .extraction import short
from .finance import amounts, money
from .timeutil import (
    HEB_WEEKDAYS,
    heb_weekday_index,
    local_dt_at,
    now_ts,
    parse_hhmm,
    start_of_local_day,
    to_local,
)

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
# kindergarten / school chats only: something to do or prepare, and events with a day
TODO = re.compile(r"לחתום|למלא (?:את )?(?:ה)?טופס|להחזיר (?:את )?(?:ה)?(?:טופס|אישור|ספר)|אישור(?:י)? הורים|להירשם|"
                  r"הרשמה (?:ל|עד)|לבוא (?:עם|ב(?:בגדי|לבן|תחפושת|פיג'מ|כובע))|להגיע (?:עם|ב(?:בגדי|לבן|תחפושת))|"
                  r"ללבוש|להלביש|לבדוק (?:את )?(?:ה)?ראש|כינים|לא לשכוח|נא לדאוג|חובה (?:להביא|להגיע|ל)|"
                  r"לשלוח (?:את )?(?:ה)?(?:טופס|אישור|תמונה|תמונות)")
EVENT = re.compile(r"מסיב[הת]|יום (?:ה)?פיג'מ|יום ספורט|יום כיף|יום הורים|אסיפת הורים|ערב הורים|טיול|הצגה|מופע|טקס|"
                   r"קבלת שבת|חגיגת|חגיגה|יום צילומים|צילומי|יום (?:ה)?תחפושות|יום לבן|יום צבע|פעילות (?:הורים|משותפת)")
PAST = re.compile(r"(?<![א-ת])(?:היה|הייתה|היו|נהנו|נהנינו|נהנה|תודה על|איזה כיף היה|תמונות מה)(?![א-ת])")
QUESTION = re.compile(r"^\s*(?:מה|מי|האם|מישהו|מישהי|יש למישהו|יש למישהי|מתי|איפה|למה|כמה|אפשר)(?![א-ת])")
SCHOOL_KINDS = ("pickup_change", "bring", "payment", "errand", "birthday", "event")
GAN_QUIET = 15 * 60  # a burst of messages goes out together, after the group calms down
KIND_HE = {"bring": "להביא", "pickup_change": "שינוי באיסוף", "package": "חבילה", "birthday": "יום הולדת",
           "appointment": "תור", "errand": "לעשות", "payment": "תשלום", "event": "אירוע"}
KIND_ICON = {"bring": "🎒", "pickup_change": "🚸", "package": "📦", "birthday": "🎂", "appointment": "🩺", "errand": "📝",
             "payment": "💳", "event": "🎉"}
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
        if prof["role"] == "school":
            return self._school(m, text, due)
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

    def _school(self, m, text: str, due: int | None) -> int | None:
        """Kindergarten / school: only what the owner has to know, do or prepare - one item per message."""
        if text.strip().endswith("?") or QUESTION.match(text):
            return None  # another parent asking
        if PICKUP.search(text) and due:
            return self._add(m, "pickup_change", short(text, 90), due, text, merge=True)
        b = BRING.search(text)
        if b:
            what = DAY_WORD.sub("", b.group(1)).strip(" ,-")
            if len(what) >= 2:
                return self._add(m, "bring", "להביא " + what, due, text, merge=True)
        if PAY.search(text):
            a = amounts(text)
            return self._add(m, "payment", short(text, 70) + (f" ({money(max(a))})" if a else ""), due, text, merge=True)
        if TODO.search(text):
            return self._add(m, "errand", short(text, 90), due, text, merge=True)
        if due and not PAST.search(text):
            if BIRTHDAY.search(text):
                return self._add(m, "birthday", short(text, 90), due, text, merge=True)
            if EVENT.search(text):
                return self._add(m, "event", short(text, 90), due, text, merge=True)
        return None

    def is_school(self, chat_jid: str) -> bool:
        return bool(self.domains) and self.domains.profile(chat_jid)["role"] == "school"

    def _due(self, text: str, ts: int) -> int | None:
        if not DAY_WORD.search(text):
            return None
        w = parse_when(text, to_local(ts, self.tz), default_hour=8)
        return int(w.dt.timestamp()) if w else None

    def _add(self, m, kind: str, what: str, due: int | None, text: str, merge: bool = False) -> int | None:
        if merge and self._same_open(m.chat_jid, kind, what, due):
            return None  # the same thing posted again (a reminder, a forward)
        cur = self.db.execute(
            "INSERT OR IGNORE INTO personal_items(chat_jid, kind, text, due_at, status, quote, source_message_id, created_at) "
            "VALUES (?,?,?,?, 'open', ?,?,?)", (m.chat_jid, kind, what, due, short(text, 300), m.id, now_ts()))
        return cur.lastrowid if cur.rowcount else None

    def _same_open(self, chat_jid: str, kind: str, what: str, due: int | None) -> bool:
        words = set(re.findall(r"[א-תA-Za-z0-9']{2,}", what))
        day = to_local(due, self.tz).date() if due else None
        for r in self.db.query("SELECT text, due_at FROM personal_items WHERE chat_jid = ? AND kind = ? AND status = 'open' "
                               "AND created_at >= ?", (chat_jid, kind, now_ts() - 10 * 86400)):
            if (to_local(r["due_at"], self.tz).date() if r["due_at"] else None) != day:
                continue
            other = set(re.findall(r"[א-תA-Za-z0-9']{2,}", r["text"]))
            if words and other and len(words & other) / min(len(words), len(other)) >= 0.6:
                return True
        return False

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
        n = self.gan_tick()
        for p in self.db.query(
                f"SELECT p.* FROM personal_items p WHERE p.status = 'open' AND p.due_at BETWEEN ? AND ? "
                f"AND p.kind != 'package' AND {self.perms.vis('p.chat_jid')}", (now - 12 * 3600, now + 40 * 3600)):
            if self.is_school(p["chat_jid"]) and p["kind"] != "pickup_change":
                continue  # in the kindergarten summary
            if p["due_at"] < now and p["kind"] not in ("pickup_change", "payment"):
                continue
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

    # -- kindergarten summary -------------------------------------------------------------------------
    def _school_rows(self, where: str, params: tuple) -> list[dict]:
        rows = self.db.query(f"SELECT p.* FROM personal_items p WHERE p.status = 'open' AND p.kind IN "
                             f"({','.join('?' * len(SCHOOL_KINDS))}) AND {self.perms.vis('p.chat_jid')} AND {where} "
                             "ORDER BY p.due_at IS NULL, p.due_at, p.id", (*SCHOOL_KINDS, *params))
        return [dict(r) for r in rows if self.is_school(r["chat_jid"])]

    def gan_tick(self) -> int:
        """One summary of what matters in the kindergarten chats - only when there is something."""
        if not self.notifier:
            return 0
        now = now_ts()
        local = to_local(now, self.tz)
        day0 = start_of_local_day(self.tz, now)
        day1 = start_of_local_day(self.tz, day0 + 36 * 3600)
        day2 = start_of_local_day(self.tz, day1 + 36 * 3600)
        hh, mm = parse_hhmm(self.settings.get("personal_evening_time") or "20:00")
        evening = int(local_dt_at(self.tz, local, hh, mm).timestamp())
        new = self._school_rows("p.summarized_at IS NULL AND p.created_at >= ? AND (p.due_at IS NULL OR p.due_at >= ?)",
                                (now - 3 * 86400, day0))
        evening_due = now >= evening and self.db.kv_get("gan_summary_evening") != local.date().isoformat()
        if evening_due:
            self.db.kv_set("gan_summary_evening", local.date().isoformat())
            ids = {r["id"] for r in new}
            tomorrow = [r for r in self._school_rows("p.due_at >= ? AND p.due_at < ?", (day1, day2)) if r["id"] not in ids]
            return self._send_gan(new + tomorrow, evening=True)
        soon = [r for r in new if r["due_at"] and (r["due_at"] < day1 or (r["due_at"] < day2 and now >= evening))]
        if soon and all(now - r["created_at"] >= GAN_QUIET for r in new):
            return self._send_gan(new, evening=False)
        return 0

    def _send_gan(self, rows: list[dict], evening: bool) -> int:
        if not rows:
            return 0
        rows.sort(key=lambda r: (r["due_at"] is None, r["due_at"] or 0, r["id"]))
        chats = {r["chat_jid"] for r in rows}
        names = {j: self.store.chat_name(j) for j in chats}
        head = "🎒 *חשוב לדעת מ" + (names[next(iter(chats))] if len(chats) == 1 else "קבוצות הגן") + "*"
        if evening:
            head = "🌙 " + head[2:]
        items = []
        for r in rows[:12]:
            when = _day_label(r["due_at"], self.tz)
            body = r["text"] if r["kind"] in ("bring", "payment") else r["quote"] or r["text"]
            label = f"{KIND_ICON[r['kind']]} {when + ': ' if when else ''}{short(body, 90)}"
            if len(chats) > 1:
                label += f" · {short(names[r['chat_jid']], 20)}"
            items.append([label, "pitem", {"item_id": r["id"]}])
        text = head + "\nהשיבי מספר לפרטים או כדי לסמן שטיפלת"
        if self.notifier.add("gan_summary", text, f"gan:{now_ts()}:{rows[0]['id']}", level="high",
                             data={"items": items}):
            self.db.execute(f"UPDATE personal_items SET summarized_at = ? WHERE id IN ({','.join('?' * len(rows))})",
                            (now_ts(), *[r["id"] for r in rows]))
            return 1
        return 0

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


def _day_label(ts: int | None, tz) -> str:
    if not ts:
        return ""
    d = to_local(ts, tz)
    delta = (d.date() - to_local(now_ts(), tz).date()).days
    if delta == 0:
        return "היום"
    if delta == 1:
        return "מחר"
    if delta == 2:
        return "מחרתיים"
    return f"יום {HEB_WEEKDAYS[heb_weekday_index(d)]} {d:%d/%m}"
