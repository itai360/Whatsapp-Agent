"""Meetings: a prep page the evening before, a nudge afterwards, and the owner's meeting summary
turned into decisions, plan changes, tasks and open questions - only after she confirms.

* Meetings come from events the owner added (calendar_events, status 'added') and from today's SND
  meetings (the cached copy written by snd.py - no network call here). A meeting gets a prep page only
  when it belongs to a project, so the page always has something real to say.
* A summary ("סיכום פגישה ...", typed or as a voice note) is parsed locally with rules - nothing goes to an
  external AI. It is kept as a draft (meeting_notes) until the owner picks "apply"; the client version is a
  draft that still needs an approval code like every other message.
* What the owner said herself is stored under the OWNER_NOTES key, which is always visible to her and is
  not tied to any chat's permission.
"""

from __future__ import annotations

import json
import re
from datetime import timedelta
from types import SimpleNamespace

from .dates import parse_when
from .design import (
    CHANGE,
    DECIDE,
    item_of,
    item_subject,
    measures,
    plan_set_of,
    space_of,
)
from .extraction import short
from .permissions import OWNER_NOTES
from .readable import label
from .snd import meeting_ts
from .timeutil import (
    local_date_str,
    local_dt_at,
    local_now,
    now_ts,
    parse_hhmm,
    to_local,
)

PREFIX = re.compile(r"^\s*(?:סיכום\s+(?:ה)?פגישה|סיכום\s+מהפגישה|סיכמנו\s+בפגישה|מה\s+סגרנו\s+בפגישה)\s*[:\-,]?\s*")
SENT = re.compile(r"[^.!?\n;]+[.!?;]?")
JOIN = re.compile(r"\s+(?:בנוסף|חוץ מזה|דבר נוסף|עוד דבר)\s*,?\s+|,\s+(?:וגם|ו?בנוסף)\s+")
QUESTION = re.compile(r"\?|לא\s+(?:סגרנו|החלטנו|הוחלט|סוכם)|נשאר(?:ה|ו)?\s+פתוח|עוד\s+לא\s+(?:ברור|סגור|החלטנו|סגרנו)|"
                      r"צריך\s+לברר|צריכה\s+לברר|לברר\s+(?:אם|מה|איך|מול)|שאלה\s+פתוחה|לבדוק\s+אם|מתלבט|מתלבטת|מתלבטים|"
                      r"לא\s+בטוח|לא\s+בטוחה|לא\s+בטוחים")
THEM_VERBS = (r"ישלחו|תשלח|ישלח|יבדקו|תבדוק|יבדוק|יחזרו|תחזור|יחזור|יאשרו|תאשר|יאשר|יעבירו|תעביר|יעביר|יביאו|תביא|יביא|"
              r"יעדכנו|תעדכן|יעדכן|יזמינו|תזמין|יזמין|יחליטו|תחליט|יחליט|יסגרו|תסגור|יסגור|יבחרו|תבחר|יבחר")
THEM = re.compile(r"(?:^|\s)(הם|הלקוח|הלקוחה|הלקוחות|היא|הוא|הקבלן|הנגר|הספק|החשמלאי|האינסטלטור|[א-ת]{2,12})\s+(?:"
                  + THEM_VERBS + r")(?:\s|$)")
ME = re.compile(r"(?:^|\s)(?:אני\s+)?(?:צריכה|צריך|אשלח|אכין|אבדוק|אתאם|אעדכן|אזמין|אתקן|אעביר|אחזור|אשרטט|אשלים|עליי|"
                r"עלי|משימה)(?:\s|$)|(?:^|\s)(?:לשלוח|להכין|לבדוק|לתאם|להזמין|לעדכן|לתקן|להעביר|לחזור|לשרטט|להשלים)(?:\s|$)")
DECIDED = re.compile(DECIDE.pattern + r"|(?:^|\s)(?:סגרנו|סוכם|הוחלט|נשארים עם|מאשרים|אישרו|אישרה|אישר|בחרו|בחרה|בחר|"
                     r"הולכת על|הולך על)(?:\s|$)")
EXPLICIT_DATE = re.compile(r"(?:^|\s)(?:עד\s|מחר|מחרתיים|ביום\s|יום\s+[א-ו]['׳]?(?:\s|$)|בשבוע הבא|"
                           r"\d{1,2}[./]\d{1,2})")
