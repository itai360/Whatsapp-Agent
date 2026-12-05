"""Calendar suggestions ("תכניס ללו\"ז אירועים").

The assistant notices meetings and events in readable chats ("נפגש מחר ב-10",
"הזום ביום שלישי ב-14:00") and keeps them as *suggestions*. It never writes to
a calendar by itself and holds no calendar credentials. For each suggestion
the owner gets:

  * a Google Calendar "add event" link (opens a pre-filled event; the owner
    presses Save). GOOGLE_CALENDAR_ACCOUNT in the local .env picks the Google
    account the link opens in (`authuser`); it is never committed.
  * an .ics file for Apple Calendar (iPhone / Mac: tap the file -> Add).

Times are only taken from an explicit expression in the message - never
invented. Times are parsed relative to when the message was written, so a
history import of "מחר ב-10" from last week does not produce a wrong date.
"""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from .dates import parse_when
from .db import Database
from .permissions import Permissions
from .timeutil import now_ts, to_local

EVENT_WORDS = re.compile(
    r"(פגישה|פגישת|הפגישה|נפגש|ניפגש|נפגשים|להיפגש|זום|בזום|zoom|גוגל מיט|google meet|מיט|teams|טימס|"
    r"שיחת ועידה|שיחה מתואמת|אירוע|האירוע|כנס|הכנס|סדנה|הסדנה|הרצאה|ההרצאה|חתונה|החתונה|בר מצווה|בת מצווה|"
    r"ברית|יום הולדת|מסיבה|ישיבה|תור ל|תור אצל|מפגש|המפגש|ראיון|meeting|appointment|call at|webinar)",
    re.IGNORECASE)
# talk about a past event, or a cancellation, is not something to add
PAST_OR_CANCEL = re.compile(r"(היה|הייתה|היתה|נפגשנו|היתה לנו|בוטל|בוטלה|מבטל|מבטלת|לבטל|נדחה|cancel)", re.IGNORECASE)
LINK = re.compile(r"https?://(?:[\w-]+\.)?(?:zoom\.us|meet\.google\.com|teams\.microsoft\.com|teams\.live\.com)/\S+", re.IGNORECASE)
PLACE = re.compile(r"(?:^|\s)(?:ב|אצל |במשרד של |בכתובת )([א-ת][^\n,.;!?]{2,30}?)(?=\s+(?:ב-?\d|בשעה|מחר|היום|ביום)|[,.;!?\n]|$)")
MAX_AHEAD = 180 * 86400
MAX_MSG_AGE = 21 * 86400  # history older than this does not produce suggestions
DEFAULT_MINUTES = 60

KIND_TITLES = [
    (re.compile(r"זום|zoom", re.IGNORECASE), "זום"),
    (re.compile(r"מיט|meet|teams|טימס|שיחת ועידה|call", re.IGNORECASE), "שיחה"),
    (re.compile(r"חתונה", re.IGNORECASE), "חתונה"),
    (re.compile(r"בר מצווה|בת מצווה|ברית", re.IGNORECASE), "אירוע משפחתי"),
    (re.compile(r"יום הולדת|מסיבה", re.IGNORECASE), "מסיבה"),
    (re.compile(r"כנס|סדנה|הרצאה|webinar", re.IGNORECASE), "כנס / סדנה"),
    (re.compile(r"ראיון", re.IGNORECASE), "ראיון"),
    (re.compile(r"תור", re.IGNORECASE), "תור"),
    (re.compile(r"אירוע", re.IGNORECASE), "אירוע"),
]


def detect(text: str, written_at: datetime) -> dict | None:
    """An event explicitly mentioned in `text`, relative to when it was written.
    Returns {"kind", "start", "all_day", "location"} or None."""
    t = text or ""
    if not EVENT_WORDS.search(t) or PAST_OR_CANCEL.search(t):
        return None
    w = parse_when(t, written_at, default_hour=9)
    if not w:
        return None
    # "בעוד שעה" / "בעוד 10 דקות" is a reminder-style phrase, not a planned event
    if w.text and re.search(r"דקות|חצי שעה|רבע שעה|minutes?", w.text):
        return None
    kind = "פגישה"
    for rx, label in KIND_TITLES:
        if rx.search(t):
            kind = label
            break
    loc = ""
    m = LINK.search(t)
    if m:
        loc = m.group(0).rstrip(").,")
    else:
        p = PLACE.search(t)
        if p and not re.match(r"^(?:שעה|יום|זום|ערב|בוקר|צהריים|לילה|שבוע|עוד)", p.group(1)):
            loc = p.group(1).strip()
    return {"kind": kind, "start": w.dt, "all_day": not w.has_time, "location": loc}


