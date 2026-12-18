"""Short answers to what the owner actually wrote: a greeting, "מה יש לי היום?", "מה עם דניאל?" and free
questions without the AI model. Each answer is about the thing she asked - not the whole control center -
and every numbered line is a menu bound to item ids. All reads go through the permission-filtered stores.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from .conversation import MenuItem
from .extraction import short
from .hebrew import to
from .readable import clean, due_bit, label, media_name
from .search import STOP_WORDS, tokenize_query
from .timeutil import (
    HEB_WEEKDAYS,
    fmt_time,
    fmt_when,
    heb_weekday_index,
    local_now,
    now_ts,
    start_of_local_day,
    to_local,
)

if TYPE_CHECKING:  # pragma: no cover
    from .router import Router
    from .service import AgentService
    from .store import Msg

INTENTS = ("greet", "today", "about")
ACTIONS = ("about_chat",)
VIEWS = ("greet", "today", "person")

DAY_WORDS = {"היום": 0, "מחר": 1, "מחרתיים": 2}
# question words that say nothing about the subject: "מה נועה אמרה על הלוגו?" searches for "לוגו" only
QUESTION_WORDS = set("""מתי איפה איך למה כמה האם מה מי היום אתמול השבוע לאחרונה פעם בפעם ההיא אמרה אמר כתבה כתב
    שלחה שלח רצתה רצה ביקשה ביקש החליטה החליטו סגרנו סיכמנו דיברנו אמרנו""".split())


def _hello(svc: AgentService) -> str:
    h = local_now(svc.tz).hour
    return "בוקר טוב" if 5 <= h < 12 else "צהריים טובים" if h < 17 else "ערב טוב" if h < 22 else "לילה טוב"


def _urgent(svc: AgentService, limit: int = 3) -> list:
    """What needs her now: overdue first, then urgent / high priority."""
    now = now_ts()
    overdue = [t for t in svc.tasks.list(due_before=now, limit=20)]
    hot = [t for t in svc.tasks.list(min_priority="high", limit=20) if t not in overdue]
    return (overdue + hot)[:limit]


def _item(svc: AgentService, t, items: list[MenuItem], n: int = 55) -> str:
    items.append(MenuItem(short(t.title, 24), "task", {"task_id": t.id}, ver=t.updated_at))
    bit = due_bit(t, svc.tz)
    return f"{len(items)}. {label(t, n)}" + (f" · {bit}" if bit else "")


def greet_view(svc: AgentService) -> tuple[str, list[MenuItem]]:
    items: list[MenuItem] = []
    lines = [f"👋 {_hello(svc)}!"]
    hot = _urgent(svc)
    if hot:
        lines.append("יש דבר אחד שכדאי לטפל בו:" if len(hot) == 1 else f"יש {len(hot)} דברים שכדאי לטפל בהם:")
        lines += [_item(svc, t, items) for t in hot]
    else:
        lines.append("אין כרגע שום דבר דחוף 🌿")
    waiting = svc.tasks.counts()["waiting_on_me"]
    shown = sum(1 for t in hot if t.kind in ("followup", "quote"))
    if waiting > shown:
        more = waiting - shown
        lines.append(("💬 עוד אדם אחד מחכה לתשובה ממך" if more == 1 else f"💬 עוד {more} אנשים מחכים לתשובה ממך")
                     + " · *מי מחכה לי*")
    lines += ["", "אפשר לבחור מספר, לשאול אותי כל דבר, או לכתוב *מה יש לי היום* / *תפריט*."]
    return "\n".join(lines), items


def today_view(svc: AgentService, days: int = 0) -> tuple[str, list[MenuItem]]:
    """One day: meetings, what is due, reminders and personal things - and, for today, what is overdue."""
    now = now_ts()
    start = start_of_local_day(svc.tz) + days * 86400
    end = start + 86400
    d = to_local(start + 3600, svc.tz)
    name = {0: "היום", 1: "מחר", 2: "מחרתיים"}[days]
    lines = [f"📅 *{name}, יום {HEB_WEEKDAYS[heb_weekday_index(d)]} {d:%d/%m}*"]
    items: list[MenuItem] = []
    body = 0

    meets = []
    if getattr(svc, "calendar", None):
        for e in svc.calendar.list(("suggested", "added"), limit=100):
            if start <= e["start_ts"] < end:
                when = "כל היום" if e["all_day"] else fmt_time(e["start_ts"], svc.tz)
                note = " _(זיהיתי מהצ'אט, עוד לא ביומן)_" if e["status"] == "suggested" else ""
                meets.append((e["start_ts"], f"• {when} {short(e['title'], 50)}{note}"))
    if getattr(svc, "meetings", None):
        for m in svc.meetings.upcoming(ahead=max(end - now, 0), behind=max(now - start, 0)):
            if m["src"] == "snd" and start <= m["start"] < end:
                meets.append((m["start"], f"• {fmt_time(m['start'], svc.tz)} {short(m['title'], 50)}"))
    if meets:
        lines += ["", "*🗓️ פגישות*", *[x for _, x in sorted(meets)]]
        body += 1

    due = [t for t in svc.tasks.list(due_before=end, limit=40) if t.due_at]
    late = [t for t in due if t.due_at < max(now, start)] if days == 0 else []
    on_day = [t for t in due if t.due_at >= start and t not in late]
    if on_day:
        lines += ["", "*⏰ צריך " + ("עד סוף היום" if days == 0 else f"עד {name}") + "*"]
        lines += [_item(svc, t, items) for t in on_day[:5]]
        body += 1
    if late:
        lines += ["", f"*⚠️ עבר המועד ({len(late)})*"]
        lines += [_item(svc, t, items) for t in late[:4]]
        body += 1

    rem = [r for r in svc.reminders.upcoming(50) if start <= r["due_at"] < end]
    if rem:
        lines += ["", "*🔔 תזכורות*", *[f"• {fmt_time(r['due_at'], svc.tz)} {short(r['text'], 60)}" for r in rem[:5]]]
        body += 1

    if getattr(svc, "personal", None):
        life = [p for p in svc.personal.items(until=end, include_past_days=0) if p["due_at"] and p["due_at"] >= start]
        if life:
            from .personal import KIND_ICON

            lines += ["", "*🏠 בבית ובגן*", *[f"• {KIND_ICON[p['kind']]} {short(p['text'], 60)}" for p in life[:4]]]
            body += 1

    if not body:
        lines.append(f"אין {name} פגישות, מועדים או תזכורות 🌿")
    if days == 0:
        waiting = svc.tasks.counts()["waiting_on_me"]
        if waiting:
            lines += ["", ("💬 אדם אחד מחכה לתשובה ממך" if waiting == 1 else f"💬 {waiting} אנשים מחכים לתשובה ממך")
                      + " · *מי מחכה לי*"]
    if items:
        lines.append("השיבי מספר לפרטים")
    return "\n".join(lines), items


def _msg_line(svc: AgentService, m: Msg, n: int = 110) -> str:
    who = "את" if m.is_from_me else (m.sender_name or m.chat_name)
    what = f"\"{clean(m.content, n)}\"" if (m.content or "").strip() else media_name(m)
    return f"• {fmt_when(m.ts, svc.tz)}, {who}: {what}"


def person_view(svc: AgentService, chat_jid: str) -> tuple[str, list[MenuItem]]:
    """"מה עם דניאל?": what is open with them, the next meeting and the last few messages."""
    name = svc.store.chat_name(chat_jid) or chat_jid
    group = chat_jid.endswith("@g.us")
    lines = [("👥" if group else "👤") + f" *{name}*"]
    items: list[MenuItem] = []
    open_t = svc.tasks.list(chat_jid=chat_jid, limit=10)
    if open_t:
        lines += ["", "*📌 מה פתוח:*", *[_item(svc, t, items, 60) for t in open_t[:4]]]
        if len(open_t) > 4:
            lines.append(f"ועוד {len(open_t) - 4}")
    else:
        lines += ["", "אין שום דבר פתוח מול " + ("הקבוצה" if group else name) + " ✨"]
    if getattr(svc, "calendar", None):
        nxt = [e for e in svc.calendar.list(("suggested", "added"), limit=100) if e.get("chat_jid") == chat_jid]
        if nxt:
            lines.append(f"📅 {short(nxt[0]['title'], 50)} · {fmt_when(nxt[0]['start_ts'], svc.tz)}")
    msgs = svc.store.messages(chat_jid=chat_jid, limit=3)
    if msgs:
        lines += ["", "*💬 ההודעות האחרונות:*", *[_msg_line(svc, m) for m in reversed(msgs)]]
    if svc.perms.can_send(chat_jid):
        items.append(MenuItem(f"✍️ נסחי תשובה {to(name)}", "draft_chat", {"chat_jid": chat_jid}))
    items.append(MenuItem("💬 הציגי את כל השיחה", "show_chat", {"chat_jid": chat_jid}))
    lines.append("")
    lines += [f"{i}. {it.label}" for i, it in enumerate(items, 1) if it.action != "task"]
    return "\n".join(lines), items


# -- free questions without the AI model ------------------------------------------------------------
def offline_answer(svc: AgentService, q: str) -> tuple[str, list[MenuItem]]:
    """"מה נועה אמרה על הלוגו?" -> the messages themselves, in full sentences, from Noa's chat first."""
    chat_jid, person = None, ""
    words = re.findall(r"[֐-׿\w]{2,}", q)
    for w in words:
        if len(w) < 3 or w in QUESTION_WORDS:
            continue
        cands = svc.store.find_chat(w)
        if len(cands) == 1:
            chat_jid, person = cands[0]["jid"], w
            break
    topic = " ".join(w for w in words if w != person and w not in QUESTION_WORDS and w not in STOP_WORDS)
    hits = []
    if topic and tokenize_query(topic):
        if chat_jid:
            hits = svc.search.search(topic, chat_jid=chat_jid, limit=5)
        if not hits:
            hits = svc.search.search(topic, limit=5)
    if not hits and chat_jid:
        return person_view(svc, chat_jid)
    ai_note = ("_בלי AI אני מחפשת לפי מילים. לתשובות מלאות יותר: *הפעילי AI*_" if not svc.settings.get("ai_consent")
               else "_ה-AI לא זמין כרגע - חיפשתי לפי מילים_")
    if not hits:
        return (f"🤔 לא מצאתי בהודעות משהו על \"{short(topic or q, 40)}\".\n"
                "אפשר לנסח במילה אחת (למשל *חפשי לוגו*), או לכתוב *תפריט*.\n" + ai_note), []
    about = short(topic, 30)
    in_chat = chat_jid and all(h.chat_jid == chat_jid for h in hits)
    head = f"🔎 *מה נכתב על \"{about}\" בשיחה עם {svc.store.chat_name(chat_jid)}:*" if in_chat else \
        f"🔎 *מה מצאתי על \"{about}\":*"
    lines, items = [head], []
    for h in hits:
        src = {"transcript": "🎙️ בהקלטה ", "document": "📄 בקובץ ", "ocr": "🖼️ בתמונה "}.get(h.doc_type, "")
        where = f" (בקבוצה {h.chat_name})" if h.chat_jid.endswith("@g.us") else ""
        text = clean(h.text or h.snippet, 160 if h.doc_type == "message" else 100)
        items.append(MenuItem(short(h.chat_name, 24), "msg", {"chat_jid": h.chat_jid, "message_id": h.ref_id}))
        lines.append(f"{len(items)}. {fmt_when(h.ts, svc.tz)}, {h.sender_name or h.chat_name}{where}: {src}\"{text}\"")
    lines += ["השיבי מספר כדי לפתוח את השיחה במקום הזה", ai_note]
    return "\n".join(lines), items