SECTIONS = [("decisions", "✅ *סוכם:*"), ("changes", "🔧 *שינויים לתוכניות:*"), ("me", "📌 *עלייך:*"),
            ("them", "📌 *מצד הלקוח / אחרים:*"), ("questions", "❓ *נשאר פתוח:*"), ("notes", "📝 *הערות:*")]
CLIENT_SECTIONS = [("decisions", "✅ סגרנו:"), ("changes", "🔧 נכניס לתוכניות:"), ("me", "📌 מצדי:"),
                   ("them", "📌 מצדכם:"), ("questions", "❓ נשאר לבדוק:")]


def sentences(body: str) -> list[str]:
    out = []
    for raw in SENT.findall(body or ""):
        for s in JOIN.split(raw):
            s = s.strip(" ,-–\t").rstrip(".;").strip()
            if len(s) >= 3:
                out.append(s)
    return out


def parse(body: str) -> dict:
    """The parts of a meeting summary, each sentence in exactly one list."""
    data: dict = {k: [] for k, _ in SECTIONS}
    for s in sentences(body):
        item, space = item_of(s), space_of(s)
        if QUESTION.search(s):
            data["questions"].append({"text": s.rstrip("?!").strip() + "?", "item": item})
            continue
        them = THEM.search(s)
        if them and them.group(1) not in ("אני", "אנחנו"):
            who = them.group(1)
            data["them"].append({"text": s, "who": "" if who in ("הם", "היא", "הוא") else who})
            continue
        is_change = bool(item and (CHANGE.search(s) or measures(s)))
        if DECIDED.search(s):
            data["decisions"].append({"text": s, "item": item})
            if is_change:
                data["changes"].append({"text": s, "item": item, "space": space, "plan_set": plan_set_of(s)})
            continue
        if is_change:
            data["changes"].append({"text": s, "item": item, "space": space, "plan_set": plan_set_of(s)})
            continue
        if ME.search(s):
            data["me"].append({"text": s})
            continue
        data["notes"].append({"text": s})
    return data


def split_header(text: str) -> tuple[str, str]:
    """("עם דנה - וילה הרצליה", "the rest") from "סיכום פגישה עם דנה - וילה הרצליה: ..."."""
    body = PREFIX.sub("", text or "", count=1).strip()
    m = re.match(r"^([^:\n]{0,60}):\s*(.+)$", body, re.DOTALL)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    first, _, rest = body.partition("\n")
    if rest and len(first) <= 50 and not parse(first)["decisions"] and not parse(first)["changes"]:
        return first.strip(), rest.strip()
    return "", body


def _subject(s: str, item: str) -> str:
    if item:
        return item_subject(s) or item
    after = DECIDED.split(s, 1)[-1] if DECIDED.search(s) else s
    words = re.findall(r"[֐-׿A-Za-z0-9'\"]+", after or s)
    return " ".join(words[:3])


