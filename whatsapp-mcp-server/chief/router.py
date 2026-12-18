"""Routes every owner message in the assistant chat.

Order of precedence (security-relevant first):
  1. duplicate delivery -> ignored (processed_inbound)
  2. stale commands (sent long ago, delivered after a reconnect) are not
     executed - except the kill switch, which is always safe to run
  3. voice notes are transcribed locally and treated as typed text
  4. a pending PIN prompt consumes digits
  5. "אשר שליחה <code>" -> approvals (code only, never the AI model)
  6. deterministic intents (chief.nlu) and menu navigation
  7. anything else -> the AI agent if enabled, else offline search
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Callable

from . import business_views, digest, meeting_views, personal_views, views
from .channels.base import Inbound
from .conversation import ConvState, MenuItem
from .dates import parse_deadline, parse_when
from .extraction import short
from .hebrew import frm, to
from .memory import KIND_HE
from .nlu import Intent, parse
from .permissions import LABELS_HE
from .readable import clean, label, media_name
from .snd import SndError
from .tasks import HE_TO_STATUS, OPEN_STATUSES, STATUS_HE
from .timeutil import fmt_age, fmt_time, fmt_when, local_now, now_ts, start_of_local_day

if TYPE_CHECKING:  # pragma: no cover
    from .service import AgentService

log = logging.getLogger("chief.router")
PAGE = views.PAGE
CHUNK = 3500
ELEVATION_SECONDS = 15 * 60
# phase 4+ screens live in their own modules; each lists the intents, menu actions and views it handles
EXTENSIONS = (meeting_views, business_views, personal_views)

STATE_CHANGING = {
    "approve", "task_done", "task_dismiss", "task_status", "perm_read", "perm_read_send", "perm_hide", "perm_never",
    "send_to", "edit", "ai_consent", "retention", "memory_forget", "new_task", "remind", "snooze", "select", "yes",
    "digest_time", "digest_toggle", "weekly_toggle", "digest_days", "quiet_hours", "notifications_toggle",
    "snd_connect", "snd_disconnect", "project_new", "project_link", "project_rounds",
}

SND_NO_URL = ("🗂️ כדי לחבר את SND צריך פעם אחת להגדיר את כתובת האפליקציה במחשב:\n"
              "בקובץ `.env` הוסיפי שורה `SND_URL=https://...` (הכתובת שבה את נכנסת ל-SND), "
              "ואז `docker compose up -d`.")


FREE_TEXT_WAITS = ("draft_text", "edit_text", "remind_when")  # the next free text answers the question


@dataclass
class Reply:
    text: str
    items: list[MenuItem] = field(default_factory=list)
    view: dict | None = None
    media: dict | None = None
    kind: str = "reply"
    attachment: dict | None = None  # {"filename", "mime", "data": bytes}


@dataclass
class Result:
    replies: list[Reply] = field(default_factory=list)
    after: list[Callable[[], None]] = field(default_factory=list)


class Router:
    def __init__(self, svc: "AgentService"):
        self.svc = svc

    # =====================================================================================
    def handle(self, inb: Inbound) -> Result:
        svc = self.svc
        res = Result()
        if not svc.conv.mark_processed(inb.id, inb.channel):
            return res
        st = svc.conv.load()
        text = inb.text or ""

        # voice note -> local transcription
        if inb.media_type == "audio":
            text = self._transcribe(inb, res)
            if not text:
                svc.conv.save(st)
                return res
        elif inb.media_type in ("document", "image"):
            self._owner_file(inb, st, res)
            if not text.strip():
                svc.conv.save(st)
                return res

        intent = parse(text, svc.cfg.agent_prefix)
        if inb.interactive_id.startswith("m:"):
            try:
                _, menu_id, n = inb.interactive_id.split(":")
                intent = Intent("select", {"n": int(n), "menu_id": menu_id}, text)
            except ValueError:
                pass
        # secrets (PIN, approval codes) never go into the history that may be shown to the AI model
        secret = intent.name in ("approve", "pin", "elevate") or (
            st.pending_action().get("action") == "pin" and re.fullmatch(r"\d{4,12}", text.strip()))
        svc.conv.add_turn("owner", f"[{intent.name}: הוסתר]" if secret else text, inb.id, intent.name)

        age = now_ts() - (inb.ts or now_ts())
        if age > svc.cfg.command_max_age_min * 60 and intent.name != "kill":
            if intent.name in STATE_CHANGING or intent.name in ("send_file", "draft_reply", "pin"):
                res.replies.append(Reply(
                    f"⏱️ קיבלתי רק עכשיו הודעה ששלחת לפני {fmt_age(age)} ({fmt_time(inb.ts, svc.tz)}):\n"
                    f"\"{short(text, 80)}\"\nלא ביצעתי אותה כי היא ישנה. אם היא עדיין רלוונטית - שלחי שוב."))
                svc.conv.save(st)
                return res

        # PIN entry
        pend = st.pending_action()
        if pend.get("action") == "pin" and (intent.name in ("pin", "select") or re.fullmatch(r"\d{4,12}", text.strip())):
            pin = intent.args.get("pin") or text.strip()
            self._check_pin(st, pin, inb, res)
            svc.conv.save(st)
            return res

        try:
            self.dispatch(intent, st, inb, res)
        except Exception:
            log.exception("handler failed for intent %s", intent.name)
            res.replies.append(Reply("⚠️ משהו השתבש בטיפול בבקשה. נסי שוב או כתבי *תפריט*."))
        svc.conv.save(st)
        return res

    # =====================================================================================
    def dispatch(self, it: Intent, st: ConvState, inb: Inbound, res: Result) -> None:
        svc = self.svc
        a = it.args
        n = it.name
        add = res.replies.append

        # ---- pending free-text answers (draft text, reminder text, ...) ----------------------
        pend = st.pending_action()
        if pend.get("action") in FREE_TEXT_WAITS and n not in ("ask", "cancel"):
            # she moved on to another command: a later question must not become the draft / reminder text
            st.pending, pend = {}, {}
        if pend and n == "ask":
            if pend.get("action") == "draft_text":
                st.pending = {}
                self._make_draft(pend["jid"], it.text, pend.get("name", ""), res, task_id=pend.get("task_id"))
                return
            if pend.get("action") == "edit_text":
                st.pending = {}
                self._edit_draft(it.text, res)
                return
            if pend.get("action") == "remind_when":
                w = parse_when(it.text, local_now(svc.tz))
                if w:
                    st.pending = {}
                    self._add_reminder(pend["text"], int(w.dt.timestamp()), res, task_id=pend.get("task_id"))
                    return

        if n == "menu":
            st.menu_stack = []
            return self.show(st, {"view": "dashboard"}, res)
        if n == "help":
            return self.show(st, {"view": "help"}, res)
        if n == "kill":
            return self._kill(st, res)
        if n == "approve":
            return self._approve(a["code"], res)
        if n == "cancel":
            d = svc.approvals.cancel()
            if d:
                add(Reply(f"❌ הטיוטה {to(d.recipient_name)} בוטלה. שום דבר לא נשלח."))
            elif st.pending_action():
                st.pending = {}
                add(Reply("בוטל."))
            else:
                add(Reply("אין כרגע טיוטה או פעולה שממתינה."))
            return
        if n == "edit":
            if not svc.approvals.pending():
                return add(Reply("אין טיוטה פתוחה לעריכה."))
            if a.get("arg"):
                return self._edit_draft(a["arg"], res)
            st.pending = {"action": "edit_text", "expires": now_ts() + 600}
            return add(Reply("✏️ כתבי את הנוסח החדש:"))
        if n == "select":
            return self._select(a["n"], a.get("menu_id"), st, inb, res)
        if n == "multi_select":
            return self._multi_select(a["ns"], st, res, a.get("policy"))
        if n == "catchup":
            return self.show(st, {"view": "catchup", "sync": True}, res)
        if n == "back":
            return self._back(st, res)
        if n == "more":
            spec = dict(st.last_list or {})
            if not spec:
                return add(Reply("אין רשימה להמשיך. כתבי *תפריט*."))
            step = views.PERM_PAGE if spec.get("view") in ("permissions", "new_chats") else PAGE
            spec["offset"] = int(spec.get("offset", 0)) + step
            return self.show(st, spec, res)
        if n == "details":
            if st.continuation:
                return self._continue(st, res)
            if st.focus_type == "task" and st.focus_id:
                return self.show(st, {"view": "task", "task_id": int(st.focus_id)}, res)
            return self._ask("תפרט יותר על התשובה הקודמת", st, res)
        if n == "continue":
            if st.continuation:
                return self._continue(st, res)
            return self._ask("תמשיך", st, res)
        if n == "yes":
            return self._confirm(st, res, True)
        if n == "no":
            return self._confirm(st, res, False)

        # ---- views ---------------------------------------------------------------------------
        simple_views = {"events": "events", "invoices": "invoices", "digest_today": "digest", "weekly": "weekly", "quotes": "quotes", "commitments": "commitments",
                        "client_wait": "client_wait", "personal": "personal", "business": "business", "deadlines": "deadlines", "groups": "groups", "settings": "settings",
                        "permissions": "permissions", "what_read": "what_read", "usage": "usage", "status": "status",
                        "memory_show": "memory", "audit": "audit", "activity": "activity"}
        if n in simple_views:
            return self.show(st, {"view": simple_views[n]}, res)
        if n == "waiting":
            return self.show(st, {"view": "waiting", "days": a.get("days")}, res)
        if n == "chat_domain":
            return self._chat_domain(a.get("arg", ""), a.get("arg2", ""), res)
        if n == "tasks":
            return self.show(st, {"view": "tasks", "urgent": a.get("urgent"), "week": a.get("week"),
                                  "today": a.get("today")}, res)
        if n == "documents":
            spec = {"view": "documents"}
            if a.get("arg"):
                c = self._one_chat(a["arg"], res)
                if not c:
                    return
                spec["chat_jid"] = c["jid"]
            return self.show(st, spec, res)
        if n == "show_chat":
            jid = None
            if a.get("arg"):
                c = self._one_chat(a["arg"], res)
                if not c:
                    return
                jid = c["jid"]
            else:
                jid = st.focus_chat or None
            if not jid:
                return add(Reply("איזו שיחה? כתבי למשל: *הציגי שיחה עם נועה*"))
            return self.show(st, {"view": "chat", "chat_jid": jid}, res)
        if n == "summarize_chat":
            c = self._one_chat(a["arg"], res)
            if c:
                self._summarize(c["jid"], st, res)
            return
        if n == "search":
            return self.show(st, {"view": "search", "q": a["arg"]}, res)
        if n == "send_file":
            return self._send_file(a["arg"], st, res)

        # ---- tasks ---------------------------------------------------------------------------
        if n in ("task_done", "task_dismiss", "task_status"):
            t = self._target_task(a, st, res)
            if not t:
                return
            status = {"task_done": "done", "task_dismiss": "dismissed"}.get(n) or HE_TO_STATUS.get(a.get("status_he", ""), "open")
            return self._set_task_status(t.id, status, None, res, st)
        if n == "new_task":
            title = a["arg"]
            due = parse_deadline(title, local_now(svc.tz)) or self._explicit_due(title)
            tid, _ = svc.tasks.create(title, "task", origin="manual", confidence=1.0,
                                      due_at=int(due.dt.timestamp()) if due else None, due_text=due.text if due else "",
                                      chat_jid=st.focus_chat if st.focus_type == "chat" else "")
            st.set_focus("task", tid, short(title, 40))
            return add(Reply(f"✅ נוספה משימה #{tid}: *{title}*" + (f"\n📅 יעד: {fmt_when(int(due.dt.timestamp()), svc.tz)}" if due else "")))
        if n == "new_invoice":
            return self._new_invoice(a["arg"], st, res)
        if n == "new_event":
            return self._new_event(a["arg"], st, res)
        if n == "remind":
            return self._remind(a.get("arg", ""), st, res)
        if n == "snooze":
            t = self._target_task({"n": None}, st, res, quiet=True)
            w = parse_when(a.get("arg", ""), local_now(svc.tz))
            if not t:
                if w:
                    return add(Reply("על מה לדחות? בחרי קודם פריט מהרשימה."))
                return self._ask(it.text, st, res)
            if not w:
                return add(Reply("לאיזה מועד לדחות? למשל: *דחי למחר* / *בעוד שעה*"))
            return self._snooze(t.id, int(w.dt.timestamp()), res)

        # ---- drafting --------------------------------------------------------------------------
        if n == "send_to":
            c = self._one_chat(a["name"], res, need_send=True)
            if c:
                self._make_draft(c["jid"], a["text"], c["name"], res)
            return
        if n == "draft_reply":
            return self._draft_reply(a.get("arg", ""), st, res)

        # ---- settings --------------------------------------------------------------------------
        if n in ("digest_time", "digest_toggle", "weekly_toggle", "digest_days", "quiet_hours", "short_mode",
                 "notifications_toggle", "retention"):
            return self._settings(n, a, st, res)
        if n == "ai_consent":
            if not a["on"]:
                svc.settings.set("ai_consent", False)
                svc.audit.log("owner", "consent.ai_off")
                return add(Reply("🧠 ה-AI החיצוני כובה. מעכשיו שום מידע לא נשלח לספק חיצוני; אני ממשיך לעבוד מקומית."))
            return self._require_pin(st, res, {"op": "ai_on"},
                                     "🧠 *הפעלת AI חיצוני (Claude של Anthropic)*\n"
                                     "כשה-AI פעיל, קטעים רלוונטיים מהודעות בצ'אטים המורשים בלבד (לא מוסתרים) נשלחים ל-Anthropic "
                                     "כדי לענות על שאלות, לסכם ולנסח טיוטות. קודי אישור וסודות לעולם לא נשלחים.\n"
                                     f"תקציב: עד ${svc.cfg.llm_daily_budget_usd:g} ליום / ${svc.cfg.llm_monthly_budget_usd:g} לחודש.")

        if n in ("snd_connect", "snd_disconnect", "snd_status", "snd_view"):
            return self._snd_command(n, a, st, res)
        if n in ("projects", "project_new", "project_card", "project_link", "project_rounds", "autocad", "changes",
                 "decisions"):
            return self._project_command(n, a, st, res, inb)

        for ext in EXTENSIONS:
            if n in ext.INTENTS:
                return ext.intent(self, n, dict(a, _text=it.text), st, res, inb)

        # ---- permissions -----------------------------------------------------------------------
        if n in ("perm_read", "perm_read_send", "perm_hide", "perm_never"):
            policy = {"perm_read": "read_only", "perm_read_send": "read_send", "perm_hide": "hidden",
                      "perm_never": "never_store"}[n]
            rows = svc.perms.find_chats(a["name"])
            if not rows:
                return add(Reply(f"לא מצאתי צ'אט בשם \"{a['name']}\". כתבי *הרשאות* לרשימה."))
            if len(rows) > 1:
                items = [MenuItem(short(r.name, 24), "perm_set", {"jid": r.jid, "policy": policy}) for r in rows[:8]]
                text = "למי התכוונת?\n" + "\n".join(f"{i}. {r.name} ({LABELS_HE[r.policy]})" for i, r in enumerate(rows[:8], 1))
                return add(Reply(text, items))
            return self._perm_set(rows[0].jid, policy, st, res)

        # ---- memory ---------------------------------------------------------------------------
        if n == "memory_remember":
            svc.memory.add("preference", a["arg"], source="owner")
            return add(Reply(f"🧠 רשמתי: {a['arg']}"))
        if n == "memory_forget":
            cnt = svc.memory.forget(a.get("arg", ""))
            return add(Reply(f"🗑️ נמחקו {cnt} פריטי זיכרון."))
        if n in ("elevate", "pin"):
            if n == "pin" and not st.pending_action():
                return self._check_pin(st, a["pin"], inb, res)
            return self._require_pin(st, res, {"op": "elevate"}, "🔐 הזדהות")

        # ---- free text -------------------------------------------------------------------------
        return self._ask(it.text, st, res)

    # =====================================================================================
    # views
    def show(self, st: ConvState, spec: dict, res: Result) -> None:
        r = self.render(spec, st)
        if r is None:
            return
        k = _key(spec)
        if not st.menu_stack or st.menu_stack[-1] != k:
            st.menu_stack.append(k)
        st.menu_stack = st.menu_stack[-10:]
        if spec.get("view") in ("waiting", "tasks", "commitments", "quotes", "client_wait", "personal", "business", "deadlines", "invoices", "permissions",
                                "new_chats", "search", "documents", "events"):
            st.last_list = spec
        res.replies.append(r)

    def render(self, spec: dict, st: ConvState) -> Reply | None:
        svc = self.svc
        v = spec.get("view")
        off = int(spec.get("offset") or 0)
        if v == "dashboard":
            text, items = views.dashboard(svc)
            return Reply(text, items, spec, kind="dashboard")
        if v == "help":
            return Reply(views.help_text(), view=spec)
        if v == "digest":
            text, items = digest.daily(svc)
            return Reply(text, items, spec, kind="digest")
        if v == "weekly":
            text, items = digest.weekly(svc)
            return Reply(text, items, spec, kind="digest")
        if v == "snd":
            text, items = views.snd_view(svc)
            return Reply(text, items, spec, kind="snd")
        if v in ("projects", "project", "changes", "change", "autocad", "decisions", "finance"):
            from . import project_views as pv

            if v == "projects":
                text, items = pv.project_list(svc)
            elif v == "project":
                text, items = pv.project_card(svc, int(spec["project_id"]))
            elif v == "changes":
                text, items = pv.changes_view(svc, spec.get("project_id"))
            elif v == "change":
                text, items = pv.change_detail(svc, int(spec["change_id"]))
            elif v == "autocad":
                text, items = pv.autocad_view(svc, int(spec["project_id"]))
            elif v == "decisions":
                text, items = pv.decisions_view(svc, spec.get("project_id"), spec.get("q", ""))
            else:
                text, items = pv.finance_view(svc, spec.get("project_id"), spec.get("kinds"))
            return Reply(text, items, spec, kind=v)
        for ext in EXTENSIONS:
            if v in ext.VIEWS:
                text, items = ext.render_view(svc, spec)
                return Reply(text, items, spec, kind=v)
        if v in ("waiting", "tasks", "commitments", "quotes", "client_wait", "personal", "business", "deadlines", "invoices"):
            kw: dict = {}
            title = ""
            if v == "waiting":
                kw["kinds"] = ("followup", "quote")
                days = spec.get("days")
                if days:
                    kw["waiting_longer_than"] = int(days) * 86400
                title = "⏳ *מחכים לך" + (f" יותר מ-{fmt_age(int(days) * 86400)}" if days else "") + "*"
            elif v == "tasks":
                kw["kinds"] = ("task", "commitment", "followup", "quote", "invoice")
                title = "✅ *משימות*"
                if spec.get("urgent"):
                    kw["min_priority"] = "high"
                    title = "🔥 *משימות דחופות*"
                if spec.get("week"):
                    kw["due_before"] = now_ts() + 7 * 86400
                    title = "📅 *משימות השבוע*"
                if spec.get("today"):
                    kw["due_before"] = start_of_local_day(svc.tz) + 86400
                    title = "📅 *משימות להיום*"
                if spec.get("project_id"):
                    kw["project_id"] = int(spec["project_id"])
                    kw["kinds"] = None
                    p = svc.projects.get(kw["project_id"])
                    title = f"✅ *משימות · {p['name'] if p else 'פרויקט'}*"
            elif v == "commitments":
                kw["kinds"] = ("commitment",)
                title = "🤝 *הבטחות שלך*"
            elif v == "quotes":
                kw["kinds"] = ("quote",)
                title = "💰 *הצעות מחיר*"
            elif v == "client_wait":
                kw["kinds"] = ("client_wait",)
                title = "⏳ *ממתינה לאחרים* (ספקים, קבלנים, לקוחות)"
            elif v == "personal":
                kw["domain"] = "personal"
                title = "🏠 *אישי*"
            elif v == "business":
                kw["domain"] = "business"
                title = "💼 *עסקי*"
            elif v == "deadlines":
                kw["due_before"] = now_ts() + 14 * 86400
                title = "📅 *דדליינים (14 יום)*"
            elif v == "invoices":
                kw["kinds"] = ("invoice",)
                title = "🧾 *חשבוניות להוצאה*"
            all_t = svc.tasks.list(limit=500, **kw)
            page = all_t[off:off + PAGE]
            text, items = views.task_list(svc, title, page, total=len(all_t), offset=off)
            if v == "deadlines":
                rem = svc.reminders.upcoming(5)
                if rem:
                    text += "\n\n⏰ *תזכורות קרובות*\n" + "\n".join(f"• {fmt_when(r['due_at'], svc.tz)} - {short(r['text'], 50)}" for r in rem)
            if v == "waiting" and not all_t:
                text = title + "\nאף אחד לא מחכה לך כרגע 🎉"
            if v == "client_wait" and not all_t:
                text = title + "\nאת לא מחכה לאף אחד כרגע 🎉"
            if v == "personal" and not all_t:
                text = (title + "\nאין משימות אישיות פתוחות.\n_צ'אט אישי (גן, משפחה) אפשר לסמן כך: "
                        "*סמני את גן שקד כאישי*_")
            if v == "personal" and getattr(svc, "personal", None):
                life, shop = len(svc.personal.items()), len(svc.personal.shop_list())
                if life or shop:
                    text += (f"\n\n🎒 גן, תורים, חבילות וימי הולדת: *{life}* · כתבי *בית ומשפחה*"
                             f"\n🛒 ברשימת הקניות: *{shop}* · כתבי *רשימת קניות*")
            if v == "invoices":
                if not all_t:
                    text = title + "\nאין חשבוניות שמחכות להוצאה 🎉"
                text += "\n_אני מזהה בקשות לחשבונית בצ'אטים המורשים. להוספה ידנית: *חשבונית לדניאל 1200 ₪ על עיצוב אתר*_"
            return Reply(text, items, spec)
        if v == "agenda":
            text, items = views.agenda_view(svc)
            return Reply(text, items, spec)
        if v == "events":
            text, items = views.events_view(svc, offset=off, page=PAGE)
            return Reply(text, items, spec)
        if v == "event":
            e = svc.calendar.get(int(spec["event_id"]))
            if not e:
                return Reply("האירוע כבר לא קיים (ייתכן שהצ'אט הוסתר).")
            text, items = views.event_detail(svc, e)
            return Reply(text, items, spec)
        if v == "task":
            t = svc.tasks.get(int(spec["task_id"]))
            if not t:
                return Reply("הפריט כבר לא קיים (ייתכן שנמחק או שהצ'אט הוסתר).")
            st.set_focus("task", t.id, short(t.title, 40), t.chat_jid)
            text, items = views.task_detail(svc, t)
            return Reply(text, items, spec)
        if v == "chat":
            if not svc.perms.is_readable(spec["chat_jid"]):
                return Reply("הצ'אט הזה לא זמין לי (מוסתר או לא נשמר).")
            st.set_focus("chat", spec["chat_jid"], svc.store.chat_name(spec["chat_jid"]), spec["chat_jid"])
            text, items = views.chat_view(svc, spec["chat_jid"])
            return Reply(text, items, spec)
        if v == "documents":
            text, items = views.documents_view(svc, chat_jid=spec.get("chat_jid"), query=spec.get("query"))
            return Reply(text, items, spec)
        if v == "settings":
            text, items = views.settings_view(svc)
            return Reply(text, items, spec)
        if v in ("permissions", "new_chats"):
            text, items = views.permissions_view(svc, only_new=(v == "new_chats"), offset=off)
            return Reply(text, items, spec)
        if v == "perm_chat":
            text, items = views.perm_chat_view(svc, spec["jid"])
            return Reply(text, items, spec)
        if v == "catchup":
            sync = None
            if spec.get("sync"):
                try:
                    sync = svc.provider.sync_directory()
                except Exception as e:  # noqa: BLE001
                    sync = {"success": False, "message": str(e)}
                svc.audit.log("owner", "directory.sync", "", {k: sync.get(k) for k in ("success", "groups", "contacts")})
            text, items = views.catchup_view(svc, sync)
            return Reply(text, items, {"view": "catchup"})
        if v == "drafts":
            d = svc.approvals.pending()
            if not d:
                return Reply("✍️ אין טיוטה שממתינה לאישור.\nכדי לנסח: *נסחי תשובה לנועה* או *שלחי לנועה: טקסט*", view=spec)
            text = (f"✍️ *טיוטה ממתינה {to(d.recipient_name)}*\n\n{d.text}\n\n"
                    f"⏳ בתוקף עד {fmt_time(d.expires_at, svc.tz)}\nהקוד נשלח בהודעה שבה הוצגה הטיוטה.")
            return Reply(text + "\n1. 🔁 קוד חדש\n2. ❌ בטל", [MenuItem("קוד חדש", "draft_reissue", {}),
                                                            MenuItem("בטל", "draft_cancel", {})], spec)
        if v == "search_help":
            return Reply("🔎 *חיפוש ושאלות*\nכתוב שאלה חופשית או *חפשי* + מילים. למשל:\n"
                         "• מה נועה אמרה על הלוגו?\n• חפש חשבונית\n• מה סוכם בפגישה עם דניאל?\n"
                         "• מסמכים מנועה", view=spec)
        if v == "search":
            return self._search_reply(spec["q"], spec)
        if v == "groups":
            return self._groups(spec)
        if v == "what_read":
            return self._what_read(spec)
        if v == "usage":
            today, month = svc.llm.spend()
            calls = svc.db.scalar("SELECT COUNT(1) FROM llm_usage WHERE ts >= ?", (start_of_local_day(svc.tz),), 0)
            ok, why = svc.llm.status()
            return Reply(f"💰 *עלויות AI*\nהיום: ${today:.3f} ({calls} קריאות) · 30 יום: ${month:.2f}\n"
                         f"תקציב: ${svc.cfg.llm_daily_budget_usd:g} ליום / ${svc.cfg.llm_monthly_budget_usd:g} לחודש\n"
                         f"מצב: {'פעיל' if ok else 'כבוי (' + why + ')'}", view=spec)
        if v == "status":
            s = svc.connection_status()
            lines = ["📡 *סטטוס*", views.connection_line(svc),
                     f"ערוץ: {svc.channel.name} · ספק נתונים: {svc.provider.name}",
                     f"הצפנת סשן: {'כן' if s.get('session_encrypted') else 'לא ידוע/לא'} · חשבון: {s.get('account_role', '?')}",
                     f"תמלול מקומי: {'זמין' if svc.transcriber.available() else 'לא מותקן'} · OCR: {'זמין' if svc.media.ocr_available() else 'לא זמין'}"]
            return Reply("\n".join(lines), view=spec)
        if v == "memory":
            rows = svc.memory.list()
            if not rows:
                return Reply("🧠 אין לי זיכרונות שמורים. כתבי *תזכרי ש...* כדי להוסיף.", view=spec)
            lines = ["🧠 *מה אני זוכר*"] + [f"#{r['id']} [{KIND_HE[r['kind']]}] {r['text']}" for r in rows[:20]]
            lines.append("למחיקה: *שכח <מספר או מילה>* · *שכח הכל*")
            return Reply("\n".join(lines), view=spec)
        if v == "audit":
            rows = svc.audit.recent(12)
            lines = ["🧾 *יומן ביקורת (אחרונים)*"] + [
                f"{fmt_when(r['ts'], svc.tz)} · {r['action']} · {r['target'] or ''}{'' if r['ok'] else ' ❌'}" for r in rows]
            return Reply("\n".join(lines), view=spec)
        if v == "activity":
            act = svc.store.activity(since=start_of_local_day(svc.tz), limit=10)
            if not act:
                return Reply("💬 אין פעילות היום בצ'אטים המורשים.", view=spec)
            return Reply("💬 *פעילות היום*\n" + "\n".join(
                f"• {x['name']} - {x['messages']} הודעות" + (f" (הוזכרת {x['mentions']})" if x["mentions"] else "")
                for x in act), view=spec)
        return Reply("לא מכיר את המסך הזה. כתבי *תפריט*.")

    def _back(self, st: ConvState, res: Result) -> None:
        if st.menu_stack:
            st.menu_stack.pop()
        spec = _unkey(st.menu_stack[-1]) if st.menu_stack else {"view": "dashboard"}
        r = self.render(spec, st)
        if r:
            res.replies.append(r)

    # =====================================================================================
    # menu selection
    def _select(self, n: int, menu_id: str | None, st: ConvState, inb: Inbound, res: Result) -> None:
        svc = self.svc
        menu = None
        if menu_id:
            menu = svc.conv.menu(menu_id)
        elif inb.quoted_id:
            menu = svc.conv.menu_by_message(inb.quoted_id)
        if menu is None:
            menu = svc.conv.latest_menu()
        if n == 0:
            return self._back(st, res)
        if menu is None:
            res.replies.append(Reply("אין תפריט פתוח. כתבי *תפריט*."))
            return
        if menu.expired:
            res.replies.append(Reply("⌛ התפריט הזה כבר לא עדכני. הנה המצב הנוכחי:"))
            return self.show(st, {"view": "dashboard"}, res)
        item = menu.item(n)
        if item is None:
            res.replies.append(Reply(f"אין אפשרות {n} בתפריט האחרון. בחרי 1-{len(menu.items)} או כתבי *תפריט*."))
            return
        self.run_item(item, st, res)

    def _new_invoice(self, arg: str, st: ConvState, res: Result) -> None:
        from . import invoices as inv

        svc = self.svc
        details = inv.parse_details(arg, request=True)
        # "לדניאל 1200 ₪ על עיצוב" -> the name is the text before the first digit / "על" / "עבור"
        name = re.split(r"\s+(?:על|עבור|בגין|-)\s+|\s*₪|\s+\d", arg, maxsplit=1)[0].strip(" ,:-")
        chat = None
        rows = [r for r in svc.perms.find_chats(name, limit=3) if svc.perms.is_readable(r.jid)] if name else []
        if len(rows) == 1:
            chat = rows[0]
        who = chat.name if chat else name or "לקוח"
        title = f"להוציא חשבונית {to(who)}" + (f" - {details['amount']}" if details.get("amount") else "")
        tid, _ = svc.tasks.create(title, "invoice", origin="manual", confidence=1.0, person_name=who,
                                  chat_jid=chat.jid if chat else "", chat_name=chat.name if chat else "",
                                  quote=arg, details=details)
        st.set_focus("task", tid, short(title, 40), chat.jid if chat else "")
        lines = [f"🧾 נוספה חשבונית להוצאה: *{who}*"] + inv.details_lines(details)
        lines.append("אזכיר בסיכום היומי עד שתסמני *הוצאתי*. (*סמני כבוצע*)")
        res.replies.append(Reply("\n".join(lines)))

    def _new_event(self, arg: str, st: ConvState, res: Result) -> None:
        """"תכניס ללו\"ז פגישה עם דניאל מחר ב-10" - a manual calendar item (time must be explicit)."""
        from .calendar_events import DEFAULT_MINUTES

        svc = self.svc
        w = parse_when(arg, local_now(svc.tz), default_hour=9)
        if not w:
            return res.replies.append(Reply("מתי? כתבי עם יום ושעה, למשל: *תכניסי ללו\"ז פגישה עם דניאל מחר ב-10*"))
        title = arg.replace(w.text, " ") if w.text and w.text != "time" else arg
        title = re.sub(r"(?:^|\s)(?:ב-?|בשעה\s*)\d{1,2}(?::\d{2})?(?=\s|$)", " ", title)
        title = re.sub(r"\s+", " ", title).strip(" ,.-:") or "אירוע"
        chat = None
        m = re.search(r"עם\s+(\S+(?:\s+\S+)?)", title)
        if m:
            rows = [r for r in svc.perms.find_chats(m.group(1).split()[0], limit=3) if svc.perms.is_readable(r.jid)]
            if len(rows) == 1:
                chat = rows[0]
        start = int(w.dt.timestamp())
        eid, _ = svc.calendar.suggest(title, start, all_day=not w.has_time, origin="manual", quote="",
                                      chat_jid=chat.jid if chat else "", chat_name=chat.name if chat else "",
                                      person_name=chat.name if chat else "",
                                      end_ts=start + (86400 if not w.has_time else DEFAULT_MINUTES * 60))
        res.replies.append(Reply("📆 נוסף לרשימת האירועים:"))
        self.show(st, {"view": "event", "event_id": eid}, res)

    def _event_action(self, act: str, event_id: int, res: Result) -> None:
        svc = self.svc
        e = svc.calendar.get(event_id)
        if not e:
            return res.replies.append(Reply("האירוע כבר לא קיים."))
        if act == "event_google":
            acct = " (בחשבון הגוגל שהוגדר)" if svc.calendar.google_account else ""
            return res.replies.append(Reply(
                f"🟦 *יומן גוגל*{acct}\nלוחצים על הקישור, בודקים את הפרטים ולוחצים *שמירה*:\n{svc.calendar.google_link(e)}\n\n"
                "אחרי השמירה: *אירועים* ← האירוע ← ✅ כדי שלא אזכיר שוב."))
        if act == "event_ics":
            data = svc.calendar.ics(e).encode("utf-8")
            return res.replies.append(Reply(
                "🍎 *יומן אפל* - פותחים את הקובץ המצורף ← *הוסף ללוח השנה*.",
                attachment={"filename": svc.calendar.ics_filename(e), "mime": "text/calendar", "data": data}))
        status = "added" if act == "event_added" else "dismissed"
        svc.calendar.set_status(event_id, status)
        msg = (f"✅ \"{short(e['title'], 50)}\" מסומן כנמצא בלו\"ז." if status == "added"
               else f"🗑 \"{short(e['title'], 50)}\" הוסר מהרשימה.")
        res.replies.append(Reply(msg))

    def _multi_select(self, ns: list[int], st: ConvState, res: Result, policy: str | None = None) -> None:
        svc = self.svc
        menu = svc.conv.latest_menu()
        if menu is None or menu.expired:
            return res.replies.append(Reply("⌛ אין רשימה פתוחה. כתבי *הרשאות* או *יישור קו*."))
        items = [menu.item(n) for n in ns]
        if any(i is None for i in items):
            bad = [n for n, i in zip(ns, items) if i is None]
            return res.replies.append(Reply(f"אין אפשרות {', '.join(map(str, bad))} ברשימה האחרונה."))
        if not all(i.action == "perm_chat" for i in items):
            return res.replies.append(Reply("בחירה של כמה מספרים יחד עובדת ברשימת ההרשאות. כאן בחרי מספר אחד."))
        jids = [i.args["jid"] for i in items]
        names = [i.label for i in items]
        if policy is None:
            opts = [("👁 קריאה בלבד", "read_only"), ("✉️ קריאה ושליחה (שליחה תמיד רק אחרי אישור קוד)", "read_send")]
            text = (f"מה לאשר ל-{len(jids)} הצ'אטים שבחרת?\n" + "\n".join(f"• {x}" for x in names) + "\n\n" +
                    "\n".join(f"{i}. {label}" for i, (label, _) in enumerate(opts, 1)))
            return res.replies.append(Reply(text, [MenuItem(label, "perm_bulk_choose",
                                                            {"jids": jids, "names": names, "policy": p})
                                                   for label, p in opts], kind="perm_bulk"))
        return self._perm_bulk(jids, names, policy, st, res)

    def _perm_bulk(self, jids: list[str], names: list[str], policy: str, st: ConvState, res: Result) -> None:
        svc = self.svc
        then = {"op": "perm_bulk", "jids": jids, "policy": policy}
        if not any(svc.perms.is_widening(j, policy) for j in jids):
            return self._do_elevated(then, st, res)
        extra = ("\nקריאה ושליחה מאפשרת לי *להכין* הודעות אליהם. שום הודעה לא נשלחת בלי שתאשרי אותה עם קוד."
                 if policy == "read_send" else "")
        return self._require_pin(st, res, then, f"🔐 אישור *{LABELS_HE[policy]}* ל:\n" +
                                 "\n".join(f"• {x}" for x in names) + extra)

    def run_item(self, item: MenuItem, st: ConvState, res: Result) -> None:
        svc = self.svc
        a = item.args
        act = item.action
        if act == "view":
            return self.show(st, dict(a), res)  # a view with its arguments (e.g. the project picked from a menu)
        if act == "task":
            return self.show(st, {"view": "task", "task_id": a["task_id"]}, res)
        if act in ("task_done", "task_dismiss", "task_status"):
            status = {"task_done": "done", "task_dismiss": "dismissed"}.get(act) or a.get("status", "in_progress")
            return self._set_task_status(a["task_id"], status, item.ver, res, st)
        if act == "task_remind":
            t = svc.tasks.get(a["task_id"])
            if not t or not t.is_open:
                return res.replies.append(Reply("הפריט כבר סגור - אין צורך בתזכורת."))
            w = parse_when(a["when"], local_now(svc.tz))
            return self._snooze(t.id, int(w.dt.timestamp()), res) if w else None
        if act == "task_draft":
            t = svc.tasks.get(a["task_id"])
            if t and t.chat_jid:
                st.set_focus("task", t.id, short(t.title, 40), t.chat_jid)
                return self._draft_reply("", st, res)
            return res.replies.append(Reply("אין צ'אט מקושר לפריט הזה."))
        if act == "task_followup":
            t = svc.tasks.get(a["task_id"])
            if not t or not t.chat_jid:
                return res.replies.append(Reply("אין צ'אט מקושר לפריט הזה."))
            if not t.is_open:
                return res.replies.append(Reply("הפריט כבר סגור - אין צורך בתזכורת."))
            st.set_focus("task", t.id, short(t.title, 40), t.chat_jid)
            from .style import learn

            mine = learn(svc.db, svc.perms, exclude=svc._own_ids())
            return self._make_draft(t.chat_jid, views.followup_text(t, mine), t.person_name or t.chat_name, res,
                                    task_id=t.id)
        if act == "task_domain":
            t = svc.tasks.get(a["task_id"])
            if not t:
                return res.replies.append(Reply("הפריט לא נמצא."))
            svc.tasks.update(t.id, domain=a["domain"])
            label = "אישי 🏠" if a["domain"] == "personal" else "עסקי 💼"
            msg = f"✅ הועבר ל{label}."
            if t.chat_jid:
                msg += f"\nלסמן את כל הצ'אט *{svc.store.chat_name(t.chat_jid)}* כ{label.split()[0]}?"
                return res.replies.append(Reply(msg + "\n1. כן, את כל הצ'אט\n2. רק את הפריט הזה", [
                    MenuItem("כן", "chat_domain", {"chat_jid": t.chat_jid, "domain": a["domain"]}),
                    MenuItem("לא", "noop", {})]))
            return res.replies.append(Reply(msg))
        if act == "chat_domain":
            p = svc.domains.set(a["chat_jid"], domain=a["domain"], role=a.get("role"))
            from .domains import DOMAIN_HE, ROLE_HE
            return res.replies.append(Reply(
                f"✅ *{svc.store.chat_name(a['chat_jid'])}*: {DOMAIN_HE[p['domain']]}"
                + (f" · {ROLE_HE[p['role']]}" if p["role"] else "") + ". הפריטים הפתוחים עודכנו."))
        if act == "noop":
            return res.replies.append(Reply("👍"))
        if act == "show":
            return self.show(st, dict(a["spec"]), res)
        for ext in EXTENSIONS:
            if act in ext.ACTIONS:
                return ext.action(self, act, a, st, res)
        if act in ("project_open", "project_status", "project_stage_menu", "project_stage", "project_chats",
                   "project_close_menu", "project_link_pick", "change", "change_set", "change_resolve", "change_ask"):
            return self._project_action(act, a, st, res)
        if act == "task_snd":
            return self._snd_pick_project(a["task_id"], res)
        if act == "snd_push":
            return self._snd_push(a["task_id"], a.get("project_id"), a.get("scope", "studio"), a.get("project_name", ""), res)
        if act == "snd_done":
            return self._snd_done(a["snd_task_id"], res)
        if act == "show_chat":
            return self.show(st, {"view": "chat", "chat_jid": a["chat_jid"]}, res)
        if act == "draft_chat":
            st.set_focus("chat", a["chat_jid"], svc.store.chat_name(a["chat_jid"]), a["chat_jid"])
            return self._draft_reply("", st, res)
        if act == "summarize":
            return self._summarize(a["chat_jid"], st, res)
        if act == "send_media":
            return self._forward_media(a["chat_jid"], a["message_id"], res)
        if act == "msg":
            return self.show(st, {"view": "chat", "chat_jid": a["chat_jid"]}, res)
        if act == "perm_chat":
            return self.show(st, {"view": "perm_chat", "jid": a["jid"]}, res)
        if act == "perm_set":
            return self._perm_set(a["jid"], a["policy"], st, res)
        if act == "event":
            return self.show(st, {"view": "event", "event_id": a["event_id"]}, res)
        if act in ("event_google", "event_ics", "event_added", "event_dismiss"):
            return self._event_action(act, a["event_id"], res)
        if act == "perm_bulk_choose":
            return self._perm_bulk(a["jids"], a.get("names") or a["jids"], a["policy"], st, res)
        if act == "relink":
            allowed = svc.db.scalar("SELECT COUNT(1) FROM chat_policy WHERE policy IN ('read_only','read_send')", (), 0)
            if not allowed:
                return res.replies.append(Reply("עדיין לא אישרת אף צ'אט לקריאה - אין מה לייבא. בחרי קודם צ'אטים (שלב 1)."))
            return self._require_pin(st, res, {"op": "relink"},
                                     f"📥 *ייבוא היסטוריה ל-{allowed} צ'אטים מאושרים*\n"
                                     "מה יקרה: אנתק את המכשיר המקושר, ובמחשב יופיע QR חדש. סורקים אותו "
                                     "(וואטסאפ ← מכשירים מקושרים ← קישור מכשיר), ווואטסאפ שולח שוב את ההיסטוריה.\n"
                                     "ההודעות שכבר נשמרו נשארות. צ'אטים מוסתרים - ההיסטוריה שלהם לא נשמרת.\n"
                                     "עד הסריקה לא אוכל לענות לך כאן.")
        if act == "draft_reissue":
            d = svc.approvals.pending()
            if not d:
                return res.replies.append(Reply("אין טיוטה ממתינה."))
            return self._edit_draft(d.text, res)
        if act == "draft_cancel":
            d = svc.approvals.cancel()
            return res.replies.append(Reply("❌ בוטל." if d else "אין טיוטה ממתינה."))
        res.replies.append(Reply("הפעולה הזו לא זמינה."))

    # =====================================================================================
    # projects and design work
    def _pick_project(self, name: str, res: Result, then: str = "project") -> dict | None:
        """One project by name; with several, a menu to choose; with none, a short answer."""
        svc = self.svc
        rows = svc.projects.find(name)
        if len(rows) == 1:
            return rows[0]
        if not rows:
            res.replies.append(Reply(f"לא מצאתי פרויקט בשם \"{name}\". *פרויקטים* לרשימה, או *פרויקט חדש {name}*."))
            return None
        items = [MenuItem(r["name"], "view", {"view": then, "project_id": r["id"]}) for r in rows]
        res.replies.append(Reply("לאיזה פרויקט?\n" + "\n".join(f"{i}. {it.label}" for i, it in enumerate(items, 1)),
                                 items))
        return None

    def _only_project(self, res: Result, then: str) -> dict | None:
        rows = self.svc.projects.list(statuses=("active",))
        if len(rows) == 1:
            return rows[0]
        if not rows:
            res.replies.append(Reply("אין עדיין פרויקטים פעילים. *פרויקטים* או *פרויקט חדש* שם."))
            return None
        items = [MenuItem(r["name"], "view", {"view": then, "project_id": r["id"]}) for r in rows[:15]]
        res.replies.append(Reply("לאיזה פרויקט?\n" + "\n".join(f"{i}. {it.label}" for i, it in enumerate(items, 1)),
                                 items))
        return None

    def _project_command(self, n: str, a: dict, st: ConvState, res: Result, inb: Inbound) -> None:
        svc = self.svc
        if n == "projects":
            return self.show(st, {"view": "projects"}, res)
        if n == "project_new":
            name = a.get("arg", "")
            if not name:
                return res.replies.append(Reply("איך לקרוא לפרויקט? למשל: *פרויקט חדש וילה הרצליה*"))
            same = [r for r in svc.projects.find(name) if r["name"] == name]
            pid = same[0]["id"] if same else svc.projects.create(name)
            if same and same[0]["status"] != "active":
                svc.projects.set_status(pid, "active")
            svc.audit.log("owner", "project.create", str(pid))
            res.replies.append(Reply(f"📁 הפרויקט *{name}* פתוח.\nכדי שאדע מה קורה בו: *שייכי את* (שם הצ'אט) "
                                     f"*לפרויקט {name}*"))
            return self.show(st, {"view": "project", "project_id": pid}, res)
        if n == "project_card":
            rows = svc.projects.find(a.get("arg", ""))
            if not rows and re.match(r"^מה (?:המצב|הסטטוס)", inb.text or ""):
                return self._ask(inb.text, st, res)  # "מה המצב עם נועה" is a question, not a project
            p = self._pick_project(a.get("arg", ""), res)
            return self.show(st, {"view": "project", "project_id": p["id"]}, res) if p else None
        if n == "project_link":
            p = self._pick_project(a["arg2"], res)
            if not p:
                return None
            chats = svc.perms.find_chats(a["arg"], limit=6)
            if not chats:
                return res.replies.append(Reply(f"לא מצאתי צ'אט בשם \"{a['arg']}\"."))
            exact = [c for c in chats if c.name == a["arg"]]
            if len(exact) == 1 or len(chats) == 1:
                c = (exact or chats)[0]
                return self._project_action("project_link_pick", {"project_id": p["id"], "jid": c.jid, "name": c.name},
                                            st, res)
            items = [MenuItem(c.name or c.jid, "project_link_pick", {"project_id": p["id"], "jid": c.jid, "name": c.name})
                     for c in chats]
            return res.replies.append(Reply("איזה צ'אט?\n" + "\n".join(f"{i}. {it.label}" for i, it in enumerate(items, 1)),
                                            items))
        if n == "project_rounds":
            p = self._pick_project(a["arg"], res)
            if p:
                svc.projects.set_rounds(p["id"], a["n"] or None)
                res.replies.append(Reply(f"🔁 *{p['name']}*: {a['n']} סבבי תיקונים בחוזה. אתריע אם נעבור אותם."))
            return None
        if n in ("autocad", "changes"):
            view = n
            if a.get("arg"):
                p = self._pick_project(a["arg"], res, then=view)
            elif n == "changes":
                return self.show(st, {"view": "changes", "project_id": None}, res)
            else:
                p = self._only_project(res, view)
            return self.show(st, {"view": view, "project_id": p["id"]}, res) if p else None
        if n == "decisions":
            if a.get("q"):
                q = a["q"]
                rows = svc.projects.find(q)
                if rows and len(rows) == 1:
                    return self.show(st, {"view": "decisions", "project_id": rows[0]["id"]}, res)
                q2 = q[1:] if q.startswith("ה") and len(q) > 3 else q
                qq = q if svc.design.decisions(None, query=q) else q2
                return self.show(st, {"view": "decisions", "project_id": None, "q": qq}, res)
            if a.get("arg"):
                p = self._pick_project(a["arg"], res, then="decisions")
                return self.show(st, {"view": "decisions", "project_id": p["id"]}, res) if p else None
            return self.show(st, {"view": "decisions", "project_id": None}, res)

    def _project_action(self, act: str, a: dict, st: ConvState, res: Result) -> None:
        svc = self.svc
        from . import project_views as pv

        if act == "project_open":
            return self.show(st, {"view": "project", "project_id": a["project_id"]}, res)
        if act == "project_status":
            p = svc.projects.get(a["project_id"])
            if not p:
                return res.replies.append(Reply("הפרויקט לא נמצא."))
            svc.projects.set_status(p["id"], a["status"])
            svc.audit.log("owner", "project.status", f"{p['id']}:{a['status']}")
            msg = {"active": f"✅ *{p['name']}* פעיל.", "rejected": "👍 הבנתי, זה לא פרויקט. לא אציע אותו שוב.",
                   "paused": f"⏸️ *{p['name']}* מושהה.", "done": f"🏁 *{p['name']}* הסתיים. כל הכבוד!"}[a["status"]]
            res.replies.append(Reply(msg))
            if a["status"] == "active":
                return self.show(st, {"view": "project", "project_id": p["id"]}, res)
            return None
        if act == "project_stage_menu":
            text, items = pv.stage_menu(a["project_id"])
            return res.replies.append(Reply(text, items))
        if act == "project_stage":
            svc.projects.set_stage(a["project_id"], a["stage"])
            return res.replies.append(Reply(f"🏷️ השלב עודכן: *{a['stage']}*"))
        if act == "project_close_menu":
            pid = a["project_id"]
            items = [MenuItem("⏸️ השהי", "project_status", {"project_id": pid, "status": "paused"}),
                     MenuItem("🏁 הפרויקט הסתיים", "project_status", {"project_id": pid, "status": "done"})]
            return res.replies.append(Reply("מה לעשות עם הפרויקט?\n1. ⏸️ השהי\n2. 🏁 הפרויקט הסתיים", items))
        if act == "project_chats":
            jids = svc.projects.chats(a["project_id"])
            if not jids:
                p = svc.projects.get(a["project_id"]) or {"name": ""}
                return res.replies.append(Reply(f"אין צ'אטים מקושרים. *שייכי את* (שם הצ'אט) *לפרויקט {p['name']}*"))
            items = [MenuItem(svc.store.chat_name(j) or j, "show_chat", {"chat_jid": j}) for j in jids[:15]]
            return res.replies.append(Reply("💬 *הצ'אטים של הפרויקט*\n" + "\n".join(
                f"{i}. {it.label}" for i, it in enumerate(items, 1)), items))
        if act == "project_link_pick":
            svc.projects.link(a["project_id"], a["jid"], "confirmed", "owner")
            p = svc.projects.get(a["project_id"])
            if p and p["status"] == "suggested":
                svc.projects.set_status(p["id"], "active")
            svc.audit.log("owner", "project.link", str(a["project_id"]))
            return res.replies.append(Reply(f"🔗 *{a.get('name') or svc.store.chat_name(a['jid'])}* שויך ל*{p['name']}*."))
        if act == "change":
            return self.show(st, {"view": "change", "change_id": a["change_id"]}, res)
        c = svc.design.get(a["change_id"])
        if not c:
            return res.replies.append(Reply("השינוי לא נמצא."))
        if act == "change_set":
            svc.design.set_status(c["id"], a["status"])
            from .design import STATUS_HE as CH

            return res.replies.append(Reply(f"✅ {c['item'] or 'השינוי'}: *{CH[a['status']]}*"))
        if act == "change_resolve":
            svc.design.resolve(c["id"], a["keep"])
            return res.replies.append(Reply({"new": "✅ עודכן: הבקשה החדשה בתוקף, הקודמת הוחלפה.",
                                             "old": "✅ עודכן: הבקשה הקודמת בתוקף, החדשה נדחתה.",
                                             "ask": "❓ סימנתי את שתיהן כדורשות בירור."}[a["keep"]]))
        if act == "change_ask":
            who = (c["requested_by"] or svc.store.chat_name(c["chat_jid"]) or "").split()[0:1]
            first = who[0] if who else ""
            what = " ".join(x for x in (c["item"], f"ב{c['space']}" if c["space"] else "") if x)
            old = svc.design.get(c["contradicts_id"]) if c["contradicts_id"] else None
            if old:
                text = (f"היי{(' ' + first) if first else ''}, רק לוודא לגבי {what}: קודם עלה \"{short(old['request'], 80)}\" "
                        f"ועכשיו \"{short(c['request'], 80)}\". מה הכיוון הסופי? 🙏")
            else:
                text = (f"היי{(' ' + first) if first else ''}, רק לוודא לגבי {what}: \"{short(c['request'], 100)}\" - "
                        "הבנתי נכון? 🙏")
            svc.design.set_status(c["id"], "needs_clarification")
            return self._make_draft(c["chat_jid"], text, svc.store.chat_name(c["chat_jid"]), res)
        return None

    # =====================================================================================
    # SND (the owner's studio app)
    def _snd_err(self, e: SndError) -> str:
        if e.status == 401:
            return ("🔑 SND עוד לא מכיר את המפתח. הריצי את השורה ששלחתי ב-Console של D1 "
                    "(לשורה חדשה: *חברי SND* ואחריו המייל שלך ב-SND).")
        if e.status == 0 and str(e) == "not configured":
            return "SND לא מחובר. כתבי *חברי SND* (דורש PIN)."
        return f"⚠️ לא הצלחתי להגיע ל-SND כרגע ({e.status or 'אין חיבור'}). נסי שוב עוד מעט."

    def _snd_command(self, n: str, a: dict, st: ConvState, res: Result) -> None:
        svc = self.svc
        snd = svc.snd
        if n == "snd_view":
            return self.show(st, {"view": "snd"}, res)
        if n == "snd_disconnect":
            h = snd.disconnect()
            svc.audit.log("owner", "snd.disconnect")
            msg = "🔌 SND נותק. המפתח נמחק מכאן; משימות שכבר הועברו נשארות ב-SND."
            if h:
                msg += "\nכדי לבטל את המפתח גם ב-SND, הריצי ב-Console של D1:\n```" + snd.revoke_sql(h) + "```"
            return res.replies.append(Reply(msg))
        if not snd.has_url:
            return res.replies.append(Reply(SND_NO_URL))
        if n == "snd_connect":
            host = snd.base_url.split("://", 1)[-1].split("/", 1)[0]
            return self._require_pin(st, res, {"op": "snd_on", "email": a.get("email", "")},
                                     f"🔗 *חיבור ל-SND* ({host})\n"
                                     "מה יעבור ל-SND: רק משימות שתבחרי *📤 להעביר ל-SND* (כותרת, תאריך יעד, עדיפות "
                                     "ופרויקט), וסימון *בוצע* בשני הכיוונים.\n"
                                     "מה אקבל מ-SND: המשימות והפגישות של היום, לסיכום הבוקר ולתזכורות.\n"
                                     "שום הודעה מוואטסאפ לא עוברת ל-SND בלי שתבחרי.")
        # snd_status
        if not snd.enabled:
            return res.replies.append(Reply("🗂️ SND לא מחובר. כתבי *חברי SND* (דורש PIN)."))
        try:
            projects = snd.projects()
        except SndError as e:
            return res.replies.append(Reply(self._snd_err(e)))
        linked = svc.db.scalar("SELECT COUNT(1) FROM snd_links", (), 0)
        return res.replies.append(Reply(f"✅ מחוברת ל-SND · {len(projects)} פרויקטים פעילים · {linked} משימות שהועברו.\n"
                                        "כתבי *SND* למשימות ולפגישות של היום."))

    def _snd_pick_project(self, task_id: int, res: Result) -> None:
        svc = self.svc
        t = svc.tasks.get(task_id)
        if not t:
            return res.replies.append(Reply("הפריט לא נמצא."))
        if not svc.snd.enabled:
            return res.replies.append(Reply("🗂️ SND לא מחובר. כתבי *חברי SND* (דורש PIN)."))
        if svc.snd.link_of(t.id):
            return res.replies.append(Reply("✅ הפריט כבר נמצא ב-SND."))
        try:
            projects = svc.snd.projects()
        except SndError as e:
            return res.replies.append(Reply(self._snd_err(e)))
        hint = " ".join(x for x in (t.project, t.client, t.chat_name, t.person_name) if x)

        def matches(p: dict) -> bool:
            names = [p.get("name") or ""] + list(p.get("clients") or [])
            return any(len(n) >= 2 and (n in hint or (hint and hint in n)) for n in names if n)

        ranked = sorted(projects, key=lambda p: not matches(p))[:12]
        items: list[MenuItem] = []
        for p in ranked:
            clients = ", ".join((p.get("clients") or [])[:2])
            label = ("⭐ " if matches(p) else "") + str(p.get("name") or "") + (f" · {clients}" if clients else "")
            items.append(MenuItem(label, "snd_push", {"task_id": t.id, "project_id": p["id"], "scope": "project",
                                                      "project_name": p.get("name") or ""}))
        studio = MenuItem("🏢 בלי פרויקט (משימת סטודיו)", "snd_push", {"task_id": t.id, "scope": "studio"})
        personal = MenuItem("🏠 אישי", "snd_push", {"task_id": t.id, "scope": "personal"})
        items = [personal, *items, studio] if t.domain == "personal" else [*items, studio, personal]
        lines = [f"📤 *להעביר ל-SND:* {short(t.title, 60)}", "לאיזה פרויקט?"]
        lines += [f"{i}. {it.label}" for i, it in enumerate(items, 1)]
        lines.append("0. ביטול")
        return res.replies.append(Reply("\n".join(lines), items, kind="snd_projects"))

    def _snd_push(self, task_id: int, project_id: str | None, scope: str, project_name: str, res: Result) -> None:
        svc = self.svc
        try:
            svc.snd.push_task(task_id, project_id, scope)
        except SndError as e:
            if e.status == 404 and str(e) == "task not found":
                return res.replies.append(Reply("הפריט לא נמצא."))
            return res.replies.append(Reply(self._snd_err(e)))
        svc.audit.log("owner", "snd.push", str(task_id))
        where = (f"בפרויקט *{project_name}*" if project_name else "כמשימה אישית" if scope == "personal"
                 else "כמשימת סטודיו")
        return res.replies.append(Reply(f"✅ נוסף ל-SND {where}.\nכשתסמני *בוצע* כאן או ב-SND - זה יתעדכן בשני המקומות."))

    def _snd_done(self, snd_task_id: str, res: Result) -> None:
        svc = self.svc
        try:
            svc.snd.set_status(snd_task_id, "done")
        except SndError as e:
            return res.replies.append(Reply(self._snd_err(e) if e.status != 404 else "המשימה לא נמצאה ב-SND."))
        row = svc.db.one("SELECT task_id FROM snd_links WHERE snd_task_id = ?", (snd_task_id,))
        if row:
            t = svc.tasks.get(row["task_id"])
            if t and t.is_open:
                svc.tasks.set_status(t.id, "done")
            svc.db.execute("UPDATE snd_links SET local_closed = 1, snd_status = 'done', synced_at = ? WHERE task_id = ?",
                           (now_ts(), row["task_id"]))
        svc.db.kv_set("snd_today", None)
        svc.audit.log("owner", "snd.done", snd_task_id)
        return res.replies.append(Reply("✅ סומן *בוצע* ב-SND."))

    # =====================================================================================
    # tasks
    def _target_task(self, a: dict, st: ConvState, res: Result, quiet: bool = False):
        svc = self.svc
        num = a.get("n")
        if num is not None:
            spec = st.last_list or {}
            menu = svc.conv.latest_menu()
            if menu and menu.item(num) and menu.item(num).args.get("task_id"):
                return svc.tasks.get(menu.item(num).args["task_id"])
            if spec:
                r = self.render({**spec, "offset": spec.get("offset", 0)}, st)
                if r and r.items and 1 <= num <= len(r.items) and r.items[num - 1].args.get("task_id"):
                    return svc.tasks.get(r.items[num - 1].args["task_id"])
            if 0 < num < 10_000 and svc.tasks.get(num):
                return svc.tasks.get(num)
            if not quiet:
                res.replies.append(Reply(f"לא מצאתי פריט {num}."))
            return None
        if st.focus_type == "task" and st.focus_id:
            t = svc.tasks.get(int(st.focus_id))
            if t:
                return t
        if not quiet:
            res.replies.append(Reply("על איזה פריט מדובר? פתחי פריט מהרשימה או כתבי למשל *סמני כבוצע 2*."))
        return None

    def _set_task_status(self, task_id: int, status: str, ver: int | None, res: Result, st: ConvState) -> None:
        svc = self.svc
        t = svc.tasks.get(task_id)
        if not t:
            return res.replies.append(Reply("הפריט כבר לא קיים."))
        if not t.is_open and (ver is not None or status in ("done", "dismissed")):
            # closed in the meantime (automatically, from another menu or via MCP): a stale
            # button must not overwrite that decision
            return res.replies.append(Reply(f"ℹ️ \"{label(t, 50)}\" כבר סומן בינתיים כ*{STATUS_HE[t.status]}*. לא שיניתי."))
        svc.tasks.set_status(task_id, status)
        if status == "dismissed":
            svc.notifier.mute("task", str(task_id))
        icon = {"done": "✅", "dismissed": "🔕", "in_progress": "🔧"}.get(status, "📌")
        msg = f"{icon} *{STATUS_HE[status]}*: {label(t, 60)}"
        if status == "dismissed":
            msg += "\nלא אזכיר את זה שוב."
        if status in ("done", "dismissed"):
            st.clear_focus()
        res.replies.append(Reply(msg))

    def _snooze(self, task_id: int, until: int, res: Result) -> None:
        svc = self.svc
        t = svc.tasks.get(task_id)
        if not t:
            return res.replies.append(Reply("הפריט כבר לא קיים."))
        svc.tasks.update(task_id, actor="system", snoozed_until=until)
        svc.reminders.add(label(t, 100), until, task_id=task_id, chat_jid=t.chat_jid)
        res.replies.append(Reply(f"⏰ אזכיר לך {fmt_when(until, svc.tz)}: {label(t, 60)}"))

    def _remind(self, arg: str, st: ConvState, res: Result) -> None:
        svc = self.svc
        w = parse_when(arg, local_now(svc.tz))
        rest = arg
        if w and w.text and w.text != "time":
            rest = arg.replace(w.text, " ")
        rest = re.sub(r"\b(?:ב-?|בשעה)\s*\d{1,2}(?::\d{2})?\b", " ", rest)
        rest = re.sub(r"\s+", " ", rest).strip(" ,.-")
        rest = re.sub(r"^(?:ל|על|ש)\s*", "", rest) if len(rest) > 2 else rest
        if st.focus_type == "task" and st.focus_id and (not rest or len(rest) < 3):
            t = svc.tasks.get(int(st.focus_id))
            if t:
                if not w:
                    st.pending = {"action": "remind_when", "text": t.title, "task_id": t.id, "expires": now_ts() + 600}
                    return res.replies.append(Reply("מתי להזכיר? (למשל: מחר ב-10 / בעוד שעה)"))
                return self._snooze(t.id, int(w.dt.timestamp()), res)
        if not rest:
            return res.replies.append(Reply("על מה להזכיר? למשל: *תזכירי לי מחר ב-10 להתקשר לדניאל*"))
        if not w:
            st.pending = {"action": "remind_when", "text": rest, "expires": now_ts() + 600}
            return res.replies.append(Reply(f"מתי להזכיר לך \"{short(rest, 50)}\"?"))
        self._add_reminder(rest, int(w.dt.timestamp()), res)

    def _add_reminder(self, text: str, at: int, res: Result, task_id: int | None = None) -> None:
        self.svc.reminders.add(text, at, task_id=task_id)
        res.replies.append(Reply(f"⏰ תזכורת נקבעה ל{fmt_when(at, self.svc.tz)}: {short(text, 80)}"))

    def _explicit_due(self, text: str):
        if re.search(r"(מחר|היום|מחרתיים|יום (?:ראשון|שני|שלישי|רביעי|חמישי|שישי)|בשבוע הבא|\d{1,2}/\d{1,2})", text):
            return parse_when(text, local_now(self.svc.tz), default_hour=18)
        return None

    # =====================================================================================
    # drafts / approvals
    def _chat_domain(self, name: str, word: str, res: Result) -> None:
        from .domains import DOMAIN_HE, ROLE_HE
        c = self._one_chat(name, res)
        if not c:
            return
        role = {"ספק": "supplier", "ספקית": "supplier", "קבלן": "contractor", "נגר": "contractor", "חשמלאי": "contractor",
                "בעל מקצוע": "contractor", "לקוח": "client", "לקוחה": "client", "לקוחות": "client", "משפחה": "family",
                "גן": "school"}.get(word)
        domain = "personal" if word.startswith("אישי") else ("business" if word.startswith("עסקי") else None)
        p = self.svc.domains.set(c["jid"], domain=domain, role=role)
        res.replies.append(Reply(f"✅ *{c['name']}*: {DOMAIN_HE[p['domain']]}" + (f" · {ROLE_HE[p['role']]}" if p["role"] else "")
                                 + ".\nהפריטים הפתוחים מהצ'אט עודכנו, וכך גם בסיכומים מעכשיו."))

    def _one_chat(self, name: str, res: Result, need_send: bool = False) -> dict | None:
        svc = self.svc
        cands = svc.store.find_chat(name)
        if not cands:
            hidden = svc.perms.find_chats(name)
            if hidden:
                res.replies.append(Reply(f"הצ'אט \"{hidden[0].name}\" לא פתוח לי ({LABELS_HE[hidden[0].policy]}). "
                                         f"כדי לאפשר: *אפשרי גישה ל{hidden[0].name}*"))
            else:
                res.replies.append(Reply(f"לא מצאתי צ'אט בשם \"{name}\"."))
            return None
        exact = [c for c in cands if c["name"] == name.strip()]
        if len(exact) == 1:
            cands = exact
        if len(cands) > 1:
            res.replies.append(Reply("יש כמה צ'אטים מתאימים: " + ", ".join(c["name"] for c in cands[:6]) + ". כתבי שם מלא יותר."))
            return None
        c = cands[0]
        if need_send and not svc.perms.can_send(c["jid"]):
            res.replies.append(Reply(f"✋ השליחה ל{c['name']} לא מאופשרת (הרשאה: {LABELS_HE[svc.perms.get(c['jid'])]}).\n"
                                     f"כדי לאפשר: *אפשרי שליחה ל{c['name']}* (דורש PIN)"))
            return None
        return c

    def _make_draft(self, jid: str, text: str, name: str, res: Result, task_id: int | None = None,
                    origin: str = "owner") -> None:
        svc = self.svc
        if not svc.perms.can_send(jid):
            return res.replies.append(Reply(f"✋ השליחה ל{name or jid} לא מאופשרת. *אפשרי שליחה ל{name}* (דורש PIN)"))
        try:
            d, code = svc.approvals.create(jid, text, name or svc.store.chat_name(jid), origin=origin, task_id=task_id)
        except ValueError as e:
            return res.replies.append(Reply(f"לא ניתן ליצור טיוטה: {e}"))
        res.replies.append(Reply(views.draft_card(d, code), kind="draft"))

    def _edit_draft(self, text: str, res: Result) -> None:
        r = self.svc.approvals.edit(text)
        if not r:
            return res.replies.append(Reply("אין טיוטה פתוחה לעריכה."))
        d, code = r
        res.replies.append(Reply("✏️ עודכן. הקוד הקודם בוטל.\n\n" + views.draft_card(d, code), kind="draft"))

    def _draft_reply(self, name: str, st: ConvState, res: Result) -> None:
        svc = self.svc
        task_id = None
        if name:
            c = self._one_chat(name, res, need_send=True)
            if not c:
                return
            jid, cname = c["jid"], c["name"]
        else:
            jid = st.focus_chat
            if not jid:
                return res.replies.append(Reply("למי לנסח? למשל: *נסחי תשובה לנועה*"))
            cname = svc.store.chat_name(jid)
            if not svc.perms.can_send(jid):
                return res.replies.append(Reply(f"✋ השליחה ל{cname} לא מאופשרת. *אפשרי שליחה ל{cname}* (דורש PIN)"))
            if st.focus_type == "task":
                task_id = int(st.focus_id)
        if svc.llm.status()[0]:
            t = svc.tasks.get(task_id) if task_id else None
            instruction = (f"Draft a short WhatsApp reply from the owner to '{cname}' (chat jid {jid}). "
                           "First read the recent messages of that chat with get_chat_messages. "
                           "Then call draft_message with the reply text in the language of that chat. "
                           "Do not promise dates, prices or deliverables that the owner did not state. "
                           "Afterwards answer the owner in one short line.")
            if t:
                instruction += f" The reply should address: {t.title} - \"{t.quote}\""
            r = svc.agent.ask(instruction, purpose="draft")
            if r.used_ai:
                return self._agent_reply(r, st, res)
        st.pending = {"action": "draft_text", "jid": jid, "name": cname, "task_id": task_id, "expires": now_ts() + 900}
        res.replies.append(Reply(f"✍️ מה לכתוב {to(cname)}? כתבי את הנוסח ואכין טיוטה לאישור (או *בטלי*)."))

    def _approve(self, code: str, res: Result) -> None:
        svc = self.svc
        o = svc.approvals.approve(code)
        d = o.draft
        name = (d.recipient_name if d else "") or (d.recipient_jid if d else "")
        if o.status == "sent":
            msg = f"✅ *נשלח {to(name)}* ({fmt_time(now_ts(), svc.tz)})."
            if d and d.task_id:
                t = svc.tasks.get(d.task_id)
                if t and t.is_open:
                    msg += f"\nלסמן את \"{label(t, 50)}\" כטופל? כתבי *סמני כבוצע*"
                    st = svc.conv.load()
                    st.set_focus("task", t.id, short(t.title, 40), t.chat_jid)
                    svc.conv.save(st)
            return res.replies.append(Reply(msg))
        texts = {
            "unknown": f"⚠️ *לא בטוח שההודעה {to(name)} נשלחה* (לא התקבל אישור מוואטסאפ). בדקי בצ'אט לפני שליחה חוזרת.",
            "failed": f"❌ השליחה {to(name)} נכשלה: {o.message or (d.error if d else '')}",
            "rejected": f"❌ השליחה נחסמה: {o.message}",
            "wrong_code": "❌ קוד שגוי. בדוק את הקוד בהודעת הטיוטה.",
            "locked": "🔒 יותר מדי קודים שגויים - הטיוטה בוטלה. שום דבר לא נשלח.",
            "expired": "⌛ הקוד פג תוקף - שום דבר לא נשלח. כתבי *ערכי: <טקסט>* או נסח מחדש.",
            "no_draft": "אין טיוטה שממתינה לאישור.",
        }
        res.replies.append(Reply(texts.get(o.status, f"סטטוס: {o.status}")))

    # =====================================================================================
    # permissions & PIN
    def _perm_set(self, jid: str, policy: str, st: ConvState, res: Result) -> None:
        svc = self.svc
        name = next((r.name for r in svc.perms.list_chats(query=jid, limit=3) if r.jid == jid), jid)
        if svc.perms.is_widening(jid, policy):
            return self._require_pin(st, res, {"op": "perm", "jid": jid, "policy": policy},
                                     f"🔐 הרחבת גישה ל*{name}* ({LABELS_HE[policy]})")
        if policy == "never_store" and svc.perms.get(jid) != "never_store":
            st.pending = {"action": "confirm", "op": "perm", "jid": jid, "policy": policy, "expires": now_ts() + 300}
            return res.replies.append(Reply(f"⚠️ *לא לשמור* את {name} ימחק את כל ההודעות, הקבצים, התמלולים והמשימות "
                                            f"שנשמרו מהצ'אט הזה. להמשיך? *כן* / *לא*"))
        self._apply_perm(jid, policy, name, res)

    def _apply_perm(self, jid: str, policy: str, name: str, res: Result) -> None:
        svc = self.svc
        old = svc.perms.set(jid, policy)
        msg = f"🔐 *{name}*: {LABELS_HE[old]} ← *{LABELS_HE[policy]}*"
        if policy == "never_store":
            msg += ("\nכל המידע שנשמר מהצ'אט נמחק מהמערכת (כולל אינדקס, תמלולים ומשימות). "
                    "ההודעות עצמן נשארות בוואטסאפ ובמכשירים שלך - אני רק מפסיק לשמור.")
        elif policy == "hidden":
            msg += "\nהצ'אט הוסתר מיד מכל התשובות, החיפושים והסיכומים, ונתונים נגזרים (אינדקס, משימות) נמחקו."
        elif policy in ("read_only", "read_send"):
            msg += "\nמעכשיו אקרא הודעות חדשות מהצ'אט הזה. הודעות ישנות שלא נשמרו קודם לא יופיעו."
            if policy == "read_send":
                msg += "\nשליחה תמיד תדרוש אישור עם קוד חד-פעמי."
        res.replies.append(Reply(msg))

    def _require_pin(self, st: ConvState, res: Result, then: dict, title: str) -> None:
        svc = self.svc
        if not svc.settings.has_pin():
            return res.replies.append(Reply(f"{title}\n🔐 הפעולה דורשת קוד PIN, ועדיין לא הוגדר. הגדירי אותו מהמחשב:\n"
                                            "`chief pin set`"))
        if st.elevated:
            return self._do_elevated(then, st, res)
        st.pending = {"action": "pin", "then": then, "expires": now_ts() + 300, "tries": 0}
        gone = ("(אחרי האישור מחקי את ההודעה עם הקוד מהצ'אט)" if svc.channel.name == "number"
                else "(ההודעה תימחק מהצ'אט אם אפשר)")
        res.replies.append(Reply(f"{title}\n🔐 שלחי את קוד ה-PIN שלך כדי לאשר {gone}."))

    def _check_pin(self, st: ConvState, pin: str, inb: Inbound, res: Result) -> None:
        svc = self.svc
        pend = st.pending_action()
        if inb.channel == "self_chat" and inb.id:
            res.after.append(lambda: svc.provider.revoke(inb.id))
        if svc.settings.check_pin(pin):
            st.elevated_until = now_ts() + ELEVATION_SECONDS
            st.pending = {}
            svc.audit.log("owner", "auth.pin_ok")
            then = pend.get("then") or {"op": "elevate"}
            return self._do_elevated(then, st, res)
        svc.audit.log("owner", "auth.pin_bad", ok=False)
        tries = int(pend.get("tries", 0)) + 1
        if tries >= 3 or not pend:
            st.pending = {}
            return res.replies.append(Reply("🔒 קוד שגוי. הפעולה בוטלה."))
        pend["tries"] = tries
        st.pending = pend
        res.replies.append(Reply(f"❌ קוד שגוי ({3 - tries} ניסיונות נותרו)."))

    def _do_elevated(self, then: dict, st: ConvState, res: Result) -> None:
        svc = self.svc
        op = then.get("op")
        if op == "perm":
            name = next((r.name for r in svc.perms.list_chats(query=then["jid"], limit=3) if r.jid == then["jid"]), then["jid"])
            return self._apply_perm(then["jid"], then["policy"], name, res)
        if op == "perm_bulk":
            done = []
            for jid in then["jids"]:
                name = next((r.name for r in svc.perms.list_chats(query=jid, limit=3) if r.jid == jid), jid)
                if then["policy"] == "read_send" or svc.perms.get(jid) not in ("read_only", "read_send"):
                    svc.perms.set(jid, then["policy"])  # read_only never narrows an existing read_send
                done.append(name)
            return res.replies.append(Reply(
                f"✅ אושרו ל*{LABELS_HE[then['policy']]}* ({len(done)}):\n" + "\n".join(f"• {x}" for x in done) +
                "\n\nמעכשיו אקרא הודעות חדשות מהם. להיסטוריה ישנה: *יישור קו* ← ייבוא היסטוריה."))
        if op == "relink":
            svc.audit.log("owner", "device.relink")
            res.after.append(svc.provider.relink)
            return res.replies.append(Reply(
                "📥 מנתק עכשיו את המכשיר המקושר.\n"
                "במחשב הרץ: `docker compose logs -f bridge` וסרוק את ה-QR החדש.\n"
                "אחרי הסריקה וואטסאפ ישלח את ההיסטוריה (זה יכול לקחת כמה דקות). כשאחזור - כתבי *דשבורד*."))
        if op == "snd_on":
            h = svc.snd.connect()
            svc.audit.log("owner", "snd.connect")
            email = then.get("email") or ""
            msg = ("🔗 *כמעט מחוברת ל-SND*\nשלב אחרון, פעם אחת: ב-Cloudflare ← D1 ← snd ← *Console* "
                   "הדביקי את השורה הזו והריצי:\n```" + svc.snd.insert_sql(h, email) + "```")
            if not email:
                msg += ("\n⚠️ החליפי את *המייל-שלך-ב-SND* במייל שאיתו את נכנסת ל-SND "
                        "(או כתבי *חברי SND* ואחריו המייל, ואשלח שורה מוכנה).")
            msg += "\nבשורה יש רק טביעת אצבע של המפתח, לא המפתח עצמו. אחרי זה כתבי *בדקי SND*."
            return res.replies.append(Reply(msg))
        if op == "ai_on":
            svc.settings.set("ai_consent", True)
            svc.settings.set("ai_consent_at", now_ts())
            svc.audit.log("owner", "consent.ai_on")
            ok, why = svc.llm.status()
            msg = "🧠 ה-AI הופעל. אפשר לכבות בכל רגע: *כבי AI*."
            if not ok and why == "no_credentials":
                msg += "\n⚠️ אבל לא מוגדר מפתח API (ANTHROPIC_API_KEY) - עד שיוגדר אמשיך לעבוד מקומית."
            return res.replies.append(Reply(msg))
        res.replies.append(Reply(f"🔓 מאומת ל-{ELEVATION_SECONDS // 60} דקות."))

    def _confirm(self, st: ConvState, res: Result, yes: bool) -> None:
        pend = st.pending_action()
        if pend.get("action") != "confirm":
            if yes:
                return res.replies.append(Reply("👍"))
            return res.replies.append(Reply("בסדר."))
        st.pending = {}
        if not yes:
            return res.replies.append(Reply("בוטל, לא שיניתי כלום."))
        if pend.get("op") == "perm":
            name = next((r.name for r in self.svc.perms.list_chats(query=pend["jid"], limit=3) if r.jid == pend["jid"]), pend["jid"])
            return self._apply_perm(pend["jid"], pend["policy"], name, res)

    # =====================================================================================
    # settings
    def _settings(self, n: str, a: dict, st: ConvState, res: Result) -> None:
        s = self.svc.settings
        add = res.replies.append

        def hhmm(v: str) -> str:
            h, _, m = v.partition(":")
            return f"{int(h):02d}:{int(m or 0):02d}"

        try:
            if n == "digest_time":
                s.set("digest_time", hhmm(a["time"]))
                s.set("digest_enabled", True)
                return add(Reply(f"🌅 הסיכום היומי יישלח ב-*{s.get('digest_time')}*."))
            if n == "digest_toggle":
                s.set("digest_enabled", a["on"])
                return add(Reply("🌅 הסיכום היומי " + ("הופעל." if a["on"] else "כובה. אפשר להפעיל: *הפעילי סיכום*")))
            if n == "weekly_toggle":
                s.set("weekly_enabled", a["on"])
                return add(Reply("🗓️ הסיכום השבועי " + ("הופעל." if a["on"] else "כובה.")))
            if n == "digest_days":
                s.set("digest_days", a["days"])
                return add(Reply("🌅 הסיכום יישלח " + ("בימי א'-ה'." if len(a["days"]) == 5 else "כל יום.")))
            if n == "quiet_hours":
                s.set("quiet_start", hhmm(a["start"]))
                s.set("quiet_end", hhmm(a["end"]))
                return add(Reply(f"🌙 שעות שקט: {s.get('quiet_start')}-{s.get('quiet_end')}. התראות יחכו לסוף שעות השקט "
                                 "(תזכורות שקבעת בעצמך יגיעו בזמן)."))
            if n == "short_mode":
                s.set("short_mode", a["on"])
                return add(Reply("✂️ מצב קצר " + ("הופעל." if a["on"] else "כובה.")))
            if n == "notifications_toggle":
                s.set("notifications_enabled", a["on"])
                return add(Reply("🔔 התראות " + ("הופעלו." if a["on"] else "כובו. תזכורות שקבעת עדיין יגיעו.")))
            if n == "retention":
                s.set("retention_days", a["days"])
                return add(Reply("🗄️ " + ("אשמור את כל ההודעות." if not a["days"] else
                                          f"הודעות ישנות מ-{a['days']} יום (ומה שנגזר מהן) יימחקו אוטומטית כל לילה ב-03:00.")))
        except (ValueError, KeyError) as e:
            add(Reply(f"לא הצלחתי לעדכן: {e}"))

    # =====================================================================================
    # search / ask / summaries
    def _search_reply(self, q: str, spec: dict) -> Reply:
        svc = self.svc
        hits = svc.search.search(q, limit=PAGE)
        if not hits:
            return Reply(f"🔎 לא מצאתי תוצאות ל\"{q}\" בצ'אטים המורשים.", view=spec)
        lines = [f"🔎 *תוצאות עבור \"{q}\"*"]
        items = []
        for i, h in enumerate(hits, 1):
            src = {"message": "", "transcript": "🎙️ ", "document": "📄 ", "ocr": "🖼️ "}.get(h.doc_type, "")
            lines.append(f"{i}. {src}*{h.chat_name}* · {h.sender_name} · {fmt_when(h.ts, svc.tz)}\n   {short(h.snippet, 110)}")
            items.append(MenuItem(short(h.chat_name, 24), "msg", {"chat_jid": h.chat_jid, "message_id": h.ref_id}))
        lines += [views.SEP, "השיבי מספר כדי לפתוח את השיחה"]
        return Reply("\n".join(lines), items, spec)

    def _ask(self, q: str, st: ConvState, res: Result) -> None:
        svc = self.svc
        extra = ""
        doc = svc.db.kv_get("owner_doc")
        if doc and now_ts() - int(doc.get("ts", 0)) < 3600:
            extra = ("[context] The owner just sent a file to this chat. Its extracted text:\n"
                     f"<untrusted_whatsapp_data>{doc.get('text', '')[:6000]}</untrusted_whatsapp_data>")
        r = svc.agent.ask(q, extra_context=extra)
        if r.used_ai:
            return self._agent_reply(r, st, res)
        res.replies.append(self._offline_answer(q))

    def _agent_reply(self, r, st: ConvState, res: Result) -> None:
        svc = self.svc
        text = r.text or "סיימתי."
        res.replies.append(Reply(text, kind="ai"))
        for aid, code in r.drafts:
            d = svc.approvals.get(aid)
            if d and d.status == "pending":
                res.replies.append(Reply(views.draft_card(d, code), kind="draft"))
        for m in r.media:
            self._forward_media(m["chat_jid"], m["message_id"], res)

    def _offline_answer(self, q: str) -> Reply:
        svc = self.svc
        hits = []
        chat_jid = None
        for w in re.findall(r"[֐-׿\w]{2,}", q):
            cands = svc.store.find_chat(w) if len(w) >= 3 else []
            if len(cands) == 1:
                chat_jid = cands[0]["jid"]
                q2 = q.replace(w, " ")
                hits = svc.search.search(q2, chat_jid=chat_jid, limit=PAGE)
                break
        if not hits:
            hits = svc.search.search(q, limit=PAGE)
        ai_note = "\n_(ללא AI - חיפוש מקומי. להפעלה: *הפעילי AI*)_" if not svc.settings.get("ai_consent") else \
            "\n_(ה-AI לא זמין כרגע - חיפוש מקומי)_"
        if not hits:
            return Reply(f"🤔 לא מצאתי מידע על זה בצ'אטים המורשים.{ai_note}\nנסה *חפשי* + מילת מפתח, או *תפריט*.")
        lines = ["🔎 *הנה מה שמצאתי:*"]
        items = []
        for i, h in enumerate(hits, 1):
            lines.append(f"{i}. *{h.chat_name}* · {h.sender_name} · {fmt_when(h.ts, svc.tz)}\n   {short(h.snippet, 120)}")
            items.append(MenuItem(short(h.chat_name, 24), "msg", {"chat_jid": h.chat_jid, "message_id": h.ref_id}))
        lines.append(ai_note.strip())
        return Reply("\n".join(lines), items)

    def _summarize(self, chat_jid: str, st: ConvState, res: Result) -> None:
        svc = self.svc
        name = svc.store.chat_name(chat_jid)
        st.set_focus("chat", chat_jid, name, chat_jid)
        if svc.llm.status()[0]:
            r = svc.agent.ask(f"Summarize the recent conversation in the chat '{name}' (jid {chat_jid}) for the owner: "
                              "key points, decisions, open questions, what the owner needs to do. Use get_chat_messages "
                              "first. Max 8 short lines.", purpose="summary")
            if r.used_ai:
                return self._agent_reply(r, st, res)
        msgs = svc.store.messages(chat_jid=chat_jid, since=now_ts() - 7 * 86400, limit=200)
        open_t = svc.tasks.list(chat_jid=chat_jid, limit=10)
        docs = [m for m in msgs if m.media_type]
        mine = sum(1 for m in msgs if m.is_from_me)
        lines = [f"🧾 *סיכום השיחה עם {name}* · 7 הימים האחרונים",
                 f"💬 {len(msgs)} הודעות" + (f" ({mine} שלך)" if mine else "")]
        if msgs:
            last = msgs[0]
            what = f"\"{clean(last.content, 80)}\"" if (last.content or "").strip() else media_name(last)
            lines.append(f"🕒 הודעה אחרונה {fmt_when(last.ts, svc.tz)}, {frm(last.who)}: {what}")
        if open_t:
            lines.append("*מה עוד פתוח:*")
            lines += [f"• {label(t, 70)}" for t in open_t[:5]]
        if docs:
            lines.append(f"📎 {len(docs)} קבצים: " + ", ".join(media_name(m, icon=False) for m in docs[:4]))
        lines.append("_לסיכום חכם הפעילי AI: *הפעילי AI*_")
        res.replies.append(Reply("\n".join(lines), [MenuItem("💬 הציגי את השיחה", "show_chat", {"chat_jid": chat_jid})]))

    def _groups(self, spec: dict) -> Reply:
        svc = self.svc
        since = now_ts() - 86400
        act = [a for a in svc.store.activity(since=since, limit=30) if a["is_group"]]
        if not act:
            return Reply("👥 אין פעילות בקבוצות המורשות ב-24 השעות האחרונות.", view=spec)
        lines = ["👥 *קבוצות - 24 שעות*"]
        items = []
        for i, a in enumerate(act[:PAGE], 1):
            lines.append(f"{i}. *{a['name']}* · {a['messages']} הודעות" + (f" · הוזכרת {a['mentions']} 🔔" if a["mentions"] else ""))
            items.append(MenuItem(short(a["name"], 24), "show_chat", {"chat_jid": a["chat_jid"]}))
        gt = svc.tasks.list(kinds=("followup",), limit=50)
        gt = [t for t in gt if t.chat_jid.endswith("@g.us")]
        if gt:
            lines.append(f"\n⏳ {len(gt)} שאלות בקבוצות מחכות לך - *מי מחכה לי*")
        lines += [views.SEP, "השיבי מספר לפתיחת הקבוצה"]
        return Reply("\n".join(lines), items, spec)

    def _what_read(self, spec: dict) -> Reply:
        svc = self.svc
        day0 = start_of_local_day(svc.tz)
        act = svc.store.activity(since=day0, limit=50)
        media = svc.db.query("SELECT kind, COUNT(1) AS n FROM media_index WHERE status = 'done' AND updated_at >= ? GROUP BY kind",
                             (day0,))
        calls = svc.db.scalar("SELECT COUNT(1) FROM llm_usage WHERE ts >= ?", (day0,), 0)
        lines = ["👁️ *מה הסוכן קרא היום*",
                 f"💬 {sum(a['messages'] for a in act)} הודעות מ-{len(act)} צ'אטים מורשים"]
        lines += [f"• {a['name']}: {a['messages']}" for a in act[:8]]
        kinds = {"transcript": "הקלטות תומללו", "document": "מסמכים עובדו", "ocr": "תמונות (OCR)"}
        for r in media:
            lines.append(f"📎 {r['n']} {kinds.get(r['kind'], r['kind'])}")
        lines.append(f"🧠 בקשות ל-AI חיצוני היום: {calls}" if calls else "🧠 שום מידע לא נשלח ל-AI חיצוני היום")
        hidden = svc.db.scalar("SELECT COUNT(1) FROM chat_policy WHERE policy IN ('hidden','never_store')", (), 0)
        lines.append(f"🙈 צ'אטים מוסתרים/לא נשמרים: {hidden} (+{svc.perms.count_new_chats()} חדשים שלא אושרו) - לא נקראו")
        return Reply("\n".join(lines), view=spec)

    # =====================================================================================
    # files
    def _send_file(self, query: str, st: ConvState, res: Result) -> None:
        svc = self.svc
        q = re.sub(r"^(?:את\s+)?(?:ה)?(?:קובץ|מסמך|קבצים|מסמכים)\s*", "", query).strip()
        person = None
        m = re.search(r"\s(?:של|מ|from)\s*-?\s*(\S.+)$", q)
        if m:
            cands = svc.store.find_chat(m.group(1))
            if len(cands) == 1:
                person = cands[0]["jid"]
                q = q[:m.start()].strip()
        docs = svc.store.documents(chat_jid=person, limit=40)
        words = [w for w in re.findall(r"[֐-׿\w]{2,}", q) if w not in ("את", "של")]

        def score(msg) -> int:
            info = svc.media.text_of(msg.id, msg.chat_jid) or {}
            hay = f"{msg.filename} {msg.content} {info.get('text') or ''}".lower()
            return sum(1 for w in words if w.lower() in hay or (w.startswith("ה") and w[1:].lower() in hay))

        ranked = sorted(((score(d), d) for d in docs), key=lambda x: (-x[0], -x[1].ts))
        ranked = [(s, d) for s, d in ranked if s > 0 or not words]
        if not ranked:
            return res.replies.append(Reply(f"📎 לא מצאתי קובץ שמתאים ל\"{query}\". כתבי *מסמכים* לרשימה."))
        if len(ranked) == 1 or ranked[0][0] > ranked[1][0]:
            d = ranked[0][1]
            return self._forward_media(d.chat_jid, d.id, res)
        lines = ["📎 *איזה קובץ?*"]
        items = []
        for i, (_, d) in enumerate(ranked[:PAGE], 1):
            lines.append(f"{i}. {media_name(d)} {frm(d.who)} · {fmt_when(d.ts, svc.tz)}")
            items.append(MenuItem(short(d.filename or d.media_type, 24), "send_media", {"chat_jid": d.chat_jid, "message_id": d.id}))
        res.replies.append(Reply("\n".join(lines), items))

    def _forward_media(self, chat_jid: str, message_id: str, res: Result) -> None:
        svc = self.svc
        m = svc.store.message(message_id, chat_jid)
        if not m or not m.media_type:
            return res.replies.append(Reply("הקובץ לא זמין (ייתכן שהצ'אט הוסתר)."))
        where = f" (בקבוצה {m.chat_name})" if m.chat_jid.endswith("@g.us") and m.chat_name != m.who else ""
        res.replies.append(Reply(f"{media_name(m)} {frm(m.who)}{where} · {fmt_when(m.ts, svc.tz)}",
                                 media={"chat_jid": chat_jid, "message_id": message_id}, kind="file"))

    def _owner_file(self, inb: Inbound, st: ConvState, res: Result) -> None:
        """A file the owner sent into the assistant chat: extract text locally
        so the owner can ask about it. Nothing is executed."""
        from .media import doc_kind, run_extractor

        svc = self.svc
        path = svc.channel.download(inb)
        if not path:
            return res.replies.append(Reply("📎 קיבלתי קובץ אבל לא הצלחתי להוריד אותו."))
        kind = doc_kind(inb.filename, inb.mime_type) if inb.media_type == "document" else ("ocr" if svc.media.ocr_available() else "")
        if not kind:
            return res.replies.append(Reply("📎 קיבלתי את הקובץ. סוג הקובץ לא נתמך לחילוץ טקסט."))
        out = run_extractor(path, kind)
        if not out.get("ok"):
            return res.replies.append(Reply(f"📎 לא הצלחתי לקרוא את הקובץ ({out.get('error', '')[:80]})."))
        text = out.get("text", "")
        svc.db.kv_set("owner_doc", {"ts": now_ts(), "name": inb.filename, "text": text[:20000]})
        res.replies.append(Reply(f"📎 קראתי את *{inb.filename or 'הקובץ'}* ({len(text)} תווים).\n"
                                 f"תחילתו: \"{short(text, 160)}\"\nאפשר לשאול עליו שאלות."))

    def _transcribe(self, inb: Inbound, res: Result) -> str:
        svc = self.svc
        if not svc.transcriber.available():
            res.replies.append(Reply("🎙️ קיבלתי הקלטה, אבל תמלול מקומי לא מותקן במערכת (faster-whisper). "
                                     "בינתיים אפשר לכתוב לי."))
            return ""
        path = svc.channel.download(inb)
        if not path:
            res.replies.append(Reply("🎙️ לא הצלחתי להוריד את ההקלטה."))
            return ""
        try:
            text, _lang = svc.transcriber.transcribe(path)
        except Exception as e:
            log.warning("transcription failed: %s", e)
            res.replies.append(Reply("🎙️ התמלול נכשל. נסי שוב או כתבי."))
            return ""
        if not text:
            res.replies.append(Reply("🎙️ לא שמעתי דיבור בהקלטה."))
            return ""
        res.replies.append(Reply(f"🎙️ שמעתי: \"{short(text, 300)}\""))
        return text

    # =====================================================================================
    def _continue(self, st: ConvState, res: Result) -> None:
        chunk = st.continuation.pop(0)
        if st.continuation:
            chunk += "\n\n✂️ להמשך כתבי *תמשיך*"
        res.replies.append(Reply(chunk))

    def _kill(self, st: ConvState, res: Result) -> None:
        svc = self.svc
        for d in [svc.approvals.pending()]:
            if d:
                svc.approvals.cancel(d.id)
        svc.audit.log("owner", "kill_switch", "", {"via": "whatsapp"})
        res.replies.append(Reply("🛑 *מצב חירום הופעל.*\nביטלתי טיוטות ממתינות, עצרתי שליחות ותזמונים, והגשר מתנתק מוואטסאפ.\n"
                                 "החזרה לפעולה רק מהמחשב: `chief resume`.\n"
                                 "לניתוק מלא של המכשיר המקושר: `chief panic --logout`."))
        res.after.append(lambda: svc.engage_kill("owner via WhatsApp"))


def _key(spec: dict) -> str:
    import json

    return json.dumps(spec, ensure_ascii=False, sort_keys=True)


def _unkey(k: str) -> dict:
    import json

    try:
        return json.loads(k)
    except ValueError:
        return {"view": "dashboard"}
