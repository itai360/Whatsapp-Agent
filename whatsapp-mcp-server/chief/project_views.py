"""WhatsApp screens for projects and design work: the project file ("מה נשאר לי לסגור?"), change
requests, the AutoCAD list and decisions. Every list the owner can answer by number is a menu bound
to record ids."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .conversation import MenuItem
from .design import STATUS_HE as CHANGE_HE
from .extraction import short
from .hebrew import to
from .projects import STAGES
from .projects import STATUS_HE as PROJECT_HE
from .readable import clean, describe, label
from .timeutil import fmt_age, fmt_date, now_ts

if TYPE_CHECKING:  # pragma: no cover
    from .service import AgentService

KIND_FIN_HE = {"quote_in": "הצעה שהתקבלה", "quote_out": "הצעה שנשלחה", "payment_due": "תשלום לגבייה/לתשלום",
               "payment_reported": "תשלום שדווח", "order": "הזמנה", "delivery": "אספקה", "installation": "התקנה"}


def _numbered(lines: list[str], items: list[MenuItem]) -> None:
    lines += [f"{i}. {it.label}" for i, it in enumerate(items, 1)]


def project_list(svc: AgentService) -> tuple[str, list[MenuItem]]:
    rows = svc.projects.list()
    if not rows:
        return ("📁 *פרויקטים*\nעוד אין פרויקטים.\nפתיחה: *פרויקט חדש וילה הרצליה*\n"
                "קבוצות בשם \"פרויקט ...\", \"דירת ...\" או \"משפחת ...\" יוצעו לבד."), []
    lines = ["📁 *פרויקטים*"]
    items = []
    for p in rows[:20]:
        n_open = svc.db.scalar("SELECT COUNT(1) FROM tasks WHERE project_id = ? AND status NOT IN "
                               "('done','dismissed','cancelled')", (p["id"],), 0)
        tag = " _(מוצע - לאישורך)_" if p["status"] == "suggested" else (" _(מושהה)_" if p["status"] == "paused" else "")
        label = f"{p['name']}{tag}" + (f" · {n_open} פתוחים" if n_open else "")
        items.append(MenuItem(label, "project_open", {"project_id": p["id"]}))
    _numbered(lines, items)
    lines += ["", "השיבי מספר לתיק הפרויקט · *פרויקט חדש* שם"]
    return "\n".join(lines), items


def project_card(svc: AgentService, pid: int) -> tuple[str, list[MenuItem]]:
    d = svc.projects.card_data(pid)
    p = d["project"]
    if not p:
        return "הפרויקט לא נמצא.", []
    head = f"📁 *{p['name']}* · {PROJECT_HE.get(p['status'], p['status'])}"
    lines = [head]
    meta = [x for x in (f"👤 {p['client_name']}" if p["client_name"] else "",
                        f"🏷️ שלב: {p['stage']}" if p["stage"] else "") if x]
    if meta:
        lines.append(" · ".join(meta))
    if d["chats"]:
        lines.append(f"💬 {len(d['chats'])} צ'אטים" + (f" · הודעה אחרונה לפני {fmt_age(now_ts() - d['last_msg'])}"
                                                    if d["last_msg"] else ""))
    clarify = [c for c in d["changes"] if c["status"] == "needs_clarification" or c["contradicts_id"]]
    pending = [c for c in d["changes"] if c["status"] == "requested" and not c["contradicts_id"]]
    approved = [c for c in d["changes"] if c["status"] == "approved"]
    quotes = [f for f in d["finance"] if f["kind"] in ("quote_in", "quote_out")]
    pays = [f for f in d["finance"] if f["kind"] == "payment_due"]
    deliveries = [f for f in d["finance"] if f["kind"] in ("order", "delivery", "installation")]
    anything = any((d["tasks"], d["waiting"], d["changes"], d["decisions_pending"], d["finance"], d["rounds"]))
    lines += ["", "*מה נשאר לסגור:*"]
    if not anything:
        lines.append("אין עדיין מספיק מידע על הפרויקט הזה כדי לומר.\n"
                     "כדי שאדע יותר: *שייכי את* (שם הצ'אט) *לפרויקט " + p["name"] + "*")
    if d["overdue"]:
        lines.append(f"⚠️ באיחור ({len(d['overdue'])}): " + "; ".join(label(t, 45) for t in d["overdue"][:3]))
    if d["tasks"]:
        lines.append(f"✅ משימות שלך ({len(d['tasks'])}): " + "; ".join(label(t, 45) for t in d["tasks"][:3]))
    if d["waiting"]:
        lines.append(f"⏳ את מחכה לאחרים ({len(d['waiting'])}): " + "; ".join(label(t, 45) for t in d["waiting"][:3]))
    if d["blocked"]:
        lines.append(f"🚧 חסום ({len(d['blocked'])}): " + "; ".join(label(t, 45) for t in d["blocked"][:2]))
    if d["changes"]:
        lines.append(f"✏️ שינויים פתוחים: {len(d['changes'])}"
                     + (f" · ❓ לבירור {len(clarify)}" if clarify else "")
                     + (f" · ממתינים לאישורך {len(pending)}" if pending else "")
                     + (f" · לביצוע באוטוקאד {len(approved)}" if approved else ""))
    after = [c for c in d["changes"] if c["after_approval"]]
    if after:
        lines.append(f"🔁 שינויים אחרי אישור סופי: {len(after)} (ייתכן שזו תוספת לעבודה)")
    if d["decisions_pending"]:
        lines.append(f"📌 החלטות שמחכות: {len(d['decisions_pending'])}")
    if d["rounds"]:
        per: dict[str, list[dict]] = {}
        for r in d["rounds"]:
            per.setdefault(r["plan_set"], []).append(r)
        limit = p.get("max_revision_rounds")
        parts = []
        for ps, rs in per.items():
            last = rs[-1]
            mark = " ✔️סופי" if last["final"] else (" ✅" if last["approved_at"] else "")
            over = " ⚠️" if limit and len(rs) > limit else ""
            parts.append(f"{ps} {len(rs)}" + (f"/{limit}" if limit else "") + mark + over)
        lines.append("🔁 סבבים: " + ", ".join(parts))
    if quotes or pays or deliveries:
        lines.append("💰 " + " · ".join(x for x in (f"הצעות פתוחות {len(quotes)}" if quotes else "",
                                                    f"תשלומים {len(pays)}" if pays else "",
                                                    f"אספקות/התקנות {len(deliveries)}" if deliveries else "") if x))
    nxt = _next_step(d, clarify, pending)
    if nxt:
        lines += ["", f"➡️ *הצעד הבא:* {nxt}"]
    items: list[MenuItem] = []
    if p["status"] == "suggested":
        items += [MenuItem("✅ כן, זה פרויקט", "project_status", {"project_id": pid, "status": "active"}),
                  MenuItem("❌ לא פרויקט", "project_status", {"project_id": pid, "status": "rejected"})]
    items += [MenuItem("✅ משימות הפרויקט", "view", {"view": "tasks", "project_id": pid}),
              MenuItem("✏️ שינויים בתכנון", "view", {"view": "changes", "project_id": pid}),
              MenuItem("📐 רשימה לאוטוקאד", "view", {"view": "autocad", "project_id": pid}),
              MenuItem("📌 החלטות ובחירות", "view", {"view": "decisions", "project_id": pid}),
              MenuItem("💰 כספים והצעות", "view", {"view": "finance", "project_id": pid}),
              MenuItem("🏷️ עדכני שלב", "project_stage_menu", {"project_id": pid}),
              MenuItem("💬 הצ'אטים של הפרויקט", "project_chats", {"project_id": pid})]
    if p["status"] == "active":
        items.append(MenuItem("⏸️ השהי / סיימי פרויקט", "project_close_menu", {"project_id": pid}))
    lines.append("")
    _numbered(lines, items)
    lines.append("0. חזור")
    return "\n".join(lines), items


def _next_step(d: dict, clarify: list, pending: list) -> str:
    if d["overdue"]:
        return f"{describe(d['overdue'][0])[0]} - ⚠️ המועד עבר"
    if clarify:
        c = clarify[0]
        return f"לברר עם {c['requested_by'] or 'הלקוח'} את {c['item']}" + (f" ב{c['space']}" if c["space"] else "")
    mine = [t for t in d["tasks"] if t.kind in ("followup", "quote")]
    if mine:
        m = mine[0]
        return f"לענות {to(m.person_name or m.chat_name)}" + (f": \"{clean(m.quote, 50)}\"" if m.quote and not m.quote.startswith("📎") else "")
    if pending:
        return f"לאשר או לדחות {len(pending)} בקשות שינוי"
    if d["tasks"]:
        return label(d["tasks"][0], 60)
    if d["waiting"]:
        w = d["waiting"][0]
        return f"לבדוק מול {w.person_name or w.chat_name} ({fmt_age(now_ts() - w.waiting_since)} בהמתנה)"
    return ""


def changes_view(svc: AgentService, pid: int | None) -> tuple[str, list[MenuItem]]:
    rows = svc.design.changes(pid)
    p = svc.projects.get(pid) if pid else None
    title = f"✏️ *שינויים בתכנון · {p['name']}*" if p else "✏️ *שינויים בתכנון (כל הפרויקטים)*"
    if not rows:
        return title + "\nאין בקשות שינוי פתוחות.", []
    lines, items = [title], []
    for c in rows[:20]:
        mark = "❓ " if (c["status"] == "needs_clarification" or c["contradicts_id"]) else (
            "✅ " if c["status"] == "approved" else "")
        where = " · ".join(x for x in (c["space"], c["item"]) if x)
        items.append(MenuItem(f"{mark}{where}: {short(c['request'], 50)}", "change", {"change_id": c["id"]}))
    _numbered(lines, items)
    lines += ["", "❓ = דורש בירור · ✅ = לביצוע · השיבי מספר לפרטים"]
    return "\n".join(lines), items


def change_detail(svc: AgentService, cid: int) -> tuple[str, list[MenuItem]]:
    c = svc.design.get(cid)
    if not c:
        return "השינוי לא נמצא.", []
    p = svc.projects.get(c["project_id"]) if c["project_id"] else None
    lines = [f"✏️ *{' · '.join(x for x in (c['space'], c['item']) if x) or 'בקשת שינוי'}*",
             f"\"{short(c['request'], 400)}\"",
             f"👤 {c['requested_by'] or '-'} · {fmt_date(c['requested_at'], svc.tz)}"
             + (f" · 📁 {p['name']}" if p else "") + (f" · {c['plan_set']}" if c["plan_set"] else ""),
             f"סטטוס: *{CHANGE_HE.get(c['status'], c['status'])}*"]
    if c["after_approval"]:
        lines.append(f"🔁 {c['scope_risk'] or 'אחרי אישור סופי'}")
    if c["contradicts_id"]:
        o = svc.design.get(c["contradicts_id"])
        if o:
            lines.append(f"⚠️ סותר את: \"{short(o['request'], 150)}\" ({o['requested_by']}, "
                         f"{fmt_date(o['requested_at'], svc.tz)})")
    acts = []
    if c["contradicts_id"]:
        acts += [("החדש נכון", "change_resolve", {"keep": "new"}), ("הקודם נכון", "change_resolve", {"keep": "old"})]
    acts += [("✅ לביצוע באוטוקאד", "change_set", {"status": "approved"}),
             ("✔️ בוצע", "change_set", {"status": "done"}),
             ("❓ דורש בירור", "change_set", {"status": "needs_clarification"}),
             ("✍️ נסחי שאלת הבהרה", "change_ask", {}),
             ("❌ לא רלוונטי", "change_set", {"status": "rejected"}),
             ("💬 הציגי את השיחה", "show_chat", {"chat_jid": c["chat_jid"]})]
    items = [MenuItem(label, action, {"change_id": cid, **args}) for label, action, args in acts]
    lines.append("")
    _numbered(lines, items)
    lines.append("0. חזור")
    return "\n".join(lines), items


def autocad_view(svc: AgentService, pid: int) -> tuple[str, list[MenuItem]]:
    p = svc.projects.get(pid)
    if not p:
        return "הפרויקט לא נמצא.", []
    groups = svc.design.autocad(pid)
    lines = [f"📐 *רשימה לאוטוקאד · {p['name']}*", f"_{fmt_date(now_ts(), svc.tz)}_"]

    def block(title: str, rows: list[dict]) -> None:
        if not rows:
            return
        lines.extend(["", f"*{title} ({len(rows)})*"])
        by_set: dict[str, list[dict]] = {}
        for c in rows:
            by_set.setdefault(c["plan_set"] or "כללי", []).append(c)
        for ps, cs in by_set.items():
            if len(by_set) > 1:
                lines.append(f"_{ps}_")
            for c in cs:
                where = " · ".join(x for x in (c["space"], c["item"]) if x)
                lines.append(f"• {where}: {short(c['request'], 120)} ({c['requested_by']}, "
                             f"{fmt_date(c['requested_at'], svc.tz)})")

    block("✅ מאושר - לתקן בתוכנית", groups["approved"])
    block("⏳ ממתין לאישורך", groups["pending"])
    block("❓ דורש בירור לפני שמתקנים", groups["clarify"])
    if not any(groups.values()):
        lines.append("\nאין שינויים פתוחים לפרויקט הזה.")
    items = [MenuItem("✏️ לכל השינויים", "view", {"view": "changes", "project_id": pid})]
    lines += ["", "1. ✏️ לכל השינויים (לסמן בוצע / לביצוע)"]
    return "\n".join(lines), items


def decisions_view(svc: AgentService, pid: int | None, query: str = "") -> tuple[str, list[MenuItem]]:
    rows = svc.design.decisions(pid, query=query)
    p = svc.projects.get(pid) if pid else None
    title = "📌 *החלטות ובחירות" + (f" · {p['name']}" if p else "") + (f" · \"{query}\"" if query else "") + "*"
    if not rows:
        return title + "\nלא מצאתי החלטות רשומות" + (f" על \"{query}\"" if query else "") + ".", []
    lines = [title]
    for d in rows[:15]:
        lines.append(f"• *{d['subject']}*: \"{short(d['text'], 100)}\" - {d['decided_by']}, "
                     f"{fmt_date(d['ts'], svc.tz)}")
    return "\n".join(lines), []


def finance_view(svc: AgentService, pid: int | None, kinds: list | None = None) -> tuple[str, list[MenuItem]]:
    from .business_views import finance_view as fv

    return fv(svc, pid, tuple(kinds) if kinds else None)


def stage_menu(pid: int) -> tuple[str, list[MenuItem]]:
    items = [MenuItem(s, "project_stage", {"project_id": pid, "stage": s}) for s in STAGES]
    lines = ["🏷️ *באיזה שלב הפרויקט?*"]
    _numbered(lines, items)
    return "\n".join(lines), items