class Meetings:
    def __init__(self, db, perms, store, projects, design, tasks, settings, tz):
        self.db = db
        self.perms = perms
        self.store = store
        self.projects = projects
        self.design = design
        self.tasks = tasks
        self.settings = settings
        self.tz = tz
        self.notifier = None

    # -- which meetings are coming -------------------------------------------------------------
    def upcoming(self, ahead: int = 36 * 3600, behind: int = 6 * 3600) -> list[dict]:
        now = now_ts()
        out: list[dict] = []
        for r in self.db.query(
                "SELECT * FROM calendar_events e WHERE e.status = 'added' AND e.all_day = 0 AND e.start_ts BETWEEN ? AND ? "
                f"AND (e.chat_jid = '' OR e.chat_jid IS NULL OR {self.perms.vis('e.chat_jid')}) ORDER BY e.start_ts",
                (now - behind, now + ahead)):
            out.append({"src": "cal", "id": str(r["id"]), "title": r["title"], "start": r["start_ts"],
                        "end": r["end_ts"] or r["start_ts"] + 3600, "chat_jid": r["chat_jid"] or "",
                        "person": r["person_name"] or r["chat_name"] or "", "location": r["location"] or "",
                        "project_name": ""})
        cache = self.db.kv_get("snd_today")
        if self.settings.get("snd_enabled") and isinstance(cache, dict) and cache.get("date") == local_date_str(self.tz):
            for m in cache.get("meetings") or []:
                start = meeting_ts(m)
                if start is None or not now - behind <= start <= now + ahead:
                    continue
                end = meeting_ts({"starts_at": m.get("ends_at")}) if m.get("ends_at") else None
                out.append({"src": "snd", "id": str(m.get("id", "")), "title": m.get("title") or "פגישה",
                            "start": start, "end": end or start + 3600, "chat_jid": "", "person": "",
                            "location": m.get("location") or "", "project_name": m.get("project_name") or ""})
        for x in out:
            x["project_id"] = self.project_of(x)
        out.sort(key=lambda x: x["start"])
        return out

    def project_of(self, mt: dict) -> int | None:
        if mt.get("project_name"):
            rows = self.projects.find(mt["project_name"], statuses=("active",))
            if len(rows) == 1:
                return rows[0]["id"]
            pid = self.projects.match_text(mt["project_name"])
            if pid:
                return pid
        if mt.get("chat_jid"):
            pid = self.projects.project_for(mt["chat_jid"], mt.get("title", ""))
            if pid:
                return pid
        return self.projects.match_text(" ".join(x for x in (mt.get("title"), mt.get("person"), mt.get("location")) if x))

    def prep_at(self, start: int) -> int:
        """The evening before, at the owner's prep time."""
        hh, mm = parse_hhmm(self.settings.get("meeting_prep_time") or "20:00")
        day_before = to_local(start, self.tz) - timedelta(days=1)
        return int(local_dt_at(self.tz, day_before, hh, mm).timestamp())

    def _when(self, ts: int) -> str:
        d = to_local(ts, self.tz).date()
        today = local_now(self.tz).date()
        day = "היום" if d == today else "מחר" if d == today + timedelta(days=1) else to_local(ts, self.tz).strftime("%d/%m")
        return f"{day} {to_local(ts, self.tz).strftime('%H:%M')}"

    # -- the prep page --------------------------------------------------------------------------
    def prep(self, mt: dict) -> tuple[str, list]:
        pid = mt["project_id"]
        d = self.projects.card_data(pid)
        p = d["project"] or {"name": "", "stage": ""}
        loc = mt.get("location") or ""
        lines = ["📋 *הכנה לפגישה*" + (f" · {self._when(mt['start'])}" if mt.get("start") else ""),
                 f"*{mt['title']}*" + (f" · {short(loc, 40)}" if loc and not loc.startswith("http") else ""),
                 f"📁 {p['name']}" + (f" · שלב: {p['stage']}" if p.get("stage") else "")]
        ask = []
        for c in d["changes"]:
            if c["status"] == "needs_clarification" or c["contradicts_id"]:
                what = " ".join(x for x in (c["item"], f"ב{c['space']}" if c["space"] else "") if x)
                ask.append(f"• {what}: \"{short(c['request'], 70)}\"")
        ask += [f"• {x['subject']}: \"{short(x['text'], 60)}\"" for x in d["decisions_pending"]]
        if ask:
            lines += ["", "*❓ לסגור בפגישה:*", *ask[:6]]
        req = [c for c in d["changes"] if c["status"] == "requested" and not c["contradicts_id"]]
        if req:
            lines += ["", f"*🔧 בקשות שינוי שעוד לא נסגרו ({len(req)}):*",
                      *[f"• {c['item']}{(' ב' + c['space']) if c['space'] else ''}: \"{short(c['request'], 60)}\""
                        for c in req[:4]]]
        if d["waiting"]:
            lines += ["", "*⏳ מחכה מהם:*", *[f"• {label(t, 60)}" for t in d["waiting"][:4]]]
        mine = d["overdue"] + [t for t in d["tasks"] if t not in d["overdue"]]
        if mine:
            lines += ["", "*📌 עלייך:*", *[("⚠️ " if t in d["overdue"] else "• ") + label(t, 60) for t in mine[:4]]]
        if d["finance"]:
            lines.append(f"\n💰 {len(d['finance'])} פריטים כספיים פתוחים בפרויקט")
        over = self._rounds_over(p, d["rounds"])
        if over:
            lines.append("⚠️ סבבי תיקונים מעבר לחוזה: " + ", ".join(over))
        if len(lines) == 3:
            lines += ["", "✅ אין פריטים פתוחים בפרויקט - אפשר להתמקד בהתקדמות."]
        lines += ["", "אחרי הפגישה: *סיכום פגישה* ומה סוכם (אפשר בהקלטה) - ואסדר החלטות, שינויים ומשימות."]
        items = [["📁 כרטיס הפרויקט", "project_open", {"project_id": pid}],
                 ["📐 רשימה לאוטוקאד", "show", {"spec": {"view": "autocad", "project_id": pid}}]]
        return "\n".join(lines), items

    @staticmethod
    def _rounds_over(p: dict, rounds: list[dict]) -> list[str]:
        limit = p.get("max_revision_rounds") if p else None
        if not limit:
            return []
        counts: dict[str, int] = {}
        for r in rounds:
            counts[r["plan_set"]] = max(counts.get(r["plan_set"], 0), r["round_no"])
        return [f"{k} {v}/{limit}" for k, v in counts.items() if v > limit]

    def tick(self) -> int:
        """Prep pages from the evening before, a nudge for a summary after the meeting (idempotent)."""
        if not self.notifier or not self.settings.get("meeting_prep_enabled"):
            return 0
        now = now_ts()
        n = 0
        for mt in self.upcoming():
            pid = mt["project_id"]
            if not pid:
                continue
            key = f"{mt['src']}:{mt['id']}:{mt['start']}"
            if now >= self.prep_at(mt["start"]) and now < mt["start"] - 45 * 60:
                text, items = self.prep(mt)
                if self.notifier.add("meeting_prep", text, f"meeting_prep:{key}", level="normal",
                                     data={"items": items}):
                    n += 1
            if mt["end"] + 20 * 60 <= now <= mt["end"] + 6 * 3600 and not self._summarized_since(pid, mt["start"]):
                p = self.projects.get(pid) or {"name": ""}
                if self.notifier.add(
                        "meeting_after",
                        f"🎙️ איך הייתה הפגישה *{mt['title']}* ({p['name']})?\n"
                        "שלחי הקלטה או הודעה שמתחילה ב*סיכום פגישה* - ואסדר החלטות, שינויים למשימות ולתוכניות.",
                        f"meeting_after:{key}", level="normal",
                        data={"items": [["📁 כרטיס הפרויקט", "project_open", {"project_id": pid}]]}):
                    n += 1
        return n

    def _summarized_since(self, pid: int, ts: int) -> bool:
        return bool(self.db.one("SELECT 1 FROM meeting_notes WHERE project_id = ? AND created_at >= ?", (pid, ts - 3600)))

    # -- summaries --------------------------------------------------------------------------
    def create(self, raw: str) -> int | None:
        header, body = split_header(raw)
        data = parse(body)
        if not any(data[k] for k, _ in SECTIONS):
            return None
        pid = self.projects.match_text(f"{header} {body}")
        who = re.sub(r"^(?:עם|של|ב)\s+", "", header).strip()
        title = ("פגישה " + header) if header else "פגישה"
        data["with"] = re.split(r"\s*[-,·|]\s*", who)[0] if who else ""
        now = now_ts()
        cur = self.db.execute(
            "INSERT INTO meeting_notes(project_id, title, summary, data, status, created_at) VALUES (?,?,?,?, 'draft', ?)",
            (pid, short(title, 80), body[:4000], json.dumps(data, ensure_ascii=False), now))
        return cur.lastrowid

    def get(self, nid: int) -> dict | None:
        r = self.db.one("SELECT * FROM meeting_notes WHERE id = ?", (nid,))
        if not r:
            return None
        d = dict(r)
        try:
            d["data"] = json.loads(d["data"] or "{}")
        except ValueError:
            d["data"] = {}
        return d

    def set_project(self, nid: int, pid: int | None) -> None:
        self.db.execute("UPDATE meeting_notes SET project_id = ? WHERE id = ? AND status = 'draft'", (pid, nid))

    def discard(self, nid: int) -> bool:
        return self.db.execute("UPDATE meeting_notes SET status = 'discarded' WHERE id = ? AND status = 'draft'",
                               (nid,)).rowcount == 1

    def apply(self, nid: int) -> dict:
        """The owner confirmed: decisions, plan changes, tasks and open questions go into the system."""
        n = self.get(nid)
        if not n or n["status"] != "draft":
            return {}
        if not self.db.execute("UPDATE meeting_notes SET status = 'applied' WHERE id = ? AND status = 'draft'",
                               (nid,)).rowcount:
            return {}
        data, pid, ts = n["data"], n["project_id"], n["created_at"]
        by = "פגישה" + (f" עם {data['with']}" if data.get("with") else "")
        counts = {"decisions": 0, "changes": 0, "me": 0, "them": 0, "questions": 0}
        for i, d in enumerate(data.get("decisions", [])):
            m = SimpleNamespace(chat_jid=OWNER_NOTES, who=by, id=f"meeting:{nid}:d{i}", ts=ts)
            self.design._insert_decision(pid, m, _subject(d["text"], d.get("item", "")), d["text"],
                                         "selection" if d.get("item") else "decision", "approved")
            counts["decisions"] += 1
        for i, q in enumerate(data.get("questions", [])):
            m = SimpleNamespace(chat_jid=OWNER_NOTES, who=by, id=f"meeting:{nid}:q{i}", ts=ts)
            self.design._insert_decision(pid, m, _subject(q["text"], q.get("item", "")), q["text"], "decision", "pending")
            counts["questions"] += 1
        for i, c in enumerate(data.get("changes", [])):
            cur = self.db.execute(
                "INSERT OR IGNORE INTO design_changes(project_id, chat_jid, space, plan_set, item, request, requested_by, "
                "requested_at, source_message_id, status, origin, confidence, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?, 'approved', 'meeting', 0.9, ?, ?)",
                (pid, OWNER_NOTES, c.get("space", ""), c.get("plan_set", "") if c.get("plan_set") != "כללי" else "",
                 c["item"], short(c["text"], 500), by, ts, f"meeting:{nid}:c{i}", now_ts(), now_ts()))
            if cur.rowcount:
                counts["changes"] += 1
                if pid:  # what was agreed in the meeting replaces earlier open requests about the same item
                    self.db.execute(
                        "UPDATE design_changes SET status = 'superseded', updated_at = ? WHERE project_id = ? AND item = ? "
                        "AND id != ? AND status IN ('requested','needs_clarification') AND requested_at <= ? "
                        "AND (space = '' OR ? = '' OR space = ?)",
                        (now_ts(), pid, c["item"], cur.lastrowid, ts, c.get("space", ""), c.get("space", "")))
        p = self.projects.get(pid) if pid else None
        client = self.projects.client_chat(pid) if pid else ""
        for i, t in enumerate(data.get("me", [])):
            tid, _ = self.tasks.create(short(t["text"], 120), "task", origin="manual", confidence=1.0,
                                       due_at=self._due(t["text"], ts), dedupe_key=f"meeting:{nid}:m{i}", merge=False,
                                       project=p["name"] if p else "", domain="business")
            self._link_task(tid, pid)
            counts["me"] += 1
        for i, t in enumerate(data.get("them", [])):
            tid, _ = self.tasks.create(short(t["text"], 120), "client_wait", origin="manual", confidence=1.0,
                                       person_name=t.get("who", ""), chat_jid=client,
                                       chat_name=self.store.chat_name(client) if client else "",
                                       due_at=self._due(t["text"], ts), dedupe_key=f"meeting:{nid}:t{i}", merge=False,
                                       project=p["name"] if p else "", domain="business")
            self._link_task(tid, pid)
            counts["them"] += 1
        return counts

    def _due(self, text: str, ts: int) -> int | None:
        """Only an explicit date in the owner's words - never a guess."""
        if not EXPLICIT_DATE.search(text):
            return None
        w = parse_when(text, to_local(ts, self.tz))
        return int(w.dt.timestamp()) if w else None

    def _link_task(self, tid: int, pid: int | None) -> None:
        if pid:
            self.db.execute("UPDATE tasks SET project_id = ? WHERE id = ?", (pid, tid))

    def client_text(self, nid: int) -> str:
        n = self.get(nid)
        if not n:
            return ""
        data = n["data"]
        first = (data.get("with") or "").split(" ")[0]
        lines = [f"היי{(' ' + first) if first else ''} 🙂", "תודה על הפגישה! סיכום קצר:"]
        for key, title in CLIENT_SECTIONS:
            rows = data.get(key) or []
            if rows:
                lines += ["", title, *[f"• {short(r['text'], 160)}" for r in rows[:8]]]
        lines += ["", "אם פספסתי משהו - כתבו לי 🙏"]
        return "\n".join(lines)
