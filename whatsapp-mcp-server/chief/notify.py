"""Reminders and proactive notifications.

Notifications are deduplicated (dedupe_key), deferred during quiet hours,
capped per day, and respect mutes (by kind / chat / client / task). Reminders
the owner set explicitly always fire on time, even during quiet hours.
"""

from __future__ import annotations

import json

from .db import Database
from .hebrew import frm
from .readable import clean, count, describe, fmt_due, label, quote_line
from .settings import Settings
from .tasks import Tasks
from .timeutil import (
    fmt_age,
    fmt_when,
    in_window,
    local_now,
    now_ts,
    start_of_local_day,
    window_end_ts,
)

WAITING_NUDGE_MAX_AGE = 48 * 3600
LEVELS = ("critical", "high", "normal", "low")
OVERDUE_WINDOW = 3 * 86400  # an overdue promise older than this belongs in the digest, not in a push
WAITING_OTHERS_MAX = 14 * 86400
ARM_GRACE = 3600  # messages from the hour before the first start still count as new


class Reminders:
    def __init__(self, db: Database):
        self.db = db

    def add(self, text: str, due_at: int, task_id: int | None = None, chat_jid: str = "", source: str = "owner") -> int:
        cur = self.db.execute(
            "INSERT INTO reminders(task_id, chat_jid, text, due_at, status, source, created_at) VALUES (?,?,?,?, 'pending', ?, ?)",
            (task_id, chat_jid, text[:500], due_at, source, now_ts()))
        return cur.lastrowid

    def due(self) -> list[dict]:
        return [dict(r) for r in self.db.query(
            "SELECT * FROM reminders WHERE status = 'pending' AND due_at <= ? ORDER BY due_at LIMIT 20", (now_ts(),))]

    def claim(self, rid: int) -> bool:
        return self.db.execute("UPDATE reminders SET status = 'sent', sent_at = ? WHERE id = ? AND status = 'pending'",
                               (now_ts(), rid)).rowcount == 1

    def upcoming(self, limit: int = 10) -> list[dict]:
        return [dict(r) for r in self.db.query(
            "SELECT * FROM reminders WHERE status = 'pending' ORDER BY due_at LIMIT ?", (limit,))]

    def cancel(self, rid: int) -> bool:
        return self.db.execute("UPDATE reminders SET status = 'cancelled' WHERE id = ? AND status = 'pending'",
                               (rid,)).rowcount == 1


