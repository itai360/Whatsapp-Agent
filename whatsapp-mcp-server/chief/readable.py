"""Plain-Hebrew wording for items the owner reads in WhatsApp.

Every item says, in one sentence, who is involved and what she needs to know ("נועה כהן מחכה לתשובה ממך",
"הבטחת לדניאל לוי"), then - on its own line - whose words the quote is ("ההודעה:" / "כתבת:"). Dates are
"מחר ב-12:00" / "יום חמישי 24/12", without the 18:00 the parser puts on a day with no hour.

Only wording: nothing here decides what is a task, and titles the owner edited herself are shown as she wrote them.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from .extraction import short
from .hebrew import frm, to
from .timeutil import (
    HEB_WEEKDAYS,
    fmt_age,
    heb_weekday_index,
    local_now,
    now_ts,
    to_local,
)

if TYPE_CHECKING:
    from zoneinfo import ZoneInfo

    from .tasks import Task

DEFAULT_DUE_HOUR = 18  # "עד יום חמישי" is stored as Thursday 18:00 - the hour was never said

_MENTION_ME = re.compile(r"(?:^|(?<=\s))@(?:אתה|את)\b[,:]?\s*")
_MENTION_NUM = re.compile(r"@\+?\d{7,16}\b[,:]?\s*")


def clean(text: str, n: int = 110) -> str:
    """A quote as she would read it: no '@אתה' / '@9725...' mention codes, one line, shortened."""
    t = _MENTION_ME.sub("", text or "")
    t = _MENTION_NUM.sub("", t)
    return short(t, n)


def fmt_due(ts: int | None, tz: ZoneInfo) -> str:
    """'היום', 'מחר ב-12:00', 'יום חמישי 24/12' - the hour only when someone actually said one."""
    if not ts:
        return ""
    d = to_local(ts, tz)
    delta = (d.date() - local_now(tz).date()).days
    day = {0: "היום", 1: "מחר", -1: "אתמול", 2: "מחרתיים"}.get(delta) or \
        f"יום {HEB_WEEKDAYS[heb_weekday_index(d)]} {d:%d/%m}"
    if (d.hour, d.minute) == (DEFAULT_DUE_HOUR, 0) or (d.hour, d.minute) == (0, 0):
        return day
    return f"{day} ב-{d:%H:%M}"


def _after_colon(title: str) -> str:
    return title.split(": ", 1)[1].strip() if ": " in title else ""


def _where(t: Task, who: str) -> str:
    if t.chat_jid.endswith("@g.us") and t.chat_name and t.chat_name != who:
        return f" (בקבוצה {t.chat_name})"
    return ""


def describe(t: Task) -> tuple[str, str, str]:
    """(headline, quote label, quote) for a task. The label says whose words the quote is."""
    who = t.person_name or t.chat_name or ""
    where = _where(t, who)
    title = t.title
    quote = t.quote or ""
    if t.origin == "manual" or not who:
        return title, "", quote
    k = t.kind
    # a title she rewrote herself no longer starts with the words the extractor uses: show it as she wrote it
    if k in ("followup", "quote") and not title.startswith(("לענות", "הצעת מחיר", "לעבור על קובץ")):
        return title, "ההודעה", quote
    if k in ("followup", "quote") and quote.startswith("📎"):
        return f"קובץ חדש {frm(who)}{where}", "", quote
    if k == "followup":
        return f"{who} מחכה לתשובה ממך{where}", "ההודעה", quote
    if k == "quote":
        return f"{who} מחכה להצעת מחיר ממך{where}", "ההודעה", quote
    if k == "commitment":
        if title.startswith("הבטחת"):
            return f"הבטחת {to(who)}{where}", "כתבת", _after_colon(title) or quote
        if title.startswith("לחזור"):
            return f"אמרת שתחזרי {to(who)}{where}", "ההודעה", quote
        return title, "ההודעה", quote
    if k == "client_wait":
        d = t.details or {}
        if d.get("type") == "promise" or d.get("promised"):
            return f"מחכה למשהו שהובטח לך {frm(who)}{where}", "ההודעה", quote
        for prefix, what in (("הצעת מחיר", "להצעת מחיר"), ("תשלום", "לתשלום"), ("אישור", "לאישור")):
            if title.startswith(prefix):
                return f"את מחכה {what} {frm(who)}{where}", "כתבת", quote
        if title.startswith("מחכה"):
            return f"את מחכה לתשובה {frm(who)}{where}", "כתבת", quote
        return title, "כתבת", quote
    return title, "", quote if k == "invoice" else ""


def when_bits(t: Task, tz: ZoneInfo) -> list[str]:
    """How long it has been waiting and by when - in words."""
    bits = []
    if t.kind in ("followup", "quote", "client_wait"):
        bits.append(f"כבר {fmt_age(now_ts() - t.waiting_since)}")
    if t.due_at:
        bits.append(due_bit(t, tz))
    return bits


def quote_line(label: str, quote: str, n: int = 110, indent: str = "   ") -> str:
    if not quote:
        return ""
    if quote.startswith("📎"):
        return f"{indent}{short(quote, n)}"
    q = clean(quote, n)
    return f"{indent}{label}: \"{q}\"" if label else f"{indent}\"{q}\""


def label(t: Task, n: int = 70) -> str:
    """One line for compact lists: the sentence, and what it is about when there is room."""
    headline, _lbl, quote = describe(t)
    if headline == t.title or not quote or quote.startswith("📎") or n - len(headline) < 25:
        return short(headline, n)
    return f"{headline}: \"{clean(quote, n - len(headline) - 4)}\""


def due_bit(t: Task, tz: ZoneInfo) -> str:
    if not t.due_at:
        return ""
    return f"⚠️ המועד עבר ({fmt_due(t.due_at, tz)})" if t.due_at < now_ts() else f"⏰ עד {fmt_due(t.due_at, tz)}"


def count(n: int, one: str, many: str) -> str:
    """'דבר אחד' / '3 דברים' - empty for zero. many may hold {n} where the number goes elsewhere."""
    if not n:
        return ""
    if n == 1:
        return one
    return many.format(n=n) if "{n}" in many else f"{n} {many}"


def media_name(m, icon: bool = True) -> str:
    """'🎙️ הקלטה' for a voice note, '📎 plan.pdf' for a file - never a raw 'voice.ogg' or 'audio'."""
    if m.media_type == "audio":
        return "🎙️ הקלטה" if icon else "הקלטה"
    name = m.filename or {"image": "תמונה", "video": "סרטון"}.get(m.media_type, "קובץ")
    if not icon:
        return name
    return {"image": "🖼️", "video": "🎬"}.get(m.media_type, "📎") + " " + name