# -- extension interface ----------------------------------------------------------------------------
def render_view(svc: AgentService, spec: dict) -> tuple[str, list[MenuItem]]:
    v = spec["view"]
    if v == "greet":
        return greet_view(svc)
    if v == "today":
        return today_view(svc, int(spec.get("days") or 0))
    return person_view(svc, spec["chat_jid"])


def intent(r: Router, n: str, a: dict, st, res, inb) -> None:
    from .router import Reply

    svc = r.svc
    if n == "greet":
        return r.show(st, {"view": "greet"}, res)
    if n == "today":
        return r.show(st, {"view": "today", "days": DAY_WORDS.get(a.get("day") or "היום", 0)}, res)
    # "מה עם X": a person or group first, then a project, otherwise a search
    who = (a.get("arg") or "").strip().strip("?").strip()
    who = re.sub(r"^(?:ה)?(?:לקוחה|לקוח|ספק)\s+", "", who)
    cands = svc.store.find_chat(who) if who else []
    exact = [c for c in cands if c["name"] == who]
    cands = exact if len(exact) == 1 else cands
    if len(cands) == 1:
        st.set_focus("chat", cands[0]["jid"], cands[0]["name"], cands[0]["jid"])
        return r.show(st, {"view": "person", "chat_jid": cands[0]["jid"]}, res)
    projects = svc.projects.find(who) if who else []
    if len(projects) == 1 and not cands:
        return r.show(st, {"view": "project", "project_id": projects[0]["id"]}, res)
    if len(cands) > 1:
        items = [MenuItem(short(c["name"], 40), "about_chat", {"chat_jid": c["jid"]}) for c in cands[:6]]
        lines = ["למי התכוונת?", *[f"{i}. {it.label}" for i, it in enumerate(items, 1)]]
        return res.replies.append(Reply("\n".join(lines), items))
    text, items = offline_answer(svc, who or a.get("_text", ""))
    res.replies.append(Reply(text, items))


def action(r: Router, act: str, a: dict, st, res) -> None:
    svc = r.svc
    jid = a["chat_jid"]
    st.set_focus("chat", jid, svc.store.chat_name(jid), jid)
    return r.show(st, {"view": "person", "chat_jid": jid}, res)
