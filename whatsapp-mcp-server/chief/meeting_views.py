"""WhatsApp screens and commands for meetings, documents and the knowledge search (phase 4).

The router hands over the intents, menu actions and views listed in INTENTS / ACTIONS / VIEWS. Every list the
owner can answer by number is a menu bound to item IDs; every message to someone else is a draft that needs
an approval code.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from .conversation import MenuItem
from .design import plan_set_of
from .extraction import short
from .knowledge import DOC_HE, DOC_ICON, DOC_WORDS, HEB_PREFIX
from .meetings import SECTIONS
from .timeutil import fmt_date, now_ts

if TYPE_CHECKING:  # pragma: no cover
    from .router import Router
    from .service import AgentService

INTENTS = ("meeting_summary", "meeting_prep", "meetings_upcoming", "project_docs", "knowledge")
ACTIONS = ("meeting_apply", "meeting_client", "meeting_discard", "meeting_pick", "meeting_set_project", "meeting_open",
           "meeting_prep_show")
VIEWS = ("meeting", "meetings", "docs", "knowledge")
KIND_ICON = {"decision": "✅", "change": "🔧", "finance": "💰", "meeting": "📝", "doc": "📄"}
KIND_HE = {"decision": "החלטה", "change": "שינוי", "finance": "כספים", "meeting": "פגישה", "doc": "מסמך"}


def _numbered(lines: list[str], items: list[MenuItem]) -> list[str]:
    return lines + [f"{i}. {it.label}" for i, it in enumerate(items, 1)]


# -- views ------------------------------------------------------------------------------------------
def render_view(svc: AgentService, spec: dict) -> tuple[str, list[MenuItem]]:
    v = spec["view"]
    if v == "meeting":
        return meeting_view(svc, int(spec["note_id"]))
    if v == "meetings":
        return meetings_view(svc)
    if v == "docs":
        return docs_view(svc, spec.get("project_id"), spec.get("doc_type"), spec.get("q", ""))
    return knowledge_view(svc, spec.get("q", ""), spec.get("project_id"))


def meeting_view(svc: AgentService, nid: int) -> tuple[str, list[MenuItem]]:
    n = svc.meetings.get(nid)
    if not n:
        return "הסיכום לא נמצא.", []
    p = svc.projects.get(n["project_id"]) if n["project_id"] else None
    data = n["data"]
    lines = [f"📝 *סיכום {n['title']}*",
             f"📁 פרויקט: *{p['name']}*" if p else "❔ לא זיהיתי לאיזה פרויקט זה שייך"]
    for key, title in SECTIONS:
        rows = data.get(key) or []
        if rows:
            lines += ["", title, *[f"• {short(r['text'], 140)}" for r in rows[:10]]]
    if n["status"] == "applied":
        lines += ["", "✔️ כבר הוכנס למערכת."]
        items = [MenuItem("✉️ נסחי גרסה ללקוח", "meeting_client", {"note_id": nid})]
        if p:
            items.append(MenuItem("📁 כרטיס הפרויקט", "project_open", {"project_id": p["id"]}))
        return "\n".join(_numbered(lines + [""], items)), items
    if n["status"] == "discarded":
        return "\n".join(lines + ["", "🗑️ הסיכום נמחק."]), []
    lines += ["", "מה לעשות?"]
    items = [MenuItem("✅ להכניס למערכת (החלטות, שינויים ומשימות)", "meeting_apply", {"note_id": nid}),
             MenuItem("✉️ נסחי גרסה ללקוח", "meeting_client", {"note_id": nid}),
             MenuItem("📁 " + ("פרויקט אחר" if p else "לבחור פרויקט"), "meeting_pick", {"note_id": nid}),
             MenuItem("🗑️ למחוק את הסיכום", "meeting_discard", {"note_id": nid})]
    return "\n".join(_numbered(lines, items)), items


def meetings_view(svc: AgentService) -> tuple[str, list[MenuItem]]:
    rows = [m for m in svc.meetings.upcoming(ahead=7 * 86400, behind=0) if m["start"] >= now_ts()]
    if not rows:
        return ("📅 אין פגישות קרובות שאני מכירה.\n"
                "אני רואה פגישות שהוספת ליומן דרכי (*אירועים*) ופגישות של היום מ-SND."), []
    lines = ["📅 *הפגישות הקרובות*"]
    items = []
    for m in rows[:10]:
        p = svc.projects.get(m["project_id"]) if m["project_id"] else None
        label = f"{svc.meetings._when(m['start'])} {short(m['title'], 30)}" + (f" ({p['name']})" if p else "")
        items.append(MenuItem(label, "meeting_prep_show", {"meeting": m}))
    lines = _numbered(lines, items)
    lines.append("השיבי מספר לדף הכנה לפגישה")
    return "\n".join(lines), items


def docs_view(svc: AgentService, pid: int | None, doc_type: str | None, q: str = "") -> tuple[str, list[MenuItem]]:
    rows = svc.knowledge.docs(pid, doc_type, q)
    p = svc.projects.get(pid) if pid else None
    what = DOC_HE.get(doc_type or "", "מסמכים") if doc_type else "מסמכים"
    head = f"📂 *{what}" + (f" · {p['name']}" if p else "") + (f" · \"{q}\"" if q else "") + "*"
    if not rows:
        return head + "\nלא מצאתי קבצים כאלה בצ'אטים המורשים" + (" של הפרויקט." if p else "."), []
    lines = [f"{head} ({len(rows)})"]
    items: list[MenuItem] = []
    order = ["plan", "render", "quote", "contract", "spec", "invoice", "other"]
    for t in order:
        group = [r for r in rows if r["doc_type"] == t]
        if not group:
            continue
        lines.append(f"{DOC_ICON[t]} *{DOC_HE[t]}*")
        for r in group[:8]:
            name = r["filename"] or short(r["caption"] or DOC_HE[t], 30)
            bits = [x for x in (r["plan_set"], f"v{r['version']}" if r["version"] and r["version"][0].isdigit()
                                else r["version"]) if x]
            meta = " · ".join([*bits, fmt_date(r["ts"], svc.tz), r["sender"] or ""])
            items.append(MenuItem(short(name, 30), "send_media", {"chat_jid": r["chat_jid"], "message_id": r["message_id"]}))
            lines.append(f"{len(items)}. {short(name, 40)}" + (" ⭐ אחרונה" if r["latest"] and len(group) > 1 else "")
                         + f"\n   {meta}")
    lines.append("השיבי מספר ואשלח לך את הקובץ")
    return "\n".join(lines), items


def knowledge_view(svc: AgentService, q: str, pid: int | None = None) -> tuple[str, list[MenuItem]]:
    hits = svc.knowledge.search(q, pid)
    if not hits:
        return (f"📚 לא מצאתי במידע המסודר (החלטות, שינויים, כספים, פגישות ומסמכים) משהו על \"{q}\".\n"
                f"אפשר לחפש בהודעות עצמן: *חפשי {q}*"), []
    lines = [f"📚 *מה ידוע על \"{q}\"*"]
    items: list[MenuItem] = []
    names: dict = {}
    for h in hits:
        if h.get("project_id") and h["project_id"] not in names:
            pr = svc.projects.get(h["project_id"])
            names[h["project_id"]] = pr["name"] if pr else ""
        where = names.get(h.get("project_id"), "")
        head = f"{KIND_ICON[h['kind']]} {KIND_HE[h['kind']]}" + (f" · {where}" if where else "") + \
            f" · {fmt_date(h['ts'], svc.tz)}"
        if h["kind"] == "decision" and h["status"] == "pending":
            head += " · ⏳ פתוח"
        body = short(h["text"] or h["title"], 120)
        if h["kind"] == "doc":
            items.append(MenuItem(short(h["title"], 30), "send_media", {"chat_jid": h["chat_jid"], "message_id": h["id"]}))
        elif h["kind"] == "change":
            items.append(MenuItem(short(h["title"] or "שינוי", 30), "change", {"change_id": h["id"]}))
        elif h["kind"] == "meeting":
            items.append(MenuItem(short(h["title"], 30), "meeting_open", {"note_id": h["id"]}))
        elif h.get("project_id"):
            view = "decisions" if h["kind"] == "decision" else "finance"
            items.append(MenuItem(short(h["title"] or where, 30), "show", {"spec": {"view": view, "project_id": h["project_id"]}}))
        else:
            lines.append(f"• {head}\n   \"{body}\"")
            continue
        lines.append(f"{len(items)}. {head}\n   \"{body}\"")
    lines.append("השיבי מספר לפרטים")
    return "\n".join(lines), items


# -- commands ---------------------------------------------------------------------------------------
def intent(r: Router, n: str, a: dict, st, res, inb) -> None:
    from .router import Reply

    svc = r.svc
    if n == "meeting_summary":
        raw = inb.text if (inb.text and inb.media_type != "audio") else a.get("_text", "")
        nid = svc.meetings.create(raw)
        if not nid:
            return res.replies.append(Reply(
                "📝 כדי שאסדר סיכום פגישה, כתבי (או הקליטי) *סיכום פגישה* ואחריו מה סוכם, למשל:\n"
                "_סיכום פגישה עם דנה - וילה הרצליה: סגרנו אריחים אפורים לאמבטיה. הארון במטבח בגובה 240. "
                "דנה תשלח תמונות של הידיות. עוד לא החלטנו על התאורה בסלון._"))
        svc.audit.log("owner", "meeting.summary", str(nid))
        return r.show(st, {"view": "meeting", "note_id": nid}, res)
    if n == "meetings_upcoming":
        return r.show(st, {"view": "meetings"}, res)
    if n == "meeting_prep":
        arg = (a.get("arg") or "").strip()
        rows = [m for m in svc.meetings.upcoming(ahead=7 * 86400, behind=0) if m["project_id"] and m["start"] >= now_ts()]
        if arg:
            pids = [x["id"] for x in svc.projects.find(arg, statuses=("active",))]
            rows = [m for m in rows if m["project_id"] in pids or arg in f"{m['title']} {m['person']}"]
            if not rows and len(pids) == 1:  # no meeting on the calendar - prepare for the project itself
                p = svc.projects.get(pids[0])
                text, items = svc.meetings.prep({"project_id": p["id"], "title": f"פגישה - {p['name']}", "start": None})
                return res.replies.append(_reply(text, items))
        if not rows:
            return res.replies.append(Reply(
                "📋 לא מצאתי פגישה קרובה שקשורה לפרויקט." + ("" if arg else " אפשר: *הכנה לפגישה* ושם הפרויקט.")))
        if len(rows) > 1 and not arg:
            return r.show(st, {"view": "meetings"}, res)
        text, items = svc.meetings.prep(rows[0])
        return res.replies.append(_reply(text, items))
    if n == "project_docs":
        doc_type = DOC_WORDS.get(a.get("kind") or "")
        arg = a.get("arg", "")
        if a.get("latest"):
            return _latest(r, arg, doc_type, res)
        rows = svc.projects.find(arg)
        if len(rows) == 1:
            return r.show(st, {"view": "docs", "project_id": rows[0]["id"], "doc_type": doc_type}, res)
        if rows:
            p = r._pick_project(arg, res)
            return r.show(st, {"view": "docs", "project_id": p["id"], "doc_type": doc_type}, res) if p else None
        if a.get("kind") in ("מסמכים", "קבצים") and svc.perms.find_chats(arg, limit=1):
            c = r._one_chat(arg, res)  # not a project: the documents of a chat with that name
            return r.show(st, {"view": "documents", "chat_jid": c["jid"]}, res) if c else None
        return r.show(st, {"view": "docs", "project_id": None, "doc_type": doc_type, "q": arg}, res)
    if n == "knowledge":
        q = (a.get("arg") or "").strip()
        rows = svc.projects.find(q, statuses=("active",))
        if len(rows) == 1 and rows[0]["name"].replace("פרויקט ", "") in q:
            return r.show(st, {"view": "project", "project_id": rows[0]["id"]}, res)
        return r.show(st, {"view": "knowledge", "q": q}, res)
    return None


def _latest(r: Router, arg: str, doc_type: str | None, res) -> None:
    """"הגרסה האחרונה של תוכנית החשמל בוילה" - the newest matching file, ready to send to the owner."""
    from .router import Reply

    svc = r.svc
    pid = svc.projects.match_text(arg)
    if not pid:
        rows = svc.projects.find(arg, statuses=("active",))
        pid = rows[0]["id"] if len(rows) == 1 else None
    q = plan_set_of(arg) or _without_project(svc, arg, pid)
    rows = svc.knowledge.docs(pid, doc_type, q, limit=10)
    if not rows:
        return res.replies.append(Reply(f"📂 לא מצאתי קובץ של \"{arg}\" בצ'אטים המורשים."))
    d = rows[0]
    name = d["filename"] or DOC_HE[d["doc_type"]]
    meta = " · ".join(x for x in (d["plan_set"], d["version"] and f"גרסה {d['version']}", fmt_date(d["ts"], svc.tz),
                                  d["sender"]) if x)
    items = [MenuItem("📤 שלחי לי את הקובץ", "send_media", {"chat_jid": d["chat_jid"], "message_id": d["message_id"]})]
    if len(rows) > 1:
        items.append(MenuItem("📂 כל הגרסאות", "show", {"spec": {"view": "docs", "project_id": pid, "doc_type": doc_type,
                                                              "q": q}}))
    return res.replies.append(Reply("\n".join(_numbered([f"⭐ *הגרסה האחרונה:* {name}", f"   {meta}"], items)), items))


def _without_project(svc: AgentService, text: str, pid: int | None) -> str:
    if not pid:
        return text
    p = svc.projects.get(pid) or {}
    words = set((p.get("name") or "").split()) | set(json.loads(p.get("keywords") or "[]"))
    return " ".join(w for w in text.split() if w not in words and HEB_PREFIX.sub("", w) not in words)


def _reply(text: str, items: list):
    from .router import Reply

    menu = [MenuItem(label, action, args) for label, action, args in items]
    return Reply("\n".join(_numbered([text], menu)), menu)


def action(r: Router, act: str, a: dict, st, res) -> None:
    from .router import Reply

    svc = r.svc
    if act == "meeting_prep_show":
        if a["meeting"].get("project_id"):
            text, items = svc.meetings.prep(a["meeting"])
        else:
            text, items = (f"📋 *{a['meeting']['title']}*\nלא מצאתי פרויקט שקשור לפגישה, אז אין לי מה להכין. "
                           "אפשר לשייך את הצ'אט לפרויקט: *שייכי את* (שם הצ'אט) *לפרויקט* (שם)."), []
        return res.replies.append(_reply(text, items))
    nid = int(a["note_id"])
    n = svc.meetings.get(nid)
    if not n:
        return res.replies.append(Reply("הסיכום לא נמצא."))
    if act == "meeting_open":
        return r.show(st, {"view": "meeting", "note_id": nid}, res)
    if act == "meeting_discard":
        svc.meetings.discard(nid)
        return res.replies.append(Reply("🗑️ הסיכום נמחק. שום דבר לא הוכנס למערכת."))
    if act == "meeting_pick":
        projects = svc.projects.list(statuses=("active",))[:8]
        items = [MenuItem(short(p["name"], 30), "meeting_set_project", {"note_id": nid, "project_id": p["id"]})
                 for p in projects]
        items.append(MenuItem("בלי פרויקט", "meeting_set_project", {"note_id": nid, "project_id": None}))
        return res.replies.append(Reply("\n".join(_numbered(["לאיזה פרויקט שייכת הפגישה?"], items)), items))
    if act == "meeting_set_project":
        if n["status"] != "draft":
            return res.replies.append(Reply("הסיכום כבר הוכנס למערכת - אי אפשר לשנות לו פרויקט."))
        svc.meetings.set_project(nid, a.get("project_id"))
        return r.show(st, {"view": "meeting", "note_id": nid}, res)
    if act == "meeting_apply":
        if n["status"] == "applied":
            return res.replies.append(Reply("✔️ הסיכום הזה כבר הוכנס למערכת."))
        if n["status"] != "draft":
            return res.replies.append(Reply("הסיכום נמחק."))
        c = svc.meetings.apply(nid)
        svc.audit.log("owner", "meeting.apply", str(nid), c)
        parts = [f"{c['decisions']} החלטות" if c.get("decisions") else "",
                 f"{c['changes']} שינויים לתוכניות" if c.get("changes") else "",
                 f"{c['me'] + c['them']} משימות" if c.get("me") or c.get("them") else "",
                 f"{c['questions']} שאלות פתוחות" if c.get("questions") else ""]
        msg = "✅ הוכנס למערכת: " + (", ".join(x for x in parts if x) or "אין פריטים") + "."
        if n["project_id"]:
            items = [MenuItem("📁 כרטיס הפרויקט", "project_open", {"project_id": n["project_id"]}),
                     MenuItem("✉️ נסחי גרסה ללקוח", "meeting_client", {"note_id": nid})]
            return res.replies.append(Reply("\n".join(_numbered([msg], items)), items))
        return res.replies.append(Reply(msg))
    if act == "meeting_client":
        text = svc.meetings.client_text(nid)
        jid = svc.projects.client_chat(n["project_id"]) if n["project_id"] else ""
        if not jid:
            return res.replies.append(Reply("✉️ לא ברור לי לאיזה צ'אט של הלקוח לשלוח (שייכי את הצ'אט לפרויקט). "
                                            "הנה הטקסט להעתקה:\n\n" + text))
        return r._make_draft(jid, text, svc.store.chat_name(jid), res)
    return None