class Calendar:
    def __init__(self, db: Database, perms: Permissions, tz: ZoneInfo, google_account: str = ""):
        self.db = db
        self.perms = perms
        self.tz = tz
        self.google_account = google_account

    # -- write --------------------------------------------------------------------------
    def suggest(self, title: str, start_ts: int, *, all_day: bool = False, end_ts: int | None = None,
                chat_jid: str = "", chat_name: str = "", person_name: str = "", location: str = "",
                quote: str = "", source_message_id: str = "", origin: str = "auto",
                status: str = "suggested") -> tuple[int, bool]:
        """Store a suggestion. The same chat + time slot is one event (a second
        message about the same meeting does not create a duplicate)."""
        if end_ts is None:
            end_ts = start_ts + (86400 if all_day else DEFAULT_MINUTES * 60)
        slot = start_ts // 1800
        key = f"{chat_jid or 'manual:' + hashlib.sha256(title.encode()).hexdigest()[:12]}:{slot}"
        row = self.db.one("SELECT id FROM calendar_events WHERE dedupe_key = ?", (key,))
        if row:
            if location:
                self.db.execute("UPDATE calendar_events SET location = ?, updated_at = ? WHERE id = ? AND location = ''",
                                (location, now_ts(), row[0]))
            return row[0], False
        ts = now_ts()
        cur = self.db.execute(
            "INSERT INTO calendar_events(chat_jid, chat_name, person_name, title, start_ts, end_ts, all_day, location, "
            "quote, source_message_id, origin, status, dedupe_key, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (chat_jid, chat_name, person_name, title[:120], start_ts, end_ts, int(all_day), location[:200], quote[:300],
             source_message_id, origin, status, key, ts, ts))
        return cur.lastrowid, True

    def set_status(self, event_id: int, status: str) -> bool:
        assert status in ("suggested", "added", "dismissed")
        return self.db.execute("UPDATE calendar_events SET status = ?, updated_at = ? WHERE id = ?",
                               (status, now_ts(), event_id)).rowcount > 0

    # -- read (permission-filtered) -----------------------------------------------------
    def _vis(self) -> str:
        return f"(chat_jid = '' OR {self.perms.vis('chat_jid')})"

    def get(self, event_id: int) -> dict | None:
        row = self.db.one(f"SELECT * FROM calendar_events WHERE id = ? AND {self._vis()}", (event_id,))
        return dict(row) if row else None

    def list(self, statuses: tuple[str, ...] = ("suggested",), limit: int = 50, include_past: bool = False) -> list[dict]:
        q = ",".join("?" * len(statuses))
        since = 0 if include_past else now_ts() - 3600
        rows = self.db.query(
            f"SELECT * FROM calendar_events WHERE status IN ({q}) AND COALESCE(end_ts, start_ts) >= ? AND {self._vis()} "
            "ORDER BY start_ts LIMIT ?", (*statuses, since, limit))
        return [dict(r) for r in rows]

    def count_suggested(self) -> int:
        return len(self.list(("suggested",), limit=500))

    def upcoming(self, days: int = 2) -> list[dict]:
        until = now_ts() + days * 86400
        return [e for e in self.list(("suggested", "added"), limit=100) if e["start_ts"] <= until]

    # -- export ---------------------------------------------------------------------------
    def _details(self, ev: dict) -> str:
        parts = []
        if ev.get("person_name") or ev.get("chat_name"):
            parts.append(f"עם: {ev.get('person_name') or ev.get('chat_name')}")
        if ev.get("quote"):
            parts.append(f"מהצ'אט: \"{ev['quote'][:200]}\"")
        return "\n".join(parts)

    def google_link(self, ev: dict) -> str:
        if ev["all_day"]:
            d0 = to_local(ev["start_ts"], self.tz).date()
            d1 = d0 + timedelta(days=max(1, round((ev["end_ts"] - ev["start_ts"]) / 86400)))
            dates = f"{d0:%Y%m%d}/{d1:%Y%m%d}"
        else:
            fmt = "%Y%m%dT%H%M%SZ"
            dates = (f"{datetime.fromtimestamp(ev['start_ts'], UTC):{fmt}}/"
                     f"{datetime.fromtimestamp(ev['end_ts'], UTC):{fmt}}")
        q = {"action": "TEMPLATE", "text": ev["title"], "dates": dates, "details": self._details(ev),
             "ctz": str(self.tz)}
        if ev.get("location"):
            q["location"] = ev["location"]
        if self.google_account:
            q["authuser"] = self.google_account
        return "https://calendar.google.com/calendar/render?" + urlencode(q)

    def ics(self, ev: dict) -> str:
        def esc(s: str) -> str:
            return s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r", "").replace("\n", "\\n")

        def fold(line: str) -> str:
            # RFC 5545: lines longer than 75 octets are folded
            out, cur = [], b""
            for ch in line:
                b = ch.encode()
                if len(cur) + len(b) > 74:
                    out.append(cur.decode())
                    cur = b" "
                cur += b
            out.append(cur.decode())
            return "\r\n".join(out)

        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        if ev["all_day"]:
            d0 = to_local(ev["start_ts"], self.tz).date()
            d1 = d0 + timedelta(days=max(1, round((ev["end_ts"] - ev["start_ts"]) / 86400)))
            when = [f"DTSTART;VALUE=DATE:{d0:%Y%m%d}", f"DTEND;VALUE=DATE:{d1:%Y%m%d}"]
        else:
            fmt = "%Y%m%dT%H%M%SZ"
            when = [f"DTSTART:{datetime.fromtimestamp(ev['start_ts'], UTC):{fmt}}",
                    f"DTEND:{datetime.fromtimestamp(ev['end_ts'], UTC):{fmt}}"]
        lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//chief//whatsapp-agent//HE", "CALSCALE:GREGORIAN",
                 "METHOD:PUBLISH", "BEGIN:VEVENT", f"UID:chief-{ev['id']}-{ev['start_ts']}@whatsapp-agent",
                 f"DTSTAMP:{stamp}", *when, f"SUMMARY:{esc(ev['title'])}"]
        if ev.get("location"):
            lines.append(f"LOCATION:{esc(ev['location'])}")
        det = self._details(ev)
        if det:
            lines.append(f"DESCRIPTION:{esc(det)}")
        lines += ["BEGIN:VALARM", "ACTION:DISPLAY", "DESCRIPTION:תזכורת", "TRIGGER:-PT30M", "END:VALARM",
                  "END:VEVENT", "END:VCALENDAR"]
        return "\r\n".join(fold(x) for x in lines) + "\r\n"

    def ics_filename(self, ev: dict) -> str:
        return f"event-{ev['id']}.ics"
