"""Design work: change requests, contradictions, revision rounds, approvals, decisions, AutoCAD list.

Rule-based and conservative. A change request needs a change word AND a design item ("ארון",
"ספוטים", "אריח"...). Two requests contradict only when they are about the same item (and space,
when both name one) and go in opposite directions ("להגביה" / "להנמיך") or give different numbers
for the same measure ("גובה 220" / "גובה 240"). A contradiction is reported as a question to the
owner, never resolved by itself. Rounds are counted per plan delivery the owner sends (files within
12 hours = one round), not per message; going past the rounds agreed in the contract is reported
as a *possible* overrun, never as a breach.
"""

from __future__ import annotations

import re

from .extraction import short
from .timeutil import now_ts

SPACES = ["חדר הורים", "יחידת הורים", "חדר שינה", "חדר ילדים", "חדר רחצה", "חדר עבודה", "חדר כביסה", "פינת אוכל",
          "מטבח", "סלון", "אמבטיה", "מקלחת", "שירותים", "מרפסת", "כניסה", "מבואה", "מסדרון", "ממ\"ד", "ממד", "גינה",
          "מרתף", "עליית גג", "לובי"]
# form -> canonical item (longer forms first)
ITEM_FORMS = {
    "ארון אמבטיה": "ארון אמבטיה", "ארון קיר": "ארון קיר", "ארונות": "ארון", "ארון": "ארון",
    "גוף תאורה": "גוף תאורה", "גופי תאורה": "גוף תאורה", "פס לד": "פס לד", "תאורה": "תאורה", "ספוטים": "ספוט",
    "ספוט": "ספוט", "מנורה": "מנורה", "מנורות": "מנורה", "נברשת": "נברשת", "שקעים": "שקע", "שקע": "שקע",
    "מתגים": "מתג", "מתג": "מתג", "אריחים": "אריח", "אריח": "אריח", "ריצוף": "ריצוף", "פרקט": "פרקט",
    "חיפוי": "חיפוי", "טפט": "טפט", "צבע": "צבע", "מחיצה": "מחיצה", "תקרה": "תקרה", "גבס": "גבס",
    "משטח": "משטח", "חזיתות": "חזית", "חזית": "חזית", "ידיות": "ידית", "ידית": "ידית", "מדפים": "מדף",
    "מדף": "מדף", "נישה": "נישה", "דלתות": "דלת", "דלת": "דלת", "חלונות": "חלון", "חלון": "חלון",
    "וילונות": "וילון", "וילון": "וילון", "כיור": "כיור", "ברז": "ברז", "אסלה": "אסלה", "מקלחון": "מקלחון",
    "מראה": "מראה", "ספה": "ספה", "שולחן": "שולחן", "כיסאות": "כיסא", "כיסא": "כיסא", "מיטה": "מיטה",
    "קומודה": "קומודה", "ספרייה": "ספרייה", "ספריה": "ספרייה", "מזנון": "מזנון", "פרגולה": "פרגולה",
    "מעקה": "מעקה", "מדרגות": "מדרגות", "דלפק": "דלפק", "אי": "אי", "כיריים": "כיריים", "תנור": "תנור",
    "מקרר": "מקרר", "מדיח": "מדיח", "נגרות": "נגרות", "קרמיקה": "קרמיקה", "שיש": "שיש", "קיר": "קיר",
}
_ITEM_RE = re.compile(r"(?<![֐-׿])(?:ה|ו|ב|ל|וה|שה|מה)?(" + "|".join(
    sorted((re.escape(k) for k in ITEM_FORMS), key=len, reverse=True)) + r")(?![֐-׿])")
_SPACE_RE = re.compile(r"(?<![֐-׿])(?:ה|ב|ל|וה|שב|מה)?(" + "|".join(
    sorted((re.escape(s) for s in SPACES), key=len, reverse=True)) + r")(?![֐-׿])")

PLAN_SETS = {
    "תאורה": r"תאורה|lighting", "חשמל": r"חשמל|electric", "אינסטלציה": r"אינסטלציה|plumbing",
    "ריצוף": r"ריצוף|flooring", "נגרות": r"נגרות|carpentry|millwork", "תקרות": r"תקרות|גבס|ceiling",
    "העמדה": r"העמדה|ריהוט|layout|furniture", "חיפויים": r"חיפוי|חיפויים", "מטבח": r"מטבח|kitchen",
    "פריסות": r"פריסות|פריסה|elevation", "מיזוג": r"מיזוג|hvac", "הריסה ובנייה": r"הריסה|בנייה|בניה|מחיצות",
}