class Notifier:
    def __init__(self, db: Database, settings: Settings, tasks: Tasks, tz):
        self.db = db
        self.settings = settings
        self.tasks = tasks
        self.tz = tz

    # -- creation -------------------------------------------------------------------------
    def add(self, kind: str, text: str, dedupe_key: str, task_id: int | None = None, chat_jid: str = "",
            urgent: bool = False, send_after: int = 0, level: str | None = None,
            data: dict | None = None) -> int | None:
        """level: critical (always, even past the daily cap) / high / normal / low
        (low never pushes - it waits for the digest)."""
        level = level or ("critical" if urgent else "high")
        if level not in LEVELS:
            raise ValueError(level)
        if level == "low":
            return None
        cur = self.db.execute(
            "INSERT OR IGNORE INTO notifications(kind, dedupe_key, chat_jid, task_id, text, urgent, status, created_at, "
            "send_after, level, data) VALUES (?,?,?,?,?,?, 'pending', ?, ?, ?, ?)",
            (kind, dedupe_key, chat_jid, task_id, text, 1 if level == "critical" else 0, now_ts(), send_after, level,
             json.dumps(data, ensure_ascii=False) if data else ""))
        return cur.lastrowid if cur.rowcount else None

    def armed_since(self) -> int:
        """Proactive nudges only cover messages that arrived around or after the
        assistant's first start - the first (history) sync must not flood the
        owner with old items; those belong in the digest."""
        since = self.db.kv_get("notify_since")
        if since is None:
            since = now_ts()
            self.db.kv_set("notify_since", since)
        return int(since)

    def recently_notified(self, task_id: int, within: int = 12 * 3600) -> bool:
        return bool(self.db.one("SELECT 1 FROM notifications WHERE task_id = ? AND status = 'sent' AND sent_at >= ?",
                                (task_id, now_ts() - within)))

    def from_tasks(self, new_urgent: list[int]) -> None:
        """Generate notifications from the task state (idempotent)."""
        armed = self.armed_since()
        for tid in new_urgent:
            t = self.tasks.get(tid)
            if t and t.is_open and t.waiting_since >= armed - ARM_GRACE:
                who = t.person_name or t.chat_name
                where = f" (בקבוצה {t.chat_name})" if t.chat_jid.endswith("@g.us") and t.chat_name != who else ""
                due = f"\n⏰ צריך עד {fmt_due(t.due_at, self.tz)}" if t.due_at else ""
                self.add("urgent", f"🔥 *הודעה דחופה {frm(who)}*{where}\n\"{clean(t.quote, 200)}\"{due}",
                         f"urgent:{t.id}", task_id=t.id, chat_jid=t.chat_jid, urgent=True)
        for t in self.tasks.list(kinds=("invoice",), limit=20):
            if t.waiting_since >= armed - ARM_GRACE and now_ts() - t.waiting_since <= WAITING_NUDGE_MAX_AGE:
                amount = (t.details or {}).get("amount")
                self.add("invoice", f"🧾 *בקשה לחשבונית {frm(t.person_name or t.chat_name)}*" + (f" ({amount})" if amount else "") +
                         f"\nההודעה: \"{clean(t.quote, 140)}\"\nכתבי *חשבוניות* לפרטים.",
                         f"invoice:{t.id}", task_id=t.id, chat_jid=t.chat_jid)
        cal = getattr(self, "calendar", None)  # set by the agent service
        if cal is not None:
            for e in cal.list(("suggested",), limit=20):
                if e["origin"] == "auto" and e["created_at"] >= armed - ARM_GRACE:
                    self.add("event", f"📆 זיהיתי *{e['title']}* - {fmt_when(e['start_ts'], self.tz)}\n"
                                      "כתבי *אירועים* כדי להוסיף ליומן גוגל או אפל.",
                             f"event:{e['id']}", chat_jid=e["chat_jid"])
        hours = int(self.settings.get("notify_waiting_hours") or 0)
        if hours:
            for t in self.tasks.list(kinds=("followup", "quote"), waiting_longer_than=hours * 3600, limit=20):
                if t.waiting_since < armed - ARM_GRACE or now_ts() - t.waiting_since > WAITING_NUDGE_MAX_AGE:
                    continue  # old items belong in the digest, not in a push
                if t.priority in ("urgent", "high", "normal"):
                    self.add("waiting", f"⏳ *{t.person_name or t.chat_name} מחכה לתשובה ממך כבר {fmt_age(now_ts() - t.waiting_since)}*\n"
                                        f"ההודעה: \"{clean(t.quote, 140)}\"",
                             f"waiting:{t.id}", task_id=t.id, chat_jid=t.chat_jid)
        soon = now_ts() + 2 * 3600
        for t in self.tasks.list(due_before=soon, limit=20):
            if t.due_at and t.due_at >= now_ts() - 3600:
                headline, label, quote = describe(t)
                q = quote_line(label, quote, 140, indent="")
                self.add("deadline", f"⏰ *המועד מתקרב - {fmt_due(t.due_at, self.tz)}*\n{headline}" + (f"\n{q}" if q else ""),
                         f"deadline:{t.id}:{t.due_at}",
                         task_id=t.id, chat_jid=t.chat_jid, urgent=True)

    def proactive(self) -> None:
        """State-based alerts that need no new message: a promise to the owner
        that passed its date, a long wait for a supplier / client, a promise the
        owner made that is overdue. Only items detected after the assistant
        started (history goes to the digest), each alert once."""
        armed = self.armed_since() - ARM_GRACE
        ts = now_ts()
        days = int(self.settings.get("waiting_others_days") or 3)
        for t in self.tasks.list(kinds=("client_wait",), limit=100):
            if t.waiting_since < armed:
                continue
            who = t.person_name or t.chat_name
            if t.due_at and ts - OVERDUE_WINDOW <= t.due_at < ts:
                promised = (t.details or {}).get("type") == "promise" or (t.details or {}).get("promised")
                head = (f"⏰ *עוד לא הגיע מה שהובטח לך {frm(who)}*\nהמועד היה {fmt_due(t.due_at, self.tz)}"
                        f"\nההודעה: \"{clean(t.quote, 140)}\"" if promised else
                        f"⏰ *עוד לא הגיע מה שביקשת {frm(who)}*\nביקשת עד {fmt_due(t.due_at, self.tz)}"
                        f"\nכתבת: \"{clean(t.quote, 140)}\"")
                self.add("overdue_promise", head, f"overdue:{t.id}:{t.due_at}",
                         task_id=t.id, chat_jid=t.chat_jid, level="high")
            elif not t.due_at and days * 86400 <= ts - t.waiting_since <= WAITING_OTHERS_MAX and t.priority != "low":
                self.add("waiting_others", f"⏳ *את מחכה לתשובה {frm(who)} כבר {fmt_age(ts - t.waiting_since)}*\n"
                                           f"כתבת: \"{clean(t.quote, 140)}\"",
                         f"waiting_others:{t.id}", task_id=t.id, chat_jid=t.chat_jid, level="normal")
        for t in self.tasks.list(kinds=("commitment", "task"), due_before=ts, limit=50):
            if t.waiting_since < armed or not t.due_at or t.due_at < ts - OVERDUE_WINDOW:
                continue
            headline, label, quote = describe(t)
            q = quote_line(label, quote, 140, indent="")
            self.add("overdue_commitment", f"⚠️ *עבר המועד - {headline}*\nהמועד היה {fmt_due(t.due_at, self.tz)}"
                     + (f"\n{q}" if q else ""),
                     f"overdue_c:{t.id}:{t.due_at}", task_id=t.id, chat_jid=t.chat_jid, level="high")

        self._project_risks(armed)

    def _project_risks(self, armed: int) -> None:
        """A task marked blocked in an active project may delay it: one alert per task, with what depends on
        it and the nearest date at stake. Phrased as a risk, never as a fact."""
        ts = now_ts()
        for t in self.tasks.list(statuses=("blocked",), limit=50):
            if not t.project_id or t.updated_at < armed:
                continue
            p = self.db.one("SELECT name, status FROM projects WHERE id = ?", (t.project_id,))
            if not p or p["status"] != "active":
                continue
            others = [o for o in self.tasks.list(project_id=t.project_id, limit=200) if o.id != t.id]
            deps = [o for o in others if o.id in self._dependents(t.id)]
            dated = sorted(o.due_at for o in [t, *others] if o.due_at and o.due_at >= ts - 86400)
            lines = [f"⚠️ *{p['name']} עלול להתעכב*", f"🚧 נתקע: {label(t, 80)}"]
            if deps:
                lines.append("🔗 " + count(len(deps), "עוד דבר אחד מחכה לזה", "עוד {n} דברים מחכים לזה") + ": "
                             + "; ".join(label(o, 40) for o in deps[:2]))
            if dated:
                lines.append(f"📅 המועד הקרוב בפרויקט: {fmt_due(dated[0], self.tz)}")
            self.add("project_risk", "\n".join(lines), f"project_risk:{t.id}:{t.updated_at}", task_id=t.id,
                     chat_jid=t.chat_jid, level="high")

    def _dependents(self, task_id: int) -> set[int]:
        """Tasks whose depends_on (a JSON list of task ids) includes this one."""
        out = set()
        for r in self.db.query("SELECT id, depends_on FROM tasks WHERE depends_on NOT IN ('', '[]')"):
            try:
                ids = {str(x) for x in json.loads(r[1] or "[]")}
            except (ValueError, TypeError):
                continue
            if str(task_id) in ids:
                out.add(r[0])
        return out

    # -- delivery decisions ---------------------------------------------------------------
    def muted(self, n: dict) -> bool:
        ts = now_ts()
        checks = [("kind", n["kind"]), ("chat", n.get("chat_jid") or ""), ("task", str(n.get("task_id") or ""))]
        t = self.tasks.get(n["task_id"]) if n.get("task_id") else None
        if t and t.client:
            checks.append(("client", t.client))
        for scope, value in checks:
            if value and self.db.one("SELECT 1 FROM mutes WHERE scope = ? AND value = ? AND (until_ts IS NULL OR until_ts > ?)",
                                     (scope, value, ts)):
                return True
        return False

    def ready(self) -> list[dict]:
        """Pending notifications that may be sent now. Applies mutes,
        closed-task suppression, quiet hours and the daily cap."""
        if not self.settings.get("notifications_enabled"):
            return []
        now = local_now(self.tz)
        rows = [dict(r) for r in self.db.query(
            "SELECT * FROM notifications WHERE status = 'pending' AND send_after <= ? ORDER BY urgent DESC, id LIMIT 20",
            (now_ts(),))]
        out = []
        quiet = in_window(now, self.settings.get("quiet_start"), self.settings.get("quiet_end"))
        cap = int(self.settings.get("max_notifications_per_day") or 0)
        sent_today = self.db.scalar("SELECT COUNT(1) FROM notifications WHERE status = 'sent' AND sent_at >= ?",
                                    (start_of_local_day(self.tz),), 0)
        picked_tasks: set[int] = set()
        for n in rows:
            t = self.tasks.get(n["task_id"]) if n.get("task_id") else None
            if n.get("task_id") and (t is None or not t.is_open or (t.snoozed_until or 0) > now_ts()):
                self._set(n["id"], "suppressed")
                continue
            if self.muted(n):
                self._set(n["id"], "suppressed")
                continue
            if n.get("task_id") and (n["task_id"] in picked_tasks or (
                    n["kind"] != "deadline" and self.recently_notified(n["task_id"]))):
                self._set(n["id"], "suppressed")  # one nudge per item; an approaching deadline may still alert
                continue
            if quiet:
                self.db.execute("UPDATE notifications SET send_after = ? WHERE id = ?",
                                (window_end_ts(now, self.settings.get("quiet_end")), n["id"]))
                continue
            if cap and sent_today >= cap and not n["urgent"]:
                continue  # stays pending; it will show up in the next digest anyway
            out.append(n)
            if n.get("task_id"):
                picked_tasks.add(n["task_id"])
            sent_today += 1
        return out

    def _set(self, nid: int, status: str, message_id: str = "") -> None:
        self.db.execute("UPDATE notifications SET status = ?, sent_at = CASE WHEN ? = 'sent' THEN ? ELSE sent_at END, "
                        "message_id = ? WHERE id = ?", (status, status, now_ts(), message_id, nid))

    def claim(self, nid: int) -> bool:
        return self.db.execute("UPDATE notifications SET status = 'sent', sent_at = ? WHERE id = ? AND status = 'pending'",
                               (now_ts(), nid)).rowcount == 1

    def mute(self, scope: str, value: str, until_ts: int | None = None) -> None:
        self.db.execute("INSERT INTO mutes(scope, value, until_ts, created_at) VALUES (?,?,?,?) "
                        "ON CONFLICT(scope, value) DO UPDATE SET until_ts = excluded.until_ts", (scope, value, until_ts, now_ts()))
