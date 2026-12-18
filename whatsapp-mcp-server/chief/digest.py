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
from .hebrew import frm
from .readable import clean, count, media_name
from .tasks import Task
from .timeutil import (
    HEB_WEEKDAYS,
    fmt_date,
    fmt_when,
    heb_weekday_index,
    local_now,
    now_ts,
    start_of_local_day,
    to_local,
)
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


def daily(svc: AgentService, short_mode: bool | None = None) -> tuple[str, list[MenuItem]]:
    """Morning snapshot: three counts, then "to handle today", "waiting for
    you", "waiting for others" and today's meetings, then the rest."""
    if short_mode is None:
        short_mode = bool(svc.settings.get("short_mode"))
    now = local_now(svc.tz)
    day0 = start_of_local_day(svc.tz)
    day_end = day0 + 86400
    limit = 3 if short_mode else PER_SECTION
    hour = now.hour
    greet = "בוקר טוב" if 4 <= hour < 12 else ("צהריים טובים" if hour < 17 else "ערב טוב")
    lines = [f"🌅 *{greet}* · סיכום יומי ליום {HEB_WEEKDAYS[heb_weekday_index(now)]} {now:%d/%m}"]
    conn = connection_line(svc)
    if not conn.startswith("🟢 מחובר") or "⚠️" in conn:
        lines.append(conn)
    items: list[MenuItem] = []
    used: set[int] = set()

    def take(ts: list[Task]) -> list[Task]:
        out = [t for t in ts if t.id not in used]
        used.update(t.id for t in out)
        return out

    B = "business"  # personal life gets its own section, never mixed into the business lists
    urgent_all = (svc.tasks.list(min_priority="high", domain=B, limit=50)
                  + svc.tasks.list(due_before=day_end, domain=B, limit=50))
    urgent_all = sorted({t.id: t for t in urgent_all}.values(), key=lambda t: (t.due_at or 2**40, t.waiting_since))
    summary_at = len(lines)  # one sentence with the same numbers as the sections below, filled in at the end

    today = take(urgent_all) + take(svc.tasks.list(kinds=("commitment", "task"), domain=B, limit=30))
    waiting = take(svc.tasks.list(kinds=("followup", "quote"), domain=B, limit=30))
    others = take(svc.tasks.list(kinds=("client_wait",), domain=B, limit=30))
    invoices = take(svc.tasks.list(kinds=("invoice",), domain=B, limit=30))
    deadlines = take(svc.tasks.list(due_before=now_ts() + 7 * 86400, domain=B, limit=30))
    personal = take(svc.tasks.list(domain="personal", limit=30))

    _section(svc, "❗ לטיפול היום", today, items, lines, limit)
    _section(svc, "💬 מחכים לתשובה ממך", waiting, items, lines, limit)
    _section(svc, "⏳ את מחכה לאחרים", others, items, lines, limit)
    meetings = 0
    if getattr(svc, "calendar", None):
        evs = svc.calendar.upcoming(days=2)
        todays = [e for e in evs if e["start_ts"] < day_end]
        tomorrow = [e for e in evs if day_end <= e["start_ts"] < day_end + 86400]
        meetings = len(todays)
        if todays:
            lines += ["", f"*📆 פגישות היום ({len(todays)})*"]
            for e in todays[:limit]:
                when = "כל היום" if e["all_day"] else f"{to_local(e['start_ts'], svc.tz):%H:%M}"
                lines.append(f"• {when} - {short(e['title'], 60)}" +
                             ("" if e["status"] == "added" else " _(עוד לא בלו\"ז)_"))
        if tomorrow:
            lines.append(f"📆 מחר: {len(tomorrow)} " + ("פגישה" if len(tomorrow) == 1 else "פגישות") + " · *אירועים*")
    _section(svc, "🧾 חשבוניות להוצאה", invoices, items, lines, limit)
    _section(svc, "🏠 אישי", personal, items, lines, limit)
    life: list[str] = []
    if getattr(svc, "personal", None):
        from .personal_views import digest_lines

        life = digest_lines(svc)
        if life:
            lines += ([] if personal else ["", "*🏠 אישי*"]) + life
    snd = getattr(svc, "snd", None)
    snd_today = snd.today_cached() if snd else None
    if snd_today and (snd_today.get("tasks") or snd_today.get("meetings")):
        from .snd import day_lines

        lines += ["", "*🗂️ מ-SND היום*", *day_lines(snd_today, svc.tz, limit), "_לסימון בוצע: כתבי *SND*_"]
        meetings += len(snd_today.get("meetings") or []) + len(snd_today.get("tasks") or [])
    if not short_mode:
        _section(svc, "📅 דדליינים השבוע", deadlines, items, lines, limit)
        mentions = svc.store.messages(since=day0 - 86400, limit=40)
        # kindergarten groups never show here: what matters there comes in their own summary
        mentions = [m for m in mentions if m.mentions_me and m.is_group
                    and svc.domains.profile(m.chat_jid)["role"] != "school"]
        if mentions:
            lines += ["", f"*👥 הוזכרת בקבוצות ({len(mentions)})*"]
            for m in mentions[:limit]:
                lines.append(f"• {m.who} בקבוצה *{m.chat_name}*: \"{clean(m.content, 80)}\"")
        docs = svc.store.documents(since=day0 - 86400, limit=10)
        if docs:
            lines += ["", f"*📎 קבצים חדשים ({len(docs)})*"]
            for m in docs[:limit]:
                what = media_name(m)
                where = f" (בקבוצה {m.chat_name})" if m.is_group and m.chat_name else ""
                lines.append(f"• {what} {frm(m.who)}{where}")
    if not items and not meetings and not life:
        lines += ["", "אין משהו פתוח שדורש אותך כרגע ✨"]
    gist = [x for x in (count(len(today), "דבר אחד לטיפול היום", "דברים לטיפול היום"),
                        count(len(waiting), "אדם אחד מחכה לתשובה ממך", "אנשים מחכים לתשובה ממך"),
                        count(len(others), "את מחכה לאדם אחד", "את מחכה ל-{n} אנשים")) if x]
    if gist:
        lines[summary_at:summary_at] = ["", " · ".join(gist)]
    reminders = svc.db.query("SELECT text, due_at FROM reminders WHERE status = 'pending' AND due_at < ? ORDER BY due_at",
                             (day_end,))
    if reminders:
        lines += ["", "*⏰ תזכורות להיום*"] + [f"• {fmt_when(r['due_at'], svc.tz)} - {short(r['text'], 60)}" for r in reminders[:5]]
    new_chats = svc.perms.count_new_chats()
    if new_chats:
        lines += ["", ("🆕 צ'אט חדש מחכה שתחליטי אם לקרוא אותו" if new_chats == 1 else
                       f"🆕 {new_chats} צ'אטים חדשים מחכים שתחליטי אם לקרוא אותם") + " - כתבי *הרשאות*"]
    lines += ["", SEP, "השיבי מספר לפרטים · *תפריט* · *" + ("מצב מלא" if short_mode else "מצב קצר") + "*"]
    return "\n".join(lines), items


def weekly(svc: AgentService) -> tuple[str, list[MenuItem]]:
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
    added = count(created, "נוסף דבר אחד חדש", "נוספו {n} דברים חדשים") or "לא נוסף שום דבר חדש"
    done = count(closed, "נסגר דבר אחד", "נסגרו {n} דברים") or "עוד לא נסגר שום דבר"
    if auto_closed:
        done += " (סגרתי אותו לבד)" if closed == 1 else f" ({auto_closed} מהם סגרתי לבד)"
    lines += ["", f"📥 השבוע {added} · ✅ {done}"]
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
        lines.append(f"📎 {len(docs)} קבצים התקבלו השבוע · כתבי *מסמכים*")
    from .business_views import week_plan_lines

    plan = week_plan_lines(svc, items)
    if plan:
        lines += ["", "🗓️ *תכנון השבוע הקרוב*", *plan]
    lines += ["", SEP, "השיבי מספר לפרטים · *תפריט*"]
    return "\n".join(lines), items
