"""Persistent scheduler (runs inside the agent service every ~30 seconds).

Exactly-once semantics come from the database, not from timers:
  * digests: a digest_runs row (kind, local_date) is claimed with INSERT before
    anything is sent, so a restart, a second process or a slow tick can never
    send the same digest twice
  * missed jobs: if the service was down at 08:00 and comes back within
    CATCHUP_HOURS, the digest is still sent (marked as late); later than
    that it is skipped and recorded as 'missed'
  * DST: the target is computed from the local wall-clock time of that day
    with zoneinfo, so 08:00 stays 08:00 across the Israel DST switches
  * reminders / notifications are claimed with UPDATE ... WHERE status='pending'
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from .timeutil import (
    heb_weekday_index,
    local_date_str,
    local_dt_at,
    local_now,
    now_ts,
    parse_hhmm,
)

if TYPE_CHECKING:  # pragma: no cover
    from .service import AgentService

log = logging.getLogger("chief.scheduler")
CATCHUP_HOURS = 3
MAX_DIGEST_ATTEMPTS = 3


class Scheduler:
    def __init__(self, svc: AgentService):
        self.svc = svc

    def tick(self) -> dict:
        done: dict = {}
        svc = self.svc
        svc.approvals.expire()
        if svc.killed():
            return {"killed": True}
        done["daily"] = self._digest("daily")
        done["weekly"] = self._digest("weekly")
        done["review"] = self._digest("review")
        done["reminders"] = self._reminders()
        done["notifications"] = self._notifications()
        done["retention"] = self._retention()
        return done

    # -- digests ------------------------------------------------------------------------
    def _target(self, kind: str):
        s = self.svc.settings
        now = local_now(self.svc.tz)
        if kind == "daily":
            if not s.get("digest_enabled") or heb_weekday_index(now) not in s.get("digest_days"):
                return None
            hh, mm = parse_hhmm(s.get("digest_time"))
        elif kind == "review":
            if not s.get("review_enabled") or heb_weekday_index(now) != s.get("review_day"):
                return None
            hh, mm = parse_hhmm(s.get("review_time"))
        else:
            if not s.get("weekly_enabled") or heb_weekday_index(now) != s.get("weekly_day"):
                return None
            hh, mm = parse_hhmm(s.get("weekly_time"))
        target = local_dt_at(self.svc.tz, now, hh, mm)
        return now, target

    def _digest(self, kind: str) -> str:
        t = self._target(kind)
        if not t:
            return ""
        now, target = t
        if now < target:
            return ""
        date_key = local_date_str(self.svc.tz)
        db = self.svc.db
        row = db.one("SELECT status, error FROM digest_runs WHERE kind = ? AND local_date = ?", (kind, date_key))
        late = (now - target).total_seconds()
        if row is None:
            if late > CATCHUP_HOURS * 3600:
                db.execute("INSERT OR IGNORE INTO digest_runs(kind, local_date, status, started_at, error) "
                           "VALUES (?, ?, 'missed', ?, 'service was down')", (kind, date_key, now_ts()))
                return "missed"
            claimed = db.execute("INSERT OR IGNORE INTO digest_runs(kind, local_date, status, started_at) "
                                 "VALUES (?, ?, 'sending', ?)", (kind, date_key, now_ts())).rowcount
        elif row["status"] == "failed" and late <= CATCHUP_HOURS * 3600:
            prev = row["error"] or ""
            attempts = int(prev.split("|", 1)[0]) if prev[:1].isdigit() else 1
            if attempts >= MAX_DIGEST_ATTEMPTS:
                return ""
            claimed = db.execute("UPDATE digest_runs SET status = 'sending' WHERE kind = ? AND local_date = ? "
                                 "AND status = 'failed'", (kind, date_key)).rowcount
        else:
            return ""
        if not claimed:
            return ""
        try:
            res = self.svc.send_digest(kind, late_minutes=int(late // 60) if late > 600 else 0)
            ok = res.ok
            err = res.error
        except Exception as e:  # keep the scheduler alive
            log.exception("digest failed")
            ok, err = False, str(e)
        if ok:
            db.execute("UPDATE digest_runs SET status = 'sent', finished_at = ?, message_id = ?, error = NULL "
                       "WHERE kind = ? AND local_date = ?", (now_ts(), res.message_id, kind, date_key))
            return "sent"
        prev = db.scalar("SELECT error FROM digest_runs WHERE kind = ? AND local_date = ?", (kind, date_key), "") or ""
        n = int(prev.split("|", 1)[0]) + 1 if prev[:1].isdigit() else 1
        db.execute("UPDATE digest_runs SET status = 'failed', error = ? WHERE kind = ? AND local_date = ?",
                   (f"{n}|{err}"[:300], kind, date_key))
        return "failed"

    # -- reminders & notifications ---------------------------------------------------------
    def _reminders(self) -> int:
        n = 0
        for r in self.svc.reminders.due():
            if not self.svc.reminders.claim(r["id"]):
                continue
            self.svc.send_reminder(r)
            n += 1
        return n

    def _notifications(self) -> int:
        n = 0
        for note in self.svc.notifier.ready():
            if not self.svc.notifier.claim(note["id"]):
                continue
            self.svc.send_notification(note)
            n += 1
        return n

    def _retention(self) -> int:
        days = int(self.svc.settings.get("retention_days") or 0)
        if not days:
            return 0
        now = local_now(self.svc.tz)
        key = local_date_str(self.svc.tz)
        if now.hour < 3 or self.svc.db.kv_get("retention_last") == key:
            return 0
        self.svc.db.kv_set("retention_last", key)
        return self.svc.perms.apply_retention(days)
