"""WhatsApp-formatted screens: dashboard, lists, item details, digests.

Every function returns (text, items). `items` become a numbered menu bound to
the entities shown (chief.conversation.Menu), so replies like "2" act on the
exact item that was displayed. Style: Hebrew, short lines, *bold*, the most
important first, at most 5 items per section + "עוד".
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from . import invoices as inv
from .conversation import MenuItem
from .extraction import short
from .hebrew import frm, to
from .readable import describe, fmt_due, media_name, quote_line, when_bits
from .tasks import PRIORITY_HE, STATUS_HE, Task
from .timeutil import (
    HEB_WEEKDAYS,
    fmt_age,
    fmt_when,
    heb_weekday_index,
    local_now,
    now_ts,
    to_local,
)

if TYPE_CHECKING:  # pragma: no cover
    from .service import AgentService

PAGE = 5
PERM_PAGE = 10
SEP = "───────────"
PRIO_ICON = {"urgent": " 🔥", "high": " ❗", "normal": "", "low": ""}

MAIN_MENU = [  # the 12 screens of the control center; each one continues with its own numbered items
    ("🔴 דורש טיפול עכשיו", {"view": "tasks", "urgent": True}),
    ("🏠 הפרויקטים שלי", {"view": "projects"}),
    ("✅ משימות והתחייבויות", {"view": "tasks"}),
    ("💬 מי מחכה לי?", {"view": "waiting"}),
    ("⏳ למי אני מחכה?", {"view": "client_wait"}),
    ("📐 שינויים בתוכניות", {"view": "changes"}),
    ("📅 פגישות ודדליינים", {"view": "agenda"}),
    ("💰 הצעות מחיר ותשלומים", {"view": "finance"}),
    ("📎 מסמכים וחיפוש", {"view": "documents"}),
    ("🌿 החיים האישיים", {"view": "personal"}),
    ("📊 דוח שבועי", {"view": "review"}),
    ("⚙️ הגדרות", {"view": "settings"}),
]


def connection_line(svc: "AgentService") -> str:
    st = svc.connection_status()
    state = st.get("connection_state") or ("connected" if st.get("connected") else "unknown")
    if st.get("kill_switch") or state == "killed":
        return "🛑 *מצב חירום פעיל* - הסוכן מנותק מוואטסאפ"
    if st.get("connected"):
        line = "🟢 מחובר"
        hs = st.get("history_sync_last_at")
        if hs and str(hs).isdigit() and now_ts() - int(hs) < 3600:
            line += " · ⚠️ סנכרון היסטוריה בתהליך - הנתונים עלולים להיות חלקיים"
        return line
    since = st.get("last_disconnected_at")
    when = f" מאז {fmt_when(int(since), svc.tz)}" if since and str(since).isdigit() else ""
    labels = {"logged_out": "התנתקת מהמכשיר המקושר - צריך לסרוק QR מחדש", "bridge_unreachable": "הגשר לא זמין",
              "wrong_account": "חשבון לא צפוי - נחסם", "client_outdated": "גרסת הלקוח ישנה"}
    return f"🔴 לא מחובר{when}" + (f" ({labels[state]})" if state in labels else "") + " - ייתכן שחסרות הודעות"


def dashboard_counts(svc: "AgentService") -> dict[str, int]:
    """Live numbers for the control center, from permission-filtered records only."""
    now = now_ts()
    c = svc.tasks.counts(domain="business")
    vis = svc.perms.vis
    active = svc.db.scalar("SELECT COUNT(1) FROM projects WHERE status = 'active'", (), 0)
    tvis = f"(t.chat_jid IS NULL OR t.chat_jid = '' OR {vis('t.chat_jid')})"
    at_risk = svc.db.scalar(
        f"SELECT COUNT(DISTINCT t.project_id) FROM tasks t JOIN projects p ON p.id = t.project_id "
        f"WHERE p.status = 'active' AND {tvis} AND t.status NOT IN ('done','dismissed','cancelled') "
        f"AND (t.status = 'blocked' OR (t.due_at IS NOT NULL AND t.due_at < ?))", (now,), 0)
    changes = svc.db.scalar(
        f"SELECT COUNT(1) FROM design_changes d WHERE d.status IN ('requested','approved','needs_clarification') "
        f"AND {vis('d.chat_jid')}", (), 0)
    meetings = 0
    if getattr(svc, "calendar", None):
        meetings = len([e for e in svc.calendar.upcoming(days=7) if e["status"] == "added" and e["start_ts"] >= now - 3600])
    payments = svc.db.scalar(
        f"SELECT COUNT(1) FROM finance_items f WHERE f.status = 'open' AND f.excluded = 0 "
        f"AND f.kind IN ('payment_due','order','delivery','installation') AND {vis('f.chat_jid')}", (), 0)
    personal = svc.tasks.counts(domain="personal")["all_open"]
    if getattr(svc, "personal", None):
        personal += len(svc.personal.items())
    return {"urgent": max(c["urgent"], 0) + c["overdue"], "projects": active, "at_risk": at_risk,
            "open": c["all_open"], "waiting_on_me": c["waiting_on_me"], "waiting_others": c["waiting_others"],
            "changes": changes, "meetings": meetings, "payments": payments, "personal": personal,
            "overdue": c["overdue"], "invoices": c.get("invoices", 0)}


def dashboard(svc: "AgentService") -> tuple[str, list[MenuItem]]:
    n = dashboard_counts(svc)
    now = local_now(svc.tz)
    lines = [
        f"🤖 *מרכז השליטה שלך* · יום {HEB_WEEKDAYS[heb_weekday_index(now)]} {now:%d/%m %H:%M}",
        connection_line(svc),
        "",
    ]
    ev = svc.calendar.count_suggested() if getattr(svc, "calendar", None) else 0
    # her own wording from the brief ("🔴 3 דברים שדורשים טיפול דחוף"); a line with nothing in it is left out
    rows = [
        ("🔴", n["urgent"], "דבר אחד שדורש טיפול דחוף", "דברים שדורשים טיפול דחוף",
         f" ({n['overdue']} באיחור)" if n["overdue"] else ""),
        ("🏠", n["projects"], "פרויקט פעיל אחד", "פרויקטים פעילים", ""),
        ("⚠️", n["at_risk"], "פרויקט אחד בסיכון לעיכוב", "פרויקטים בסיכון לעיכוב", ""),
        ("📋", n["open"], "משימה פתוחה אחת", "משימות פתוחות", ""),
        ("💬", n["waiting_on_me"], "אדם אחד מחכה לך", "אנשים מחכים לך", ""),
        ("⏳", n["waiting_others"], "את מחכה לאדם אחד", "אנשים שאת מחכה להם", ""),
        ("📐", n["changes"], "שינוי פתוח אחד בתוכניות", "שינויים פתוחים בתוכניות", ""),
        ("📅", n["meetings"], "פגישה אחת השבוע", "פגישות השבוע", ""),
        ("💰", n["payments"], "תשלום או אספקה אחת למעקב", "תשלומים ואספקות למעקב", ""),
        ("🌿", n["personal"], "דבר אישי אחד", "דברים אישיים", ""),
        ("🧾", n["invoices"], "חשבונית אחת להוציא", "חשבוניות להוציא", ""),
        ("📆", ev, "אירוע אחד להכניס ליומן", "אירועים להכניס ליומן", ""),
    ]
    shown = [f"{icon} {one if k == 1 else f'{k} {many}'}{tail}" for icon, k, one, many, tail in rows if k]
    lines += shown or ["✨ אין שום דבר פתוח כרגע"]
    pending = svc.approvals.pending()
    if pending:
        lines.append(f"✍️ טיוטה ממתינה לאישור {to(pending.recipient_name or pending.recipient_jid)} · *טיוטות*")
    new_chats = svc.perms.count_new_chats()
    if new_chats:
        lines.append("🆕 צ'אט חדש מחכה שתחליטי אם לקרוא אותו" if new_chats == 1
                     else f"🆕 {new_chats} צ'אטים חדשים מחכים שתחליטי אם לקרוא אותם")
    extra = ([("🧾 חשבוניות להוצאה", {"view": "invoices"})] if n["invoices"] else []) + \
            ([("📆 אירועים ללו\"ז", {"view": "events"})] if ev else []) + \
            ([("✍️ טיוטות ושליחה", {"view": "drafts"})] if pending else [])
    menu = MAIN_MENU + extra  # the 12 screens, plus what is waiting right now
    lines += ["", "מה תרצי לפתוח?", *[f"{i}. {label}" for i, (label, _) in enumerate(menu, 1)], "",
              "השיבי מספר, או כתבי בחופשיות (גם בהקלטה)."]
    items = [MenuItem(label, "view", dict(spec)) for label, spec in menu]
    return "\n".join(lines), items


def agenda_view(svc: "AgentService") -> tuple[str, list[MenuItem]]:
    """Meetings this week, deadlines in the next 14 days and upcoming reminders, on one screen."""
    now = now_ts()
    lines, items = ["📅 *פגישות ודדליינים*"], []
    if getattr(svc, "calendar", None):
        evs = [e for e in svc.calendar.upcoming(days=7) if e["status"] == "added" and e["start_ts"] >= now - 3600]
        if evs:
            lines += ["", f"*📆 פגישות השבוע ({len(evs)})*"]
            lines += [f"• {fmt_when(e['start_ts'], svc.tz)} - {short(e['title'], 50)}" for e in evs[:6]]
    due = svc.tasks.list(due_before=now + 14 * 86400, limit=30)
    if due:
        lines += ["", f"*⏰ דדליינים ב-14 הימים הקרובים ({len(due)})*"]
        for t in due[:PAGE]:
            items.append(MenuItem(short(t.title, 24), "task", {"task_id": t.id}, ver=t.updated_at))
            lines.append(task_line(t, svc, len(items)))
    rem = svc.reminders.upcoming(5)
    if rem:
        lines += ["", "*🔔 תזכורות קרובות*", *[f"• {fmt_when(r['due_at'], svc.tz)} - {short(r['text'], 50)}" for r in rem]]
    if len(lines) == 1:
        lines.append("אין פגישות או דדליינים קרובים 🌿")
    lines.append(SEP)
    for label, spec in (("📆 אירועים להכנסה ללו\"ז", {"view": "events"}), ("📅 כל הדדליינים", {"view": "deadlines"})):
        items.append(MenuItem(label, "view", spec))
        lines.append(f"{len(items)}. {label}")
    return "\n".join(lines), items


def help_text() -> str:
    """The short version: the things she will actually type, in her words."""
    return "\n".join([
        "🤖 *אפשר פשוט לכתוב לי, כמו לעוזרת אישית.* למשל:",
        "• *מה יש לי היום?*",
        "• *מי מחכה לי?*",
        "• *מה עם דניאל?*",
        "• *מה נועה אמרה על הלוגו?*",
        "• *תזכירי לי מחר ב-10 להתקשר לחשמלאי*",
        "• *נסחי תשובה לנועה* - אכין טיוטה, ושום דבר לא יישלח בלי שתאשרי",
        "• *שלחי לי את הבריף של נועה*",
        "• *פרויקטים* · *כספים* · *רשימת קניות*",
        "",
        "גם הקלטה קולית עובדת. כל המסכים: *תפריט* · כל הפקודות: *כל הפקודות*",
    ])


def help_full_text() -> str:
    return "\n".join([
        "🤖 *כל הפקודות*",
        "• *דשבורד* / *תפריט* - מרכז שליטה",
        "• *סיכום* - מה חדש היום · *סיכום שבועי*",
        "• *מי מחכה לי* (גם: יותר מיומיים)",
        "• *משימות* / *משימות דחופות* / *הבטחות* / *דדליינים*",
        "• *חפשי* מילה · או שאלה חופשית: _מה נועה אמרה על הלוגו?_",
        "• *סכמי את השיחה עם* דניאל · *הציגי שיחה עם* נועה",
        "• *מסמכים* / *שלחי לי את* הצעת המחיר",
        "• *נסחי תשובה לנועה* · *שלחי לנועה: טקסט* (תמיד דורש *אשרי שליחה <קוד>*)",
        "• *תזכירי לי מחר ב-10 לחזור לדניאל*",
        "• *חשבוניות* · *חשבונית לדניאל 1200 ₪ על עיצוב אתר*",
        "• *אירועים* · *תכניסי ללו\"ז פגישה עם נועה מחר ב-10*",
        "• *פרויקטים* · *פרויקט* וילה הרצליה · *מה נשאר לי לסגור ב*וילה הרצליה",
        "• *שינויים* בוילה · *רשימה לאוטוקאד של* וילה · *מה הוחלט על* האריחים",
        "• *פרויקט חדש* דירת כהן · *שייכי את* נגרות משה *לפרויקט* וילה · *סבבים* וילה 3",
        "• *סיכום פגישה* + מה סוכם (גם בהקלטה) · *הכנה לפגישה* · *פגישות קרובות*",
        "• *תוכניות של* וילה · *הגרסה האחרונה של* תוכנית החשמל בוילה · *מה ידוע על* האריחים",
        "• *כספים* (גם *של* וילה) · *מה צריך לשלם* · *השווי הצעות* למטבח · *הצעות מחיר של* וילה",
        "• *לידים* (פניות חדשות) · *סקירה שבועית* (נשלחת בחמישי ב-16:00) · *תכנון השבוע*",
        "• *רשימת קניות* · *תוסיפי לקניות* חלב, ביצים · *קניתי* חלב · *בית ומשפחה* · *מה להביא לגן* · *חבילות*",
        "• *SND* (משימות ופגישות של היום) · *חברי SND* · *בדקי SND* · *נתקי SND*",
        "• *סמני כבוצע 2* · *דחי למחר* · *אל תזכירי שוב*",
        "• *הרשאות* · *אפשרי גישה ל*... · *הסתירי את*... · *יישור קו* (ייבוא כל הצ'אטים)",
        "• *הגדרות* · *סיכום יומי ב-7:30* · *שעות שקט מ-22 עד 7* · *מצב קצר*",
        "• *עצרי הכל* - ניתוק חירום",
        "ניווט: מספר לבחירה · *עוד* · *חזור* · *תפרט*",
    ])


def task_line(t: Task, svc: "AgentService", n: int | None = None) -> str:
    """One item in plain words: who and what (bold), how long / by when, then whose words the quote is."""
    head = f"{n}. " if n is not None else ""
    headline, label, quote = describe(t)
    bits = when_bits(t, svc.tz)
    if t.kind == "invoice":
        d = t.details or {}
        bits = [x for x in (d.get("amount"), d.get("for_what")) if x] + bits
        if inv.missing(d):
            bits.append("❓ חסרים פרטים")
    if t.status == "in_progress":
        bits.append("בטיפול")
    line = f"{head}*{headline}*" + PRIO_ICON.get(t.priority, "") + (f" · {' · '.join(bits)}" if bits else "")
    q = quote_line(label, quote) if t.kind in ("followup", "quote", "commitment", "client_wait", "invoice") else ""
    return line + (f"\n{q}" if q else "")


def task_list(svc: "AgentService", title: str, tasks: list[Task], total: int | None = None, offset: int = 0,
              empty: str = "אין פריטים 🎉") -> tuple[str, list[MenuItem]]:
    if not tasks:
        return f"{title}\n{empty}", []
    total = total if total is not None else len(tasks)
    lines = [f"{title} ({total})" if total else title]
    items = []
    for i, t in enumerate(tasks, 1):
        lines.append(task_line(t, svc, i))
        items.append(MenuItem(short(t.title, 24), "task", {"task_id": t.id}, ver=t.updated_at))
    lines.append(SEP)
    foot = "השיבי מספר לפרטים"
    if offset + len(tasks) < total:
        foot += f" · *עוד* ({total - offset - len(tasks)} נוספים)"
    foot += " · *חזור*"
    lines.append(foot)
    return "\n".join(lines), items


def followup_text(t: Task, style: dict | None = None) -> str:
    """A ready follow-up for something the owner is waiting for, in her own style (greeting, emoji, length -
    chief/style.py). Only words from the chat - no dates, prices or promises the owner did not write."""
    st = style or {}
    greet = st.get("greeting") or "היי"
    emoji = st.get("emoji", "🙏")
    first = (t.person_name or "").split(" ")[0] if t.person_name and not t.chat_jid.endswith("@g.us") else ""
    hello = f"{greet} {first}," if first and not first[0].isdigit() else f"{greet},"
    what = short(t.quote, 90) if t.quote else short(t.title, 90)
    tail = f" {emoji}" if emoji else ""
    if st.get("short"):
        return f"{hello} מה לגבי \"{what}\"?{tail}"
    return f"{hello} רק מזכירה לגבי \"{what}\"{tail}\nאשמח לעדכון כשאפשר."


def task_detail(svc: "AgentService", t: Task) -> tuple[str, list[MenuItem]]:
    headline, label, quote = describe(t)
    lines = [f"📌 *{headline}*"]
    who = t.person_name or ""
    where = t.chat_name if t.chat_name and t.chat_name != who else ""
    if who or where:
        lines.append("👤 " + " · 💬 ".join(x for x in (who, where) if x))
    lines.append(f"🏷️ מצב: *{STATUS_HE.get(t.status, t.status)}*"
                 + (f" · {PRIORITY_HE[t.priority]}" if t.priority in ("urgent", "high") else ""))
    if t.kind in ("followup", "quote", "client_wait"):
        lines.append(f"🕒 מחכה {fmt_age(now_ts() - t.waiting_since)} (מאז {fmt_when(t.waiting_since, svc.tz)})")
    if t.due_at:
        lines.append((f"⚠️ המועד עבר: {fmt_due(t.due_at, svc.tz)}" if t.due_at < now_ts() else f"⏰ עד {fmt_due(t.due_at, svc.tz)}")
                     + (f" (נכתב: \"{t.due_text}\")" if t.due_text else ""))
    if t.client or t.project:
        lines.append("📁 " + " / ".join(x for x in (t.client, t.project) if x))
    if t.domain == "personal":
        lines.append("🏠 אישי")
    snd = getattr(svc, "snd", None)
    in_snd = bool(snd and snd.enabled and snd.link_of(t.id))
    if in_snd:
        lines.append("🗂️ נמצא ב-SND")
    if t.kind == "invoice":
        lines.append("🧾 *פרטים לחשבונית (רק מה שנכתב בצ'אט):*")
        lines += inv.details_lines(t.details or {})
    if quote:
        lines.append(quote_line(label, quote, 300, indent=""))
    if t.quote and quote != t.quote:  # a promise: her words above, what she was asked for here
        lines.append(quote_line("הבקשה", t.quote, 300, indent=""))
    if t.description and t.description != t.quote:
        lines.append(short(t.description, 400))
    if t.resolution_hint:
        lines.append(f"💡 {t.resolution_hint}")
    if t.origin != "manual":
        lines.append("_זיהיתי את זה לבד מההודעה. לא נכון? בחרי 🔕_")
    acts: list[tuple[str, str, dict]] = [("✅ הוצאתי את החשבונית" if t.kind == "invoice" else "✅ טופל", "task_done", {})]
    if t.chat_jid and t.kind == "client_wait":
        acts.append((f"📝 הכיני תזכורת {to(short(who or t.chat_name, 20))}", "task_followup", {}))
    elif t.chat_jid:
        acts.append(("✍️ נסחי תשובה", "task_draft", {}))
    acts += [("⏰ תזכירי לי מחר", "task_remind", {"when": "מחר ב-9"}), ("⏰ תזכירי בעוד שעה", "task_remind", {"when": "בעוד שעה"})]
    if t.chat_jid:
        acts.append(("💬 הציגי את השיחה", "show_chat", {"chat_jid": t.chat_jid}))
    if t.status != "in_progress":
        acts.append(("🔧 סמני בטיפול", "task_status", {"status": "in_progress"}))
    acts.append(("💼 העבירי לעסקי" if t.domain == "personal" else "🏠 העבירי לאישי", "task_domain",
                 {"domain": "business" if t.domain == "personal" else "personal"}))
    if snd and snd.enabled and not in_snd and t.is_open:
        acts.append(("📤 העבירי ל-SND", "task_snd", {}))
    acts.append(("🔕 אל תזכירי שוב", "task_dismiss", {}))
    lines.append("")
    items = []
    for i, (label, action, args) in enumerate(acts, 1):
        lines.append(f"{i}. {label}")
        items.append(MenuItem(label, action, {"task_id": t.id, **args}, ver=t.updated_at))
    lines.append("0. חזור")
    return "\n".join(lines), items


def chat_view(svc: "AgentService", chat_jid: str, limit: int = 12) -> tuple[str, list[MenuItem]]:
    msgs = list(reversed(svc.store.messages(chat_jid=chat_jid, limit=limit)))
    name = svc.store.chat_name(chat_jid)
    if not msgs:
        return f"💬 *{name}*\nאין הודעות זמינות (ייתכן שהצ'אט מוסתר או שלא סונכרן).", []
    lines = [f"💬 *{name}* · {len(msgs)} הודעות אחרונות"]
    for m in msgs:
        body = m.content or ""
        if m.media_type:
            body = f"[{_media_he(m.media_type)}{': ' + m.filename if m.filename else ''}] " + body
        lines.append(f"[{fmt_when(m.ts, svc.tz)}] *{m.who}*: {short(body, 160)}")
    items = [MenuItem("✍️ נסחי תשובה", "draft_chat", {"chat_jid": chat_jid}),
             MenuItem("🧾 סכמי את השיחה", "summarize", {"chat_jid": chat_jid})]
    lines += ["", "1. ✍️ נסחי תשובה", "2. 🧾 סכמי את השיחה", "0. חזרה"]
    return "\n".join(lines), items


def _media_he(mt: str) -> str:
    return {"image": "תמונה", "audio": "הקלטה", "video": "וידאו", "document": "מסמך"}.get(mt, mt)


def documents_view(svc: "AgentService", chat_jid: str | None = None, query: str | None = None,
                   since: int | None = None) -> tuple[str, list[MenuItem]]:
    docs = svc.store.documents(since=since, chat_jid=chat_jid, query=query, limit=PAGE)
    if not docs:
        return "📎 לא נמצאו קבצים" + (f" עבור \"{query}\"" if query else "") + ".", []
    lines = ["📎 *קבצים אחרונים*"]
    items = []
    for i, m in enumerate(docs, 1):
        name = media_name(m, icon=False)
        where = f" (בקבוצה {m.chat_name})" if m.chat_jid.endswith("@g.us") and m.chat_name else ""
        info = svc.media.text_of(m.id, m.chat_jid)
        extra = ""
        if info and info.get("status") == "done" and info.get("text"):
            extra = f"\n   _{short(info['text'], 70)}_"
        lines.append(f"{i}. *{name}* {frm(m.who)}{where} · {fmt_when(m.ts, svc.tz)}{extra}")
        items.append(MenuItem(short(name, 24), "send_media", {"chat_jid": m.chat_jid, "message_id": m.id}))
    lines += [SEP, "השיבי מספר כדי שאשלח לך את הקובץ לכאן"]
    return "\n".join(lines), items


def settings_view(svc: "AgentService") -> tuple[str, list[MenuItem]]:
    s = svc.settings
    days = s.get("digest_days")
    days_he = "כל יום" if len(days) == 7 else ", ".join(HEB_WEEKDAYS[d] for d in days)
    ai_ok, why = svc.llm.status()
    ai = "פעיל" if ai_ok else {"consent": "כבוי (לא אושר)", "no_credentials": "אושר אך חסר מפתח API",
                                "daily_budget": "נעצר - תקציב יומי", "monthly_budget": "נעצר - תקציב חודשי"}.get(why, why)
    ret = s.get("retention_days")
    lines = [
        "⚙️ *הגדרות*",
        f"🌅 סיכום יומי: {'פעיל' if s.get('digest_enabled') else 'כבוי'} · {s.get('digest_time')} · {days_he}",
        f"🗓️ סיכום שבועי: {'פעיל' if s.get('weekly_enabled') else 'כבוי'} · יום {HEB_WEEKDAYS[s.get('weekly_day')]} {s.get('weekly_time')}",
        f"🔔 התראות: {'פעילות' if s.get('notifications_enabled') else 'כבויות'} · שעות שקט {s.get('quiet_start')}-{s.get('quiet_end')} · עד {s.get('max_notifications_per_day')} ביום",
        f"✂️ מצב קצר: {'פעיל' if s.get('short_mode') else 'כבוי'}",
        f"🗄️ שמירת הודעות: {'הכל' if not ret else str(ret) + ' יום'}",
        f"🧠 AI חיצוני: {ai}",
        f"🔐 קוד PIN לפעולות רגישות: {'מוגדר' if s.has_pin() else 'עוד לא הוגדר (מגדירים פעם אחת מהמחשב)'}",
        "",
        "1. 🔐 הרשאות צ'אטים",
        "2. 🆕 צ'אטים ממתינים להרשאה",
        "3. 👁️ מה הסוכן קרא היום",
        "4. 💰 עלויות AI",
        "5. 📥 יישור קו (ייבוא צ'אטים והיסטוריה)",
        "",
        "לשינוי כתבי למשל: *סיכום יומי ב-7:30* · *שעות שקט מ-22 עד 7* · *סיכום רק בימי חול* · *מצב קצר* · "
        "*שמרי הודעות 90 יום* · *הפעילי AI*",
    ]
    items = [MenuItem("הרשאות", "view", {"view": "permissions"}), MenuItem("ממתינים", "view", {"view": "new_chats"}),
             MenuItem("מה נקרא", "view", {"view": "what_read"}), MenuItem("עלויות", "view", {"view": "usage"}),
             MenuItem("יישור קו", "view", {"view": "catchup"})]
    return "\n".join(lines), items


def permissions_view(svc: "AgentService", only_new: bool = False, offset: int = 0) -> tuple[str, list[MenuItem]]:
    from .permissions import LABELS_HE

    rows = svc.perms.list_chats(only_new=only_new, limit=PERM_PAGE + 1, offset=offset)
    has_more = len(rows) > PERM_PAGE
    rows = rows[:PERM_PAGE]
    title = "🆕 *צ'אטים ממתינים להרשאה*" if only_new else "🔐 *הרשאות צ'אטים*"
    if not rows:
        return title + "\nאין צ'אטים להצגה." + ("" if offset else "\nלייבוא כל אנשי הקשר והקבוצות כתבי *יישור קו*."), []
    if only_new and not offset:
        title += f" ({svc.perms.count_new_chats()})"
    lines = [title]
    items = []
    for i, r in enumerate(rows, 1):
        kind = "👥" if r.is_group else "👤"
        state = LABELS_HE[r.policy] + ("" if r.explicit else " (ברירת מחדל)")
        lines.append(f"{i}. {kind} *{r.name}* - {state}")
        items.append(MenuItem(short(r.name, 24), "perm_chat", {"jid": r.jid}))
    lines += [SEP, "השיבי מספר לשינוי הרשאה",
              "✅ לאישור כמה יחד: כתבי את המספרים, למשל *1 3 5* (ואז תבחרי קריאה או קריאה ושליחה)",
              ("*עוד* לעמוד הבא · " if has_more else "") + "*חזור*",
              "_ברירת המחדל לצ'אט חדש: מוסתר. הרחבת גישה דורשת קוד PIN._"]
    return "\n".join(lines), items


def catchup_view(svc: "AgentService", sync: dict | None) -> tuple[str, list[MenuItem]]:
    total = svc.db.scalar("SELECT COUNT(1) FROM chats", (), 0)
    new = svc.perms.count_new_chats()
    allowed = svc.db.scalar("SELECT COUNT(1) FROM chat_policy WHERE policy IN ('read_only','read_send')", (), 0)
    lines = ["📥 *יישור קו*"]
    if sync and sync.get("success"):
        lines.append(f"ייבאתי מוואטסאפ {sync.get('contacts', 0)} אנשי קשר ו-{sync.get('groups', 0)} קבוצות (שמות בלבד, בלי הודעות).")
    elif sync is not None:
        lines.append("⚠️ לא הצלחתי לייבא כרגע את רשימת אנשי הקשר (וואטסאפ לא מחובר?). מציג את מה שכבר ידוע.")
    lines += [
        f"צ'אטים מוכרים: *{total}* · מאושרים לקריאה: *{allowed}* · ממתינים להחלטה: *{new}*",
        "",
        "*שלב 1* - בחרי אילו צ'אטים לאשר (אפשר כמה יחד: *1 3 5*).",
        "*שלב 2* - ייבוא היסטוריה: אחרי שאישרת, אנתק ואחבר מחדש את המכשיר המקושר, "
        "ווואטסאפ ישלחי שוב את ההיסטוריה - והפעם היא תישמר לצ'אטים שאישרת.",
        "",
        "1. 🆕 בחירת צ'אטים לאישור",
        "2. 📥 ייבוא היסטוריה לצ'אטים שאישרת",
        "3. 🔐 כל ההרשאות",
        "0. חזור",
    ]
    items = [MenuItem("בחירת צ'אטים", "view", {"view": "new_chats"}),
             MenuItem("ייבוא היסטוריה", "relink", {}),
             MenuItem("כל ההרשאות", "view", {"view": "permissions"})]
    return "\n".join(lines), items


def perm_chat_view(svc: "AgentService", jid: str) -> tuple[str, list[MenuItem]]:
    from .permissions import LABELS_HE

    rows = [r for r in svc.perms.list_chats(query=jid, limit=3) if r.jid == jid]
    name = rows[0].name if rows else jid
    cur = svc.perms.get(jid)
    lines = [f"🔐 *{name}*", f"הרשאה נוכחית: *{LABELS_HE[cur]}*", "",
             "1. 👁️ קריאה בלבד", "2. ✉️ קריאה ושליחה (באישור בלבד)", "3. 🙈 מוסתר", "4. 🗑️ לא לשמור (ימחק מידע קיים)",
             "0. חזור"]
    items = [MenuItem("קריאה בלבד", "perm_set", {"jid": jid, "policy": "read_only"}),
             MenuItem("קריאה ושליחה", "perm_set", {"jid": jid, "policy": "read_send"}),
             MenuItem("מוסתר", "perm_set", {"jid": jid, "policy": "hidden"}),
             MenuItem("לא לשמור", "perm_set", {"jid": jid, "policy": "never_store"})]
    return "\n".join(lines), items


def draft_card(d, code: str) -> str:
    return "\n".join([
        f"✍️ *טיוטה {to(d.recipient_name or d.recipient_jid)}*",
        f"📱 {d.recipient_jid.split('@')[0]}",
        "",
        d.text,
        "",
        SEP,
        f"לשליחה השיבי: *אשרי שליחה {code}*",
        "✏️ לעריכה: *ערכי: <טקסט חדש>*",
        "❌ לביטול: *בטלי*",
        "⏳ הקוד תקף 10 דקות ולשליחה אחת בלבד",
    ])


# ---- calendar ----------------------------------------------------------------------------------
EV_STATUS_HE = {"suggested": "עוד לא בלו\"ז", "added": "בלו\"ז ✅", "dismissed": "נדחה"}


def _ev_when(svc: "AgentService", e: dict) -> str:
    if e["all_day"]:
        return fmt_when(e["start_ts"], svc.tz).rsplit(" ", 1)[0] + " (כל היום)"
    return fmt_when(e["start_ts"], svc.tz)


def events_view(svc: "AgentService", offset: int = 0, page: int = 8) -> tuple[str, list[MenuItem]]:
    evs = svc.calendar.list(("suggested", "added"), limit=200)
    sug = [e for e in evs if e["status"] == "suggested"]
    lines = [f"📆 *אירועים ללו\"ז* ({len(sug)} ממתינים)"]
    if not evs:
        lines += ["אין כרגע פגישות או אירועים קרובים שזיהיתי בצ'אטים המורשים.",
                  "", "להוספה ידנית: *תכניסי ללו\"ז פגישה עם דניאל מחר ב-10*"]
        return "\n".join(lines), []
    shown = evs[offset:offset + page]
    items: list[MenuItem] = []
    for i, e in enumerate(shown, 1):
        mark = "🆕" if e["status"] == "suggested" else "✅"
        lines.append(f"{i}. {mark} *{_ev_when(svc, e)}* - {short(e['title'], 50)}")
        items.append(MenuItem(short(e["title"], 24), "event", {"event_id": e["id"]}))
    if len(evs) > offset + page:
        lines.append(f"\n…ועוד {len(evs) - offset - page}. כתבי *עוד*")
    lines += ["", "בחרי מספר כדי להוסיף ליומן גוגל או אפל.",
              "_להוספה ידנית: *תכניסי ללו\"ז פגישה עם דניאל מחר ב-10*_"]
    return "\n".join(lines), items


def event_detail(svc: "AgentService", e: dict) -> tuple[str, list[MenuItem]]:
    lines = [f"📆 *{e['title']}*", f"🕒 {_ev_when(svc, e)}"]
    if e.get("location"):
        lines.append(f"📍 {e['location']}")
    if e.get("chat_name"):
        lines.append(f"💬 מהצ'אט: {e['chat_name']}")
    if e.get("quote"):
        lines.append(f"> {short(e['quote'], 160)}")
    lines.append(f"מצב: *{EV_STATUS_HE[e['status']]}*")
    opts = [("🟦 יומן גוגל (קישור)", "event_google"), ("🍎 יומן אפל (קובץ)", "event_ics"),
            ("✅ הוספתי ללו\"ז", "event_added"), ("🗑 לא רלוונטי", "event_dismiss")]
    lines.append("")
    lines += [f"{i}. {label}" for i, (label, _) in enumerate(opts, 1)]
    items = [MenuItem(label, act, {"event_id": e["id"]}) for label, act in opts]
    return "\n".join(lines), items


def snd_view(svc: "AgentService") -> tuple[str, list[MenuItem]]:
    """Today in the owner's SND app: open tasks due today or earlier (answer a number = done in SND)
    and today's meetings."""
    from .snd import meeting_ts

    snd = getattr(svc, "snd", None)
    if not snd or not snd.has_url or not snd.enabled:
        return "🗂️ *SND*\nעדיין לא מחובר. כתבי *חברי SND* (דורש PIN).", []
    today = snd.today_cached(max_age=60)
    if today is None:
        return "🗂️ *SND*\n⚠️ לא הצלחתי להגיע ל-SND כרגע. כתבי *בדקי SND*.", []
    lines = ["🗂️ *SND - היום*"]
    items: list[MenuItem] = []
    tasks = (today.get("tasks") or [])[:15]
    if tasks:
        lines += ["", "*משימות* (השיבי מספר כדי לסמן *בוצע* ב-SND)"]
        for t in tasks:
            proj = f" · {t['project_name']}" if t.get("project_name") else ""
            label = ("⚠️ " if t.get("overdue") else "") + short(str(t.get("title") or ""), 70) + proj
            items.append(MenuItem(label, "snd_done", {"snd_task_id": str(t.get("id"))}))
            lines.append(f"{len(items)}. {label}")
    meetings = today.get("meetings") or []
    if meetings:
        lines += ["", f"*📆 פגישות היום ({len(meetings)})*"]
        for m in meetings[:10]:
            ts = meeting_ts(m)
            when = to_local(ts, svc.tz).strftime("%H:%M") if ts else ""
            proj = f" · {m['project_name']}" if m.get("project_name") else ""
            lines.append(f"• {when} {short(str(m.get('title') or ''), 60)}{proj}")
    if not tasks and not meetings:
        lines.append("אין משימות פתוחות להיום ואין פגישות 🎉")
    return "\n".join(lines), items
