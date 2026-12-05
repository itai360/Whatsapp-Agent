"""Daily (08:00) and weekly (Sunday 08:00) digests, Asia/Jerusalem.

Built only from data the owner made readable; counts are computed from the
database at send time, never estimated. If the WhatsApp connection is down or
a history sync is still running, the digest says so instead of pretending to
be complete. Inactive chats are skipped automatically (only items exist for
chats with activity), hidden / never_store chats never appear.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .conversation import MenuItem
from .extraction import short
from .tasks import Task
from .timeutil import HEB_WEEKDAYS, fmt_date, fmt_when, heb_weekday_index, local_now, now_ts, start_of_local_day
from .views import SEP, connection_line, task_line

if TYPE_CHECKING:  # pragma: no cover
    from .service import AgentService

PER_SECTION = 5


def _section(svc, title: str, tasks: list[Task], items: list[MenuItem], lines: list[str], limit: int) -> None:
    if not tasks:
        return
    lines.append("")
    lines.append(f"*{title} ({len(tasks)})*")
    for t in tasks[:limit]:
        items.append(MenuItem(short(t.title, 24), "task", {"task_id": t.id}, ver=t.updated_at))
        lines.append(task_line(t, svc, len(items)))
    if len(tasks) > limit:
        lines.append(f"   ➕ עוד {len(tasks) - limit}")


def daily(svc: "AgentService", short_mode: bool | None = None) -> tuple[str, list[MenuItem]]:
    if short_mode is None:
        short_mode = bool(svc.settings.get("short_mode"))
    now = local_now(svc.tz)
    day0 = start_of_local_day(svc.tz)
    limit = 3 if short_mode else PER_SECTION
    hour = now.hour
    greet = "בוקר טוב" if 4 <= hour < 12 else ("צהריים טובים" if hour < 17 else "ערב טוב")
    lines = [f"🌅 *{greet}! סיכום יומי* · יום {HEB_WEEKDAYS[heb_weekday_index(now)]} {now:%d/%m}"]
    conn = connection_line(svc)
    if not conn.startswith("🟢 מחובר") or "⚠️" in conn:
        lines.append(conn)
    items: list[MenuItem] = []
    used: set[int] = set()

    def take(ts: list[Task]) -> list[Task]:
        out = [t for t in ts if t.id not in used]
        used.update(t.id for t in out)
        return out

    urgent = take(svc.tasks.list(min_priority="high", limit=20) +
                  svc.tasks.list(due_before=now_ts() + 86400, limit=20))
    urgent = sorted({t.id: t for t in urgent}.values(), key=lambda t: (t.due_at or 2**40, t.waiting_since))
    waiting = take(svc.tasks.list(kinds=("followup",), limit=30))
    commitments = take(svc.tasks.list(kinds=("commitment",), limit=30))
    quotes = take(svc.tasks.list(kinds=("quote",), limit=30))
    invoices = take(svc.tasks.list(kinds=("invoice",), limit=30))
    deadlines = take(svc.tasks.list(due_before=now_ts() + 7 * 86400, limit=30))
    client_wait = take(svc.tasks.list(kinds=("client_wait",), waiting_longer_than=2 * 86400, limit=30))

    _section(svc, "🔥 דחוף / יעד היום", urgent, items, lines, limit)
    _section(svc, "⏳ מחכים לך", waiting, items, lines, limit)
    _section(svc, "🤝 הבטחת", commitments, items, lines, limit)
    _section(svc, "💰 הצעות מחיר", quotes, items, lines, limit)
    _section(svc, "🧾 חשבוניות להוצאה", invoices, items, lines, limit)
    if getattr(svc, "calendar", None):
        evs = svc.calendar.upcoming(days=2)
        if evs:
            lines += ["", f"*📆 היום ומחר ({len(evs)})*"]
            for e in evs[:limit]:
                lines.append(f"• {fmt_when(e['start_ts'], svc.tz)} - {short(e['title'], 60)}" +
                             ("" if e["status"] == "added" else " _(עוד לא בלו\"ז)_"))
    if not short_mode:
        _section(svc, "📅 דדליינים השבוע", deadlines, items, lines, limit)
        _section(svc, "⌛ מחכה ללקוח (מעל יומיים)", client_wait, items, lines, limit)
        mentions = svc.store.messages(since=day0 - 86400, limit=40)
        mentions = [m for m in mentions if m.mentions_me and m.is_group]
        if mentions:
            lines += ["", f"*👥 הוזכרת בקבוצות ({len(mentions)})*"]
            for m in mentions[:limit]:
                lines.append(f"• *{m.chat_name}* · {m.who}: \"{short(m.content, 60)}\"")
        docs = svc.store.documents(since=day0 - 86400, limit=10)
        if docs:
            lines += ["", f"*📎 קבצים חדשים ({len(docs)})*"]
            for m in docs[:limit]:
                lines.append(f"• {m.filename or m.media_type} · {m.who} · {m.chat_name}")
        act = svc.store.activity(since=day0 - 86400, limit=50)
        if act:
            total = sum(a["messages"] for a in act)
            lines += ["", f"💬 פעילות מאתמול: {total} הודעות ב-{len(act)} צ'אטים"]
    if len(items) == 0 and len(lines) <= 2:
        lines += ["", "אין משהו פתוח שדורש אותך כרגע ✨"]
    reminders = svc.db.query("SELECT text, due_at FROM reminders WHERE status = 'pending' AND due_at < ? ORDER BY due_at",
                             (day0 + 86400,))
    if reminders:
        lines += ["", "*⏰ תזכורות להיום*"] + [f"• {fmt_when(r['due_at'], svc.tz)} - {short(r['text'], 60)}" for r in reminders[:5]]
    new_chats = svc.perms.count_new_chats()
    if new_chats:
        lines += ["", f"🆕 {new_chats} צ'אטים חדשים ממתינים להרשאה - כתוב *הרשאות*"]
    lines += ["", SEP, "השב מספר לפרטים · *תפריט* · *" + ("מצב מלא" if short_mode else "מצב קצר") + "*"]
    return "\n".join(lines), items


def weekly(svc: "AgentService") -> tuple[str, list[MenuItem]]:
    now = local_now(svc.tz)
    week_ago = now_ts() - 7 * 86400
    db = svc.db
    vis = svc.tasks._vis()
    created = db.scalar(f"SELECT COUNT(1) FROM tasks t WHERE t.created_at >= ? AND {vis}", (week_ago,), 0)
    closed = db.scalar(f"SELECT COUNT(1) FROM tasks t WHERE t.closed_at >= ? AND t.status = 'done' AND {vis}", (week_ago,), 0)
    auto_closed = db.scalar(f"SELECT COUNT(1) FROM tasks t WHERE t.closed_at >= ? AND t.closed_by = 'auto' AND {vis}",
                            (week_ago,), 0)
    act = svc.store.activity(since=week_ago, limit=5)
    lines = [f"🗓️ *סיכום שבועי* · {fmt_date(week_ago, svc.tz)}-{now:%d/%m}"]
    conn = connection_line(svc)
    if not conn.startswith("🟢 מחובר"):
        lines.append(conn)
    lines += ["", f"📥 נפתחו {created} פריטים · ✅ נסגרו {closed} ({auto_closed} אוטומטית)"]
    items: list[MenuItem] = []
    still = svc.tasks.list(kinds=("followup", "quote"), waiting_longer_than=3 * 86400, limit=20)
    _section(svc, "⏳ עדיין מחכים לך (מעל 3 ימים)", still, items, lines, PER_SECTION)
    commits = svc.tasks.list(kinds=("commitment",), limit=20)
    _section(svc, "🤝 הבטחות פתוחות", commits, items, lines, PER_SECTION)
    _section(svc, "🧾 חשבוניות שעוד לא יצאו", svc.tasks.list(kinds=("invoice",), limit=20), items, lines, PER_SECTION)
    upcoming = svc.tasks.list(due_before=now_ts() + 7 * 86400, limit=20)
    upcoming = [t for t in upcoming if t.id not in {i.args.get("task_id") for i in items}]
    _section(svc, "📅 בשבוע הקרוב", upcoming, items, lines, PER_SECTION)
    if act:
        lines += ["", "*💬 הצ'אטים הפעילים*"] + [f"• {a['name']} - {a['messages']} הודעות" for a in act]
    docs = svc.store.documents(since=week_ago, limit=50)
    if docs:
        lines.append(f"📎 {len(docs)} קבצים התקבלו השבוע · כתוב *מסמכים*")
    lines += ["", SEP, "השב מספר לפרטים · *תפריט*"]
    return "\n".join(lines), items