CHANGE = re.compile(
    r"(לשנות|שנו|תשני|תשנו|נשנה|שינוי|במקום|להזיז|להעביר את|להגביה|להנמיך|להגדיל|להקטין|להרחיב|לצמצם|להצר|להוסיף|"
    r"תוסיפי|להוריד|תורידי|לבטל|להחליף|תחליפי|נחליף|נעדיף|מעדיפה|מעדיף|מעדיפים|אני רוצה ש|רוצים ש|בעצם|לא אוהב|"
    r"לא אוהבת|לא מתחבר|לא מתחברת|יותר גבוה|יותר נמוך|יותר רחב|יותר צר|יותר בהיר|יותר כהה|גבוה יותר|נמוך יותר|"
    r"רחב יותר|צר יותר|בהיר יותר|כהה יותר|גדול יותר|קטן יותר)")
AXES = [
    ("גובה", r"להגביה|יותר גבוה|גבוה יותר|להעלות", r"להנמיך|יותר נמוך|נמוך יותר"),
    ("גודל", r"להגדיל|יותר גדול|גדול יותר", r"להקטין|יותר קטן|קטן יותר"),
    ("רוחב", r"להרחיב|יותר רחב|רחב יותר", r"לצמצם|להצר|יותר צר|צר יותר"),
    ("קיום", r"להוסיף|תוסיפי|נוסיף", r"להוריד|תורידי|לבטל|בלי|לוותר על"),
    ("גוון", r"בהיר|לבן|להבהיר", r"כהה|שחור|להכהות"),
    ("צד", r"ימין|ימנית|ימני", r"שמאל|שמאלית|שמאלי"),
]
MEASURE = re.compile(r"(גובה|רוחב|עומק|אורך|מידה|מידות)\D{0,25}?(\d{2,4}(?:\.\d)?)\s*(?:ס\"?מ|סמ|cm|מ\"?מ|mm)?")
NUMBER_UNIT = re.compile(r"(\d{2,4}(?:\.\d)?)\s*(?:ס\"?מ|סמ|cm)")
DECIDE = re.compile(r"(בחרנו|בוחרים ב|הולכים על|הלכנו על|החלטנו|סגרנו על|מחליטים|נלך על|נבחר|סיכמנו|מסכמים|"
                    r"אנחנו על|תזמיני את|מאשרים את|מאשרת את|מאשר את)")
APPROVE = re.compile(r"(מאשר|מאשרת|מאשרים|אושר|מאושר|סגרנו|מעולה,? מתקדמים|אפשר להתקדם|יאללה מתקדמים|approved|"
                     r"מקובל|מקובלת)")
FINAL = re.compile(r"(סופי|סופית|אישור סופי|לביצוע|יוצאים לביצוע|אפשר להתחיל לבנות|final)")
PLAN_FILE = re.compile(r"(תוכנית|תכנית|תוכניות|תכניות|גרמושקה|הדמיה|הדמיות|plan|dwg|layout|פריסה|פריסות|חתך|חזית)",
                       re.IGNORECASE)
ROUND_GAP = 12 * 3600
CONTRA_WINDOW = 180 * 86400
STATUS_HE = {"requested": "ממתין לאישורך", "approved": "מאושר לביצוע", "done": "בוצע", "superseded": "הוחלף",
             "rejected": "נדחה", "needs_clarification": "דורש בירור"}


def item_of(text: str) -> str:
    m = _ITEM_RE.search(text or "")
    return ITEM_FORMS[m.group(1)] if m else ""


def space_of(text: str) -> str:
    m = _SPACE_RE.search(text or "")
    return m.group(1) if m else ""


def item_subject(text: str) -> str:
    """"אריח באמבטיה": what a decision is about - a later decision on the same subject replaces it."""
    item = item_of(text)
    if not item:
        return ""
    space = space_of(text)
    return f"{item} ב{space}" if space else item


def plan_set_of(text: str) -> str:
    for name, rx in PLAN_SETS.items():
        if re.search(rx, text or "", re.IGNORECASE):
            return name
    return ""


