"""Time helpers. Everything is stored as unix seconds and shown in the owner's
time zone (Asia/Jerusalem by default) - zoneinfo handles DST transitions."""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

HEB_WEEKDAYS = ["ראשון", "שני", "שלישי", "רביעי", "חמישי", "שישי", "שבת"]  # Sunday first
_clock_offset = 0  # tests may shift time


def now_ts() -> int:
    return int(time.time()) + _clock_offset


def set_clock_offset(seconds: int) -> None:  # test helper
    global _clock_offset
    _clock_offset = seconds


def tz_of(name: str) -> ZoneInfo:
    return ZoneInfo(name)


def to_local(ts: int, tz: ZoneInfo) -> datetime:
    return datetime.fromtimestamp(ts, tz)


def local_now(tz: ZoneInfo) -> datetime:
    return to_local(now_ts(), tz)


def heb_weekday_index(d: datetime) -> int:
    """0 = Sunday ... 6 = Saturday (Israeli week)."""
    return (d.weekday() + 1) % 7


def fmt_time(ts: int, tz: ZoneInfo) -> str:
    return to_local(ts, tz).strftime("%H:%M")


def fmt_date(ts: int, tz: ZoneInfo) -> str:
    return to_local(ts, tz).strftime("%d/%m")


def fmt_when(ts: int | None, tz: ZoneInfo) -> str:
    """Short human date: היום 10:30 / אתמול 18:02 / יום ג׳ 14/05 09:00."""
    if not ts:
        return ""
    d = to_local(ts, tz)
    today = local_now(tz).date()
    delta = (d.date() - today).days
    hm = d.strftime("%H:%M")
    if delta == 0:
        return f"היום {hm}"
    if delta == -1:
        return f"אתמול {hm}"
    if delta == 1:
        return f"מחר {hm}"
    return f"יום {HEB_WEEKDAYS[heb_weekday_index(d)]} {d.strftime('%d/%m')} {hm}"


def fmt_age(seconds: int) -> str:
    """Duration in Hebrew: 5 דקות / 3 שעות / יומיים / 4 ימים."""
    seconds = max(0, int(seconds))
    if seconds < 3600:
        m = max(1, seconds // 60)
        return "דקה" if m == 1 else f"{m} דקות"
    if seconds < 86400:
        h = seconds // 3600
        return {1: "שעה", 2: "שעתיים"}.get(h, f"{h} שעות")
    d = seconds // 86400
    return {1: "יום", 2: "יומיים"}.get(d, f"{d} ימים")


def local_date_str(tz: ZoneInfo, ts: int | None = None) -> str:
    return to_local(ts if ts is not None else now_ts(), tz).strftime("%Y-%m-%d")


def parse_hhmm(value: str) -> tuple[int, int]:
    h, m = value.strip().split(":")
    hh, mm = int(h), int(m)
    if not (0 <= hh < 24 and 0 <= mm < 60):
        raise ValueError("bad time")
    return hh, mm


def local_dt_at(tz: ZoneInfo, date_: datetime, hh: int, mm: int) -> datetime:
    """Wall-clock time on that local date. For a non-existent time (spring
    forward) zoneinfo shifts forward; for an ambiguous one (fall back) fold=0
    picks the first occurrence - either way exactly one instant per day."""
    return datetime(date_.year, date_.month, date_.day, hh, mm, tzinfo=tz)


def start_of_local_day(tz: ZoneInfo, ts: int | None = None) -> int:
    d = to_local(ts if ts is not None else now_ts(), tz)
    return int(datetime(d.year, d.month, d.day, tzinfo=tz).timestamp())


def in_window(now_local: datetime, start: str, end: str) -> bool:
    """True if local wall time is within [start, end), which may wrap midnight."""
    sh, sm = parse_hhmm(start)
    eh, em = parse_hhmm(end)
    cur = now_local.hour * 60 + now_local.minute
    s, e = sh * 60 + sm, eh * 60 + em
    if s == e:
        return False
    if s < e:
        return s <= cur < e
    return cur >= s or cur < e


def window_end_ts(now_local: datetime, end: str) -> int:
    eh, em = parse_hhmm(end)
    cand = local_dt_at(now_local.tzinfo, now_local, eh, em)  # type: ignore[arg-type]
    if cand <= now_local:
        cand = local_dt_at(now_local.tzinfo, now_local + timedelta(days=1), eh, em)  # type: ignore[arg-type]
    return int(cand.timestamp())
