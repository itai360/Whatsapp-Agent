"""WhatsApp screens and commands for money, leads, the Thursday business review and the week plan
(phase 5). The router hands over the intents, menu actions and views listed below. Every list is a menu
bound to item IDs; every message to someone else is a draft that needs an approval code.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .conversation import MenuItem
from .extraction import short
from .finance import KIND_HE, KIND_ICON, money, money_vat
from .leads import STATUS_HE as LEAD_HE
from .leads import call_offer, first_reply
from .readable import due_bit, fmt_due, label
from .timeutil import (
    HEB_WEEKDAYS,
    fmt_age,
    fmt_date,
    fmt_when,
    heb_weekday_index,
    now_ts,
    start_of_local_day,
    to_local,
)

if TYPE_CHECKING:  # pragma: no cover
    from .router import Router
    from .service import AgentService

INTENTS = ("finance", "finance_quotes", "compare_quotes", "leads", "review", "week_plan", "review_toggle")
ACTIONS = ("fin_item", "fin_set", "lead", "lead_set", "lead_draft", "lead_won")
VIEWS = ("fin_item", "compare", "leads", "lead", "review", "week_plan")
B = "business"


def _numbered(lines: list[str], items: list[MenuItem]) -> list[str]:
    return lines + [f"{i}. {it.label}" for i, it in enumerate(items, 1)]


def _fin_line(svc, f: dict, n: int) -> str:
    who = f["counterparty"] or svc.store.chat_name(f["chat_jid"])
    bits = [money_vat(f["amount"], f["vat"]) if f["amount"] else ""]
    if f["kind"] in ("quote_in", "quote_out") and f["version"] > 1:
        bits.append(f"גרסה {f['version']}")
    if f["due_at"]:
        when = fmt_due(f["due_at"], svc.tz)
        bits.append(f"⚠️ המועד עבר ({when})" if f["due_at"] < now_ts() else f"⏰ עד {when}")
    dev = svc.finance.deviation(f)
    if dev:
        bits.append(f"⚠️ +{round(dev * 100)}% מההצעה")
    line = f"{n}. *{who}*" + (f" · {f['subject']}" if f["subject"] else "") + " · " + " · ".join(b for b in bits if b)
    if f["excluded"]:
        line += f"\n   ✂️ לא כולל: {short(f['excluded'], 80)}"
    return line


# -- views ------------------------------------------------------------------------------------------
def finance_view(svc: AgentService, pid: int | None, kinds: tuple | None = None) -> tuple[str, list[MenuItem]]:
    fin = svc.finance
    p = svc.projects.get(pid) if pid else None
    title = "💰 *כספים" + (f" · {p['name']}" if p else "") + "*"
    rows = fin.items(pid, kinds)
    missing = fin.missing_quotes(pid) if not kinds or "quote_in" in kinds else []
    if not rows and not missing:
        return title + "\nאין פריטים כספיים פתוחים" + (" בפרויקט." if p else "."), []
    lines, items = [title], []
    groups = [("💳 *לשלם*", [f for f in rows if f["kind"] == "payment_due" and f["direction"] != "in"]),
              ("💰 *לגבות*", [f for f in rows if f["kind"] == "payment_due" and f["direction"] == "in"]),
              ("🧾 *הצעות שהתקבלו*", [f for f in rows if f["kind"] == "quote_in"]),
              ("📤 *הצעות ששלחת*", [f for f in rows if f["kind"] == "quote_out"]),
              ("📦 *הזמנות, אספקות והתקנות*", [f for f in rows if f["kind"] in ("order", "delivery", "installation")])]
    for head, group in groups:
        if not group:
            continue
        lines += ["", head]
        for f in group[:8]:
            items.append(MenuItem(short(f["counterparty"] or KIND_HE[f["kind"]], 24), "fin_item", {"fin_id": f["id"]}))
            lines.append(_fin_line(svc, f, len(items)))
    if missing:
        lines += ["", "⏳ *הצעות שביקשת ועוד לא הגיעו*"]
        for t in missing[:6]:
            items.append(MenuItem(short(t.title, 24), "task", {"task_id": t.id}, ver=t.updated_at))
            lines.append(f"{len(items)}. {label(t, 60)} · כבר {fmt_age(now_ts() - t.waiting_since)}")
    tot = fin.totals(pid)
    if tot["collect"] or tot["pay"]:
        lines += ["", f"סה\"כ לגבות: *{money(tot['collect'])}* · לשלם: *{money(tot['pay'])}*"
                  + (" _(חלק בלי מע\"מ ידוע)_" if tot["unknown_vat"] else "")]
    lines.append("השיבי מספר לפרטים")
    return "\n".join(lines), items


def fin_item_view(svc: AgentService, fid: int) -> tuple[str, list[MenuItem]]:
    f = svc.finance.get(fid)
    if not f:
        return "הפריט לא נמצא (ייתכן שהצ'אט הוסתר).", []
    p = svc.projects.get(f["project_id"]) if f["project_id"] else None
    lines = [f"{KIND_ICON[f['kind']]} *{KIND_HE[f['kind']]}* · {f['counterparty']}",
             *([f"📁 {p['name']}"] if p else []),
             f"💵 {money_vat(f['amount'], f['vat'])}" if f["amount"] else "💵 בלי סכום",
             *([f"📌 {f['subject']}"] if f["subject"] else []),
             *([f"✂️ לא כולל: {f['excluded']}"] if f["excluded"] else []),
             *([f"📅 {fmt_when(f['due_at'], svc.tz)}"] if f["due_at"] else []),
             f"🗓️ {fmt_date(f['ts'], svc.tz)} · \"{short(f['quote'], 200)}\""]
    dev = svc.finance.deviation(f)
    if dev:
        lines.append(f"⚠️ גבוה ב-{round(dev * 100)}% מההצעה האחרונה של אותו ספק")
    if f["status"] != "open":
        lines.append({"done": "✔️ בוצע", "cancelled": "🚫 בוטל", "superseded": "🔁 הוחלף בגרסה חדשה"}.get(f["status"], ""))
        return "\n".join(lines), []
    done = {"payment_due": "✅ שולם", "quote_in": "✅ אושרה", "quote_out": "✅ הלקוח אישר", "order": "✅ הגיע",
            "delivery": "✅ סופק", "installation": "✅ הותקן"}.get(f["kind"], "✅ בוצע")
    items = [MenuItem(done, "fin_set", {"fin_id": fid, "status": "done"}),
             MenuItem("🚫 לא רלוונטי", "fin_set", {"fin_id": fid, "status": "cancelled"}),
             MenuItem("💬 הצג את השיחה", "show_chat", {"chat_jid": f["chat_jid"]})]
    return "\n".join(_numbered(lines + [""], items)), items


def compare_view(svc: AgentService, pid: int | None, q: str) -> tuple[str, list[MenuItem]]:
    rows = svc.finance.compare(pid, q)
    p = svc.projects.get(pid) if pid else None
    title = "⚖️ *השוואת הצעות" + (f" · {q}" if q else "") + (f" · {p['name']}" if p else "") + "*"
    if len(rows) < 2:
        return title + ("\nיש רק הצעה אחת כרגע." if rows else "\nלא מצאתי הצעות מחיר פתוחות להשוואה."), []
    lines, items = [title, "_מהזולה ליקרה, כולל מע\"מ כשהוא ידוע_"], []
    low = rows[0]["gross"]
    for f in rows[:8]:
        items.append(MenuItem(short(f["counterparty"], 24), "fin_item", {"fin_id": f["id"]}))
        diff = f" (+{round((f['gross'] - low) / low * 100)}%)" if f["gross"] != low else " ⬅️ הזולה"
        lines.append(f"{len(items)}. *{f['counterparty']}* · {money_vat(f['amount'], f['vat'])}{diff}")
        if f["excluded"]:
            lines.append(f"   ✂️ לא כולל: {short(f['excluded'], 80)}")
        elif f["kind"] == "quote_in":
            lines.append("   ✂️ לא צוין מה לא כלול - כדאי לוודא")
    if any(not f["vat"] for f in rows):
        lines.append("⚠️ בחלק מההצעות לא כתוב אם המחיר כולל מע\"מ - ההשוואה לא מדויקת.")
    lines.append("השיבי מספר לפרטים")
    return "\n".join(lines), items


def leads_view(svc: AgentService) -> tuple[str, list[MenuItem]]:
    rows = svc.leads.list()
    if not rows:
        return "🌱 אין פניות פתוחות מלקוחות חדשים.", []
    lines, items = [f"🌱 *פניות מלקוחות חדשים* ({len(rows)})"], []
    for r in rows[:15]:
        items.append(MenuItem(short(r["name"] or "פנייה", 24), "lead", {"lead_id": r["id"]}))
        lines.append(f"{len(items)}. *{r['name']}* · {LEAD_HE[r['status']]} · לפני {fmt_age(now_ts() - r['ts'])}\n"
                     f"   \"{short(r['text'], 70)}\"")
    lines.append("השיבי מספר לפרטים")
    return "\n".join(lines), items


def lead_view(svc: AgentService, lid: int) -> tuple[str, list[MenuItem]]:
    r = svc.leads.get(lid)
    if not r:
        return "הפנייה לא נמצאה.", []
    lines = [f"🌱 *{r['name']}* · {LEAD_HE[r['status']]}", f"🗓️ {fmt_when(r['ts'], svc.tz)}", f"\"{short(r['text'], 300)}\"", ""]
    items = [MenuItem("✍️ נסחי תשובה ראשונה", "lead_draft", {"lead_id": lid, "kind": "first"}),
             MenuItem("📞 נסחי הצעה לשיחת היכרות", "lead_draft", {"lead_id": lid, "kind": "call"}),
             MenuItem("📅 נקבעה פגישה", "lead_set", {"lead_id": lid, "status": "meeting"}),
             MenuItem("📤 נשלחה הצעה", "lead_set", {"lead_id": lid, "status": "proposal"}),
             MenuItem("🎉 נסגר - לפתוח פרויקט", "lead_won", {"lead_id": lid}),
             MenuItem("👋 לא נסגר", "lead_set", {"lead_id": lid, "status": "lost"}),
             MenuItem("💬 הצג את השיחה", "show_chat", {"chat_jid": r["chat_jid"]})]
    return "\n".join(_numbered(lines, items)), items


def review_view(svc: AgentService) -> tuple[str, list[MenuItem]]:
    """Thursday: how the business week went and what is still open - built from the database, not estimated."""
    now = now_ts()
    week_ago = now - 7 * 86400
    db, vis = svc.db, svc.tasks._vis()
    closed = db.scalar(f"SELECT COUNT(1) FROM tasks t WHERE t.closed_at >= ? AND t.status = 'done' AND t.domain = 'business' "
                       f"AND {vis}", (week_ago,), 0)
    counts = svc.tasks.counts(domain=B)
    overdue = svc.tasks.list(due_before=now, domain=B, limit=20)
    local = to_local(now, svc.tz)
    lines = [f"📊 *סקירה עסקית שבועית* · {local:%d/%m}",
             "", f"✅ השבוע נסגרו *{closed}* · 📋 עוד פתוחים *{counts['all_open']}*"
             + (f" (⚠️ *{len(overdue)}* מהם עבר המועד)" if overdue else "")]
    items: list[MenuItem] = []
    projects = svc.projects.list(statuses=("active",))
    if projects:
        lines += ["", "*📁 פרויקטים*"]
        for p in projects[:8]:
            d = svc.projects.card_data(p["id"])
            bits = [f"✏️ {len(d['changes'])} שינויים" if d["changes"] else "",
                    f"❓ {len(d['decisions_pending'])} החלטות" if d["decisions_pending"] else "",
                    f"⏳ {len(d['waiting'])} ממתינים" if d["waiting"] else "",
                    f"⚠️ {len(d['overdue'])} באיחור" if d["overdue"] else ""]
            items.append(MenuItem(short(p["name"], 24), "project_open", {"project_id": p["id"]}))
            lines.append(f"{len(items)}. *{p['name']}* · " + (" · ".join(b for b in bits if b) or "אין פתוחים ✨"))
    fin = svc.finance.totals()
    new_quotes = db.scalar(f"SELECT COUNT(1) FROM finance_items f WHERE f.kind = 'quote_in' AND f.ts >= ? "
                           f"AND {svc.perms.vis('f.chat_jid')}", (week_ago,), 0)
    missing = svc.finance.missing_quotes()
    if fin["collect"] or fin["pay"] or new_quotes or missing:
        lines += ["", "*💰 כספים*",
                  f"לגבות: *{money(fin['collect'])}* · לשלם: *{money(fin['pay'])}*",
                  f"🧾 הצעות שהגיעו השבוע: {new_quotes}" + (f" · ⏳ עוד לא הגיעו: {len(missing)}" if missing else "")]
        items.append(MenuItem("💰 כספים", "show", {"spec": {"view": "finance", "project_id": None}}))
        lines.append(f"{len(items)}. 💰 לכל הכספים")
    new_leads = svc.leads.list(statuses=("new", "contacted", "meeting", "proposal", "won", "lost"), since=week_ago)
    open_leads = [r for r in svc.leads.list() if r["status"] == "new"]
    stale = [r for r in svc.leads.list(statuses=("proposal",)) if now - r["updated_at"] > 5 * 86400]
    if new_leads or open_leads or stale:
        lines += ["", f"*🌱 לידים*: {len(new_leads)} חדשים השבוע"
                  + (f" · {len(open_leads)} בלי מענה" if open_leads else "")
                  + (f" · {len(stale)} הצעות בלי תשובה מעל 5 ימים" if stale else "")]
        items.append(MenuItem("🌱 לידים", "show", {"spec": {"view": "leads"}}))
        lines.append(f"{len(items)}. 🌱 לפניות")
    nxt = overdue[:3] + [t for t in svc.tasks.list(due_before=now + 7 * 86400, domain=B, limit=10) if t not in overdue][:3]
    if nxt:
        lines += ["", "*➡️ לשבוע הבא*"]
        for t in nxt[:4]:
            items.append(MenuItem(short(t.title, 24), "task", {"task_id": t.id}, ver=t.updated_at))
            lines.append(f"{len(items)}. {label(t, 60)}" + (f" · {due_bit(t, svc.tz)}" if t.due_at else ""))
    lines += ["", "השיבי מספר לפרטים · סוף שבוע נעים 🌿"]
    return "\n".join(lines), items


def week_plan_lines(svc: AgentService, items: list[MenuItem]) -> list[str]:
    """The week ahead: meetings, deadlines, money and deliveries, and one next step per project."""
    day0 = start_of_local_day(svc.tz)
    end = day0 + 7 * 86400
    lines: list[str] = []
    meets = [m for m in svc.meetings.upcoming(ahead=end - now_ts(), behind=0)]
    if meets:
        lines += ["", f"*📅 פגישות ({len(meets)})*"]
        for m in meets[:6]:
            lt = to_local(m["start"], svc.tz)
            lines.append(f"• {HEB_WEEKDAYS[heb_weekday_index(lt)]} {lt:%H:%M} {short(m['title'], 40)}")
    shown = {i.args.get("task_id") for i in items}  # the weekly digest already listed some of them above
    due = [t for t in svc.tasks.list(due_before=end, domain=B, limit=20) if t.id not in shown]
    if due:
        lines += ["", f"*⏰ דדליינים ובאיחור ({len(due)})*"]
        for t in due[:6]:
            items.append(MenuItem(short(t.title, 24), "task", {"task_id": t.id}, ver=t.updated_at))
            lines.append(f"{len(items)}. {label(t, 55)} · {due_bit(t, svc.tz)}")
    money_rows = [f for f in svc.finance.items(kinds=("payment_due", "delivery", "installation", "order"))
                  if f["due_at"] and f["due_at"] < end]
    if money_rows:
        lines += ["", "*💳 תשלומים ואספקות*"]
        for f in money_rows[:6]:
            items.append(MenuItem(short(f["counterparty"], 24), "fin_item", {"fin_id": f["id"]}))
            lines.append(f"{len(items)}. {KIND_ICON[f['kind']]} {f['counterparty']} · {fmt_due(f['due_at'], svc.tz)}"
                         + (f" · {money(f['amount'])}" if f["amount"] else ""))
    from .project_views import _next_step

    steps = []
    for p in svc.projects.list(statuses=("active",))[:8]:
        d = svc.projects.card_data(p["id"])
        clarify = [c for c in d["changes"] if c["status"] == "needs_clarification" or c["contradicts_id"]]
        pending = [c for c in d["changes"] if c["status"] == "requested" and not c["contradicts_id"]]
        s = _next_step(d, clarify, pending)
        if s:
            steps.append((p, s))
    if steps:
        lines += ["", "*📁 הצעד הבא בכל פרויקט*"]
        for p, s in steps:
            items.append(MenuItem(short(p["name"], 24), "project_open", {"project_id": p["id"]}))
            lines.append(f"{len(items)}. *{p['name']}*: {s}")
    personal = svc.tasks.list(domain="personal", due_before=end, limit=10)
    if personal:
        lines += ["", f"*🏠 אישי ({len(personal)})*"] + [f"• {label(t, 50)}" + (f" · {due_bit(t, svc.tz)}" if t.due_at else "") for t in personal[:4]]
    return lines


def week_plan_view(svc: AgentService) -> tuple[str, list[MenuItem]]:
    items: list[MenuItem] = []
    lines = ["🗓️ *תכנון השבוע*", *week_plan_lines(svc, items)]
    if len(lines) == 1:
        lines.append("\nשבוע פנוי - אין פגישות, דדליינים או תשלומים שאני מכירה. ✨")
    else:
        lines.append("\nהשיבי מספר לפרטים")
    return "\n".join(lines), items


def render_view(svc: AgentService, spec: dict) -> tuple[str, list[MenuItem]]:
    v = spec["view"]
    if v == "fin_item":
        return fin_item_view(svc, int(spec["fin_id"]))
    if v == "compare":
        return compare_view(svc, spec.get("project_id"), spec.get("q", ""))
    if v == "leads":
        return leads_view(svc)
    if v == "lead":
        return lead_view(svc, int(spec["lead_id"]))
    if v == "review":
        return review_view(svc)
    return week_plan_view(svc)


# -- commands ---------------------------------------------------------------------------------------
def intent(r: Router, n: str, a: dict, st, res, inb) -> None:
    from .router import Reply

    svc = r.svc
    arg = (a.get("arg") or "").strip()
    if n in ("finance", "finance_quotes"):
        p = None
        if arg:
            rows = svc.projects.find(arg)
            if n == "finance_quotes" and not rows:
                return r.show(st, {"view": "compare", "project_id": None, "q": arg}, res)
            p = r._pick_project(arg, res, then="finance")
            if not p:
                return None
        spec = {"view": "finance", "project_id": p["id"] if p else None}
        if n == "finance_quotes":
            spec["kinds"] = ["quote_in", "quote_out"]
        return r.show(st, spec, res)
    if n == "compare_quotes":
        pid = svc.projects.match_text(arg) if arg else None
        q = arg
        if pid:
            p = svc.projects.get(pid)
            words = set(p["name"].split()) | set(__import__("json").loads(p["keywords"] or "[]"))
            q = " ".join(w for w in arg.split() if w not in words and w.lstrip("בלה") not in words)
        return r.show(st, {"view": "compare", "project_id": pid, "q": q}, res)
    if n == "leads":
        return r.show(st, {"view": "leads"}, res)
    if n == "review":
        return r.show(st, {"view": "review"}, res)
    if n == "week_plan":
        return r.show(st, {"view": "week_plan"}, res)
    if n == "review_toggle":
        svc.settings.set("review_enabled", bool(a.get("on")))
        return res.replies.append(Reply("📊 הסקירה העסקית של יום חמישי " + ("פעילה." if a.get("on") else "כובתה.")))
    return None


def action(r: Router, act: str, a: dict, st, res) -> None:
    from .router import Reply

    svc = r.svc
    if act == "fin_item":
        return r.show(st, {"view": "fin_item", "fin_id": a["fin_id"]}, res)
    if act == "fin_set":
        f = svc.finance.get(a["fin_id"])
        if not f:
            return res.replies.append(Reply("הפריט לא נמצא."))
        svc.finance.set_status(f["id"], a["status"])
        svc.audit.log("owner", "finance.status", f"{f['id']}:{a['status']}")
        return res.replies.append(Reply("✅ עודכן." if a["status"] == "done" else "👍 סומן כלא רלוונטי."))
    if act == "lead":
        return r.show(st, {"view": "lead", "lead_id": a["lead_id"]}, res)
    lead = svc.leads.get(a["lead_id"])
    if not lead:
        return res.replies.append(Reply("הפנייה לא נמצאה."))
    if act == "lead_set":
        svc.leads.set_status(lead["id"], a["status"])
        return res.replies.append(Reply(f"🌱 {lead['name']}: *{LEAD_HE[a['status']]}*"))
    if act == "lead_won":
        pid = svc.leads.won(lead["id"])
        svc.audit.log("owner", "lead.won", str(lead["id"]))
        res.replies.append(Reply(f"🎉 מזל טוב! פתחתי פרויקט ושייכתי אליו את הצ'אט עם {lead['name']}. "
                                 "אפשר לשנות לו שם: *פרויקט חדש* ושם אחר."))
        return r.show(st, {"view": "project", "project_id": pid}, res) if pid else None
    if act == "lead_draft":
        text = first_reply(lead["name"]) if a.get("kind") != "call" else call_offer(lead["name"])
        return r._make_draft(lead["chat_jid"], text, lead["name"], res)
    return None