def directions(text: str) -> dict[str, int]:
    out = {}
    for axis, up, down in AXES:
        u, d = re.search(up, text), re.search(down, text)
        if u and not d:
            out[axis] = 1
        elif d and not u:
            out[axis] = -1
    return out


def measures(text: str) -> dict[str, float]:
    out = {}
    for m in MEASURE.finditer(text or ""):
        key = "מידה" if m.group(1) in ("מידה", "מידות") else m.group(1)
        out[key] = float(m.group(2))
    if not out:
        nums = NUMBER_UNIT.findall(text or "")
        if len(nums) == 1:
            out["מידה"] = float(nums[0])
    return out


def conflict(a: str, b: str) -> str:
    """Why two requests about the same item disagree, or ""."""
    da, db_ = directions(a), directions(b)
    for axis in da:
        if axis in db_ and da[axis] != db_[axis]:
            return axis
    ma, mb = measures(a), measures(b)
    for k in ma:
        if k in mb and abs(ma[k] - mb[k]) >= 1:
            return k
    return ""


class Design:
    def __init__(self, db, perms, store, projects, tz):
        self.db = db
        self.perms = perms
        self.store = store
        self.projects = projects
        self.tz = tz
        self.notifier = None  # set by the agent service

    # -- per message (called by the extractor) -------------------------------------------------
    def process(self, m, text: str) -> None:
        if not text and not m.filename:
            return
        if self.projects.domains and self.projects.domains.domain_of(m.chat_jid) == "personal":
            return
        pid = self.projects.project_for(m.chat_jid, f"{text} {m.filename or ''}")
        if m.is_from_me:
            if m.media_type in ("document", "image") and (PLAN_FILE.search(f"{m.filename} {text}") or
                                                          plan_set_of(m.filename or "")):
                self._round(m, text, pid)
            if DECIDE.search(text or ""):
                self._decision(m, text, pid)
            return
        # in groups, approvals, changes and decisions count only when the group is linked to a project
        # or the owner is addressed
        if m.is_group and not (m.mentions_me or self._addressed(m)) and not pid:
            return
        if text and APPROVE.search(text) and self._approve_round(m, text, pid):
            return
        if text and DECIDE.search(text):
            self._decision(m, text, pid)
        if text and item_of(text) and (CHANGE.search(text) or measures(text)):
            self._change(m, text, pid)

    def _addressed(self, m) -> bool:
        return bool(m.quoted_id)

    # -- rounds -------------------------------------------------------------------------
    def _round(self, m, text: str, pid: int | None) -> None:
        if not pid:
            return
        plan_set = plan_set_of(f"{m.filename} {text}") or "כללי"
        last = self.db.one("SELECT * FROM plan_rounds WHERE project_id = ? AND plan_set = ? ORDER BY round_no DESC LIMIT 1",
                           (pid, plan_set))
        if last and m.ts - last["delivered_at"] < ROUND_GAP and not last["approved_at"]:
            return  # more files of the same delivery
        n = (last["round_no"] if last else 0) + 1
        self.db.execute(
            "INSERT INTO plan_rounds(project_id, plan_set, round_no, chat_jid, delivered_at, delivered_message_id, "
            "filename) VALUES (?,?,?,?,?,?,?)", (pid, plan_set, n, m.chat_jid, m.ts, m.id, m.filename or ""))
        p = self.projects.get(pid)
        limit = p.get("max_revision_rounds") if p else None
        if limit and n > limit and self.notifier and now_ts() - m.ts < 7 * 86400:
            self.notifier.add(
                "scope_rounds", f"🔁 *{p['name']}*: נשלח סבב {n} של {plan_set} - בחוזה סוכמו {limit} סבבים.\n"
                                "ייתכן שכדאי לדבר על תוספת לפני הסבב הבא.",
                f"scope_rounds:{pid}:{plan_set}:{n}", level="normal", chat_jid=m.chat_jid)

    def _approve_round(self, m, text: str, pid: int | None) -> bool:
        r = self.db.one("SELECT * FROM plan_rounds WHERE chat_jid = ? AND approved_at IS NULL AND delivered_at <= ? "
                        "AND delivered_at > ? ORDER BY delivered_at DESC LIMIT 1", (m.chat_jid, m.ts, m.ts - 30 * 86400))
        if not r:
            return False
        final = 1 if FINAL.search(text) else 0
        self.db.execute("UPDATE plan_rounds SET approved_at = ?, approved_message_id = ?, final = ? WHERE id = ?",
                        (m.ts, m.id, final, r["id"]))
        subject = f"אישור {r['plan_set']}" + (" - סופי" if final else f" (סבב {r['round_no']})")
        self._insert_decision(r["project_id"], m, subject, text, "approval", "approved")
        return True

    # -- decisions -------------------------------------------------------------------------
    def _decision(self, m, text: str, pid: int | None) -> None:
        subject = item_subject(text)
        if not subject:
            after = DECIDE.split(text, 1)[-1]
            subject = " ".join(re.findall(r"[֐-׿A-Za-z0-9'\"]+", after)[:3])
        if not subject:
            return
        self._insert_decision(pid, m, subject, text, "selection" if item_of(text) else "decision", "approved")

    def _insert_decision(self, pid, m, subject: str, text: str, kind: str, status: str) -> None:
        cur = self.db.execute(
            "INSERT OR IGNORE INTO decisions(project_id, chat_jid, subject, text, kind, status, decided_by, "
            "source_message_id, ts, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (pid, m.chat_jid, subject, short(text, 400), kind, status, m.who, m.id, m.ts, now_ts()))
        if not cur.rowcount:
            return
        new_id = cur.lastrowid
        scope = ("project_id = ?", pid) if pid else ("chat_jid = ?", m.chat_jid)
        self.db.execute(f"UPDATE decisions SET status = 'superseded', superseded_by = ? WHERE {scope[0]} AND subject = ? "
                        "AND id != ? AND status = 'approved' AND ts <= ?", (new_id, scope[1], subject, new_id, m.ts))

    # -- change requests ------------------------------------------------------------------
    def _change(self, m, text: str, pid: int | None) -> None:
        item, space = item_of(text), space_of(text)
        plan_set = plan_set_of(text)
        rnd = None
        if pid:
            rnd = self.db.one("SELECT id FROM plan_rounds WHERE project_id = ? AND delivered_at <= ? "
                              + ("AND plan_set = ? " if plan_set else "") + "ORDER BY delivered_at DESC LIMIT 1",
                              (pid, m.ts, plan_set) if plan_set else (pid, m.ts))
        after = None
        if pid:
            after = self.db.one(
                "SELECT plan_set, approved_at FROM plan_rounds WHERE project_id = ? AND final = 1 AND approved_at <= ? "
                + ("AND (plan_set = ? OR plan_set = 'כללי') " if plan_set else "") + "ORDER BY approved_at DESC LIMIT 1",
                (pid, m.ts, plan_set) if plan_set else (pid, m.ts))
        ts = now_ts()
        cur = self.db.execute(
            "INSERT OR IGNORE INTO design_changes(project_id, chat_jid, space, plan_set, item, request, requested_by, "
            "requested_at, source_message_id, round_id, after_approval, scope_risk, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (pid, m.chat_jid, space, plan_set, item, short(text, 500), m.who, m.ts, m.id, rnd["id"] if rnd else None,
             1 if after else 0, f"שינוי אחרי אישור סופי ({after['plan_set']})" if after else "", ts, ts))
        if not cur.rowcount:
            return
        cid = cur.lastrowid
        recent = now_ts() - m.ts < 7 * 86400
        old = self._contradicted(cid, pid, m.chat_jid, item, space, text, m.ts)
        p = self.projects.get(pid) if pid else None
        where = p["name"] if p else self.store.chat_name(m.chat_jid)
        if old:
            self.db.execute("UPDATE design_changes SET contradicts_id = ? WHERE id = ?", (old["id"], cid))
            if self.notifier and recent:
                self.notifier.add(
                    "design_contradiction",
                    f"⚠️ *סתירה אפשרית · {where}*\n{(space + ' · ') if space else ''}*{item}*\n"
                    f"קודם ({old['requested_by']}): \"{short(old['request'], 120)}\"\n"
                    f"עכשיו ({m.who}): \"{short(text, 120)}\"\nמה נכון?",
                    f"contradiction:{cid}", level="high", chat_jid=m.chat_jid,
                    data={"items": [["החדש נכון", "change_resolve", {"change_id": cid, "keep": "new"}],
                                    ["הקודם נכון", "change_resolve", {"change_id": cid, "keep": "old"}],
                                    ["✍️ נסחי שאלת הבהרה", "change_ask", {"change_id": cid}],
                                    ["צריך לברר, אחר כך", "change_resolve", {"change_id": cid, "keep": "ask"}]]})
        elif after and self.notifier and recent:
            self.notifier.add(
                "change_after_approval",
                f"🔁 *שינוי אחרי אישור סופי · {where}*\n{(space + ' · ') if space else ''}*{item}*: \"{short(text, 140)}\"\n"
                f"התוכנית ({after['plan_set']}) כבר אושרה סופית - ייתכן שזו תוספת לעבודה.",
                f"after_approval:{cid}", level="normal", chat_jid=m.chat_jid,
                data={"items": [["✅ לביצוע", "change_set", {"change_id": cid, "status": "approved"}],
                                ["❓ דורש בירור", "change_set", {"change_id": cid, "status": "needs_clarification"}]]})

    def _contradicted(self, cid, pid, chat_jid, item, space, text, ts) -> dict | None:
        scope = ("project_id = ?", pid) if pid else ("chat_jid = ?", chat_jid)
        rows = self.db.query(
            f"SELECT * FROM design_changes WHERE {scope[0]} AND item = ? AND id != ? AND status IN "
            "('requested','approved','needs_clarification') AND requested_at > ? ORDER BY requested_at DESC",
            (scope[1], item, cid, ts - CONTRA_WINDOW))
        for r in rows:
            if space and r["space"] and r["space"] != space:
                continue
            if conflict(r["request"], text):
                return dict(r)
        return None

    # -- owner actions ---------------------------------------------------------------------
    def get(self, cid: int) -> dict | None:
        r = self.db.one(f"SELECT * FROM design_changes d WHERE d.id = ? AND {self.perms.vis('d.chat_jid')}", (cid,))
        return dict(r) if r else None

    def set_status(self, cid: int, status: str) -> None:
        self.db.execute("UPDATE design_changes SET status = ?, updated_at = ? WHERE id = ?", (status, now_ts(), cid))

    def resolve(self, cid: int, keep: str) -> dict | None:
        c = self.get(cid)
        if not c:
            return None
        old = self.get(c["contradicts_id"]) if c["contradicts_id"] else None
        if keep == "new":
            if old:
                self.set_status(old["id"], "superseded")
        elif keep == "old":
            self.set_status(cid, "rejected")
        else:
            self.set_status(cid, "needs_clarification")
            if old:
                self.set_status(old["id"], "needs_clarification")
        if keep != "ask":
            self.db.execute("UPDATE design_changes SET contradicts_id = NULL WHERE id = ?", (cid,))
        return c

    def changes(self, pid: int | None = None, statuses=("requested", "approved", "needs_clarification"),
                limit: int = 100) -> list[dict]:
        marks = ",".join("?" * len(statuses))
        where = [f"d.status IN ({marks})", self.perms.vis("d.chat_jid")]
        params: list = list(statuses)
        if pid is not None:
            where.append("d.project_id = ?")
            params.append(pid)
        return [dict(r) for r in self.db.query(
            f"SELECT d.* FROM design_changes d WHERE {' AND '.join(where)} ORDER BY d.requested_at LIMIT ?",
            (*params, limit))]

    def decisions(self, pid: int | None = None, query: str = "", limit: int = 30) -> list[dict]:
        where = ["d.status IN ('approved','pending')", self.perms.vis("d.chat_jid")]
        params: list = []
        if pid is not None:
            where.append("d.project_id = ?")
            params.append(pid)
        if query:
            where.append("(d.subject LIKE ? OR d.text LIKE ?)")
            params += [f"%{query}%", f"%{query}%"]
        return [dict(r) for r in self.db.query(
            f"SELECT d.* FROM decisions d WHERE {' AND '.join(where)} ORDER BY d.ts DESC LIMIT ?", (*params, limit))]

    def autocad(self, pid: int) -> dict[str, list[dict]]:
        out: dict[str, list[dict]] = {"approved": [], "pending": [], "clarify": []}
        for c in self.changes(pid):
            if c["status"] == "approved":
                out["approved"].append(c)
            elif c["status"] == "needs_clarification" or c["contradicts_id"]:
                out["clarify"].append(c)
            else:
                out["pending"].append(c)
        return out
