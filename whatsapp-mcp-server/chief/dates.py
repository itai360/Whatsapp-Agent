"""Hebrew / English relative date and time parsing.

Used for reminders ("תזכיר לי מחר ב-10"), postponing ("בעוד שעה") and for
deadlines inside messages ("עד יום חמישי"). The parser only returns a date
when the text contains an explicit expression - it never invents one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .timeutil import heb_weekday_index, local_dt_at

DEFAULT_HOUR = 9  # reminder default when only a day is given

HEB_DAYS = {"ראשון": 0, "שני": 1, "שלישי": 2, "רביעי": 3, "חמישי": 4, "שישי": 5, "שבת": 6}
EN_DAYS = {"sunday": 0, "monday": 1, "tuesday": 2, "wednesday": 3, "thursday": 4, "friday": 5, "saturday": 6,
           "sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6}
PARTS_OF_DAY = [
    (r"אחה\"?צ|אחר\s*הצהר(?:יי|י)ם|afternoon", 15),
    (r"בבוקר|בוקר|morning", 9),
    (r"בצהר(?:יי|י)ם|צהר(?:יי|י)ם|noon|midday", 12),
    (r"בערב|ערב|evening|tonight", 19),
    (r"בלילה|לילה|night", 21),
]
NUM_WORDS = {"אחת": 1, "אחד": 1, "שתיים": 2, "שניים": 2, "שתי": 2, "שני": 2, "שלוש": 3, "שלושה": 3, "ארבע": 4,
             "ארבעה": 4, "חמש": 5, "חמישה": 5, "שש": 6, "שישה": 6, "שבע": 7, "שבעה": 7, "שמונה": 8, "תשע": 9,
             "תשעה": 9, "עשר": 10, "עשרה": 10, "חצי": 0.5, "a": 1, "an": 1, "one": 1, "two": 2, "three": 3,
             "four": 4, "five": 5, "ten": 10}


@dataclass
class When:
    dt: datetime
    text: str  # the matched expression
    has_time: bool


def _num(s: str) -> float | None:
    s = s.strip()
    if re.fullmatch(r"\d+(?:\.\d+)?", s):
        return float(s)
    return NUM_WORDS.get(s)


def _relative(text: str, now: datetime) -> When | None:
    t = text
    pats = [
        (r"בעוד\s+חצי\s+שעה|in\s+half\s+an\s+hour", lambda m: timedelta(minutes=30)),
        (r"בעוד\s+רבע\s+שעה", lambda m: timedelta(minutes=15)),
        (r"בעוד\s+שעתיים|in\s+two\s+hours", lambda m: timedelta(hours=2)),
        (r"בעוד\s+שעה|in\s+an?\s+hour|in\s+1\s+hour", lambda m: timedelta(hours=1)),
        (r"בעוד\s+יומיים|in\s+two\s+days", lambda m: timedelta(days=2)),
        (r"בעוד\s+יום|in\s+a\s+day", lambda m: timedelta(days=1)),
        (r"בעוד\s+שבועיים|in\s+two\s+weeks", lambda m: timedelta(days=14)),
        (r"בעוד\s+שבוע|in\s+a\s+week", lambda m: timedelta(days=7)),
        (r"בעוד\s+(\S+)\s+דקות|in\s+(\S+)\s+min(?:ute)?s?", lambda m: _td(m, "minutes")),
        (r"בעוד\s+(\S+)\s+שעות|in\s+(\S+)\s+hours?", lambda m: _td(m, "hours")),
        (r"בעוד\s+(\S+)\s+ימים|in\s+(\S+)\s+days?", lambda m: _td(m, "days")),
        (r"בעוד\s+(\S+)\s+שבועות|in\s+(\S+)\s+weeks?", lambda m: _td(m, "weeks")),
    ]
    for pat, fn in pats:
        m = re.search(pat, t, re.I)
        if m:
            td = fn(m)
            if td is None:
                continue
            dt = now + td
            has_time = td < timedelta(days=1)
            if not has_time:
                hm = _time_of_day(t)
                if hm:
                    dt = local_dt_at(now.tzinfo, dt, *hm)  # type: ignore[arg-type]
                    has_time = True
            return When(dt.replace(second=0, microsecond=0), m.group(0), has_time)
    return None


def _td(m: re.Match, unit: str) -> timedelta | None:
    raw = next((g for g in m.groups() if g), None)
    n = _num(raw or "")
    if n is None or n <= 0 or n > 1000:
        return None
    return timedelta(**{unit: n})


def _time_of_day(t: str) -> tuple[int, int] | None:
    # 14:30 / ב-14:30 / בשעה 9 / ב-10 / at 5pm / 5 pm
    m = re.search(r"(?:בשעה|ב-?|at)?\s*(\d{1,2}):(\d{2})", t, re.I)
    hh = mm = None
    if m:
        hh, mm = int(m.group(1)), int(m.group(2))
    else:
        m = re.search(r"(?:בשעה\s*|ב-|\bat\s+|(?<![\w֐-׿])ב)(\d{1,2})(?!\d|[/.]\d)\s*(am|pm)?", t, re.I)
        if m:
            hh, mm = int(m.group(1)), 0
            if m.group(2):
                if m.group(2).lower() == "pm" and hh < 12:
                    hh += 12
                if m.group(2).lower() == "am" and hh == 12:
                    hh = 0
        else:
            m = re.search(r"\b(\d{1,2})\s*(am|pm)\b", t, re.I)
            if m:
                hh, mm = int(m.group(1)), 0
                if m.group(2).lower() == "pm" and hh < 12:
                    hh += 12
    part = None
    for pat, hour in PARTS_OF_DAY:
        if re.search(pat, t, re.I):
            part = hour
            break
    if hh is None:
        return (part, 0) if part is not None else None
    if part is not None and part >= 15 and hh < 12:
        hh += 12  # "ב-8 בערב"
    if not (0 <= hh < 24 and 0 <= (mm or 0) < 60):
        return None
    return hh, mm or 0


def _day(text: str, now: datetime) -> tuple[datetime, str] | None:
    t = text
    today = now
    m = re.search(r"מחרתיים|day after tomorrow", t, re.I)
    if m:
        return today + timedelta(days=2), m.group(0)
    m = re.search(r"מחר|tomorrow", t, re.I)
    if m:
        return today + timedelta(days=1), m.group(0)
    m = re.search(r"היום|today|tonight", t, re.I)
    if m:
        return today, m.group(0)
    m = re.search(r"(?:ב?שבוע\s+הבא|next\s+week)", t, re.I)
    if m:
        days_to_sunday = (7 - heb_weekday_index(today)) % 7 or 7
        return today + timedelta(days=days_to_sunday), m.group(0)
    m = re.search(r"(?:עד\s+)?סוף\s+השבוע|end\s+of\s+(?:the\s+)?week", t, re.I)
    if m:
        delta = (4 - heb_weekday_index(today)) % 7  # Thursday = end of Israeli work week
        return today + timedelta(days=delta), m.group(0)
    m = re.search(r"(?:ב?יום\s+)(ראשון|שני|שלישי|רביעי|חמישי|שישי|שבת)|(?<![֐-׿])ב?(שבת)(?![֐-׿])", t)
    if m:
        name = m.group(1) or m.group(2)
        target = HEB_DAYS[name]
        delta = (target - heb_weekday_index(today)) % 7 or 7
        return today + timedelta(days=delta), m.group(0)
    m = re.search(r"\b(?:on\s+|next\s+)?(sunday|monday|tuesday|wednesday|thursday|friday|saturday)\b", t, re.I)
    if m:
        target = EN_DAYS[m.group(1).lower()]
        delta = (target - heb_weekday_index(today)) % 7 or 7
        return today + timedelta(days=delta), m.group(0)
    m = re.search(r"(?<!\d)(\d{1,2})[/.](\d{1,2})(?:[/.](\d{2,4}))?(?!\d)", t)
    if m:
        d, mo = int(m.group(1)), int(m.group(2))
        y = int(m.group(3)) if m.group(3) else today.year
        if y < 100:
            y += 2000
        try:
            cand = today.replace(year=y, month=mo, day=d)
        except ValueError:
            return None
        if not m.group(3) and cand.date() < today.date():
            try:
                cand = cand.replace(year=y + 1)
            except ValueError:
                return None
        return cand, m.group(0)
    return None


def parse_when(text: str, now: datetime, default_hour: int = DEFAULT_HOUR) -> When | None:
    """Parse a future point in time from free text. Returns None if the text has
    no explicit date/time expression."""
    if not text:
        return None
    rel = _relative(text, now)
    if rel:
        return rel
    day = _day(text, now)
    hm = _time_of_day(text)
    tz: ZoneInfo = now.tzinfo  # type: ignore[assignment]
    if day is None and hm is None:
        return None
    if day is None:
        base, matched = now, ""
        dt = local_dt_at(tz, base, *hm)  # type: ignore[misc]
        if dt <= now:
            dt = local_dt_at(tz, base + timedelta(days=1), *hm)  # type: ignore[misc]
        return When(dt, matched or "time", True)
    base, matched = day
    if hm is None:
        if base.date() == now.date():
            dt = now + timedelta(hours=1)
            return When(dt.replace(second=0, microsecond=0), matched, False)
        return When(local_dt_at(tz, base, default_hour, 0), matched, False)
    dt = local_dt_at(tz, base, *hm)
    if dt <= now and base.date() == now.date():
        dt = dt + timedelta(days=1)
    return When(dt, matched, True)


DEADLINE_RX = re.compile(
    r"(?:עד|לא\s+יאוחר\s+מ|דדליין|deadline|due|by|until|before)\s*[:\-]?\s*(.{2,40})", re.I
)


def parse_deadline(text: str, now: datetime) -> When | None:
    """A deadline mentioned in a message ("עד יום חמישי", "by Friday").
    Only explicit expressions after a deadline keyword count."""
    for m in DEADLINE_RX.finditer(text or ""):
        w = parse_when(m.group(1), now, default_hour=18)
        if w:
            return When(w.dt, m.group(0).strip(), w.has_time)
    return None
