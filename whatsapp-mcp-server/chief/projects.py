"""Projects: one file per client job.

* suggested from group names ("פרויקט ...", "דירת ...", "וילה ...", "משפחת ...") and from chats the
  owner marked as a client; a suggestion becomes active only when the owner confirms it
* many chats per project; a supplier who works on several projects is matched per message by the
  project's keywords, otherwise left "not assigned" (never guessed)
* open tasks of a linked chat get the project
* the project card answers "מה נשאר לי לסגור בפרויקט הזה?" from the structured records only, and says
  so plainly when there is not enough information

Every read goes through the permission filter: a hidden chat's messages, tasks and records never
reach a card.
"""

from __future__ import annotations

import json
import re

from .timeutil import now_ts

STAGES = ["פגישת היכרות", "קונספט ותכנון ראשוני", "תוכניות עבודה", "בחירות וחומרים", "ביצוע", "הלבשה וסטיילינג",
          "מסירה"]
STATUS_HE = {"suggested": "מוצע", "active": "פעיל", "paused": "מושהה", "done": "הסתיים", "rejected": "לא פרויקט"}

NAME_HINT = re.compile(r"(?:^|[\s\-|:])(פרויקט|פרוייקט|דירת|בית|וילה|פנטהאוז|פנטהאוס|שיפוץ|משרדי|קליניקת|חנות|"
                       r"מסעדת|דופלקס|קוטג'?)\s", re.IGNORECASE)
FAMILY = re.compile(r"(משפחת\s+[֐-׿A-Za-z'\-]+)")
NOT_PROJECT = re.compile(r"(גן|גנון|הורים|כיתה|משפחה|חברים|חברות|שכנים|ועד|בית ספר|בניין|קניות|ספורט|יוגה)")
EMOJI = re.compile(r"[\U0001F000-\U0001FFFF☀-➿️]")
STOP = {"פרויקט", "פרוייקט", "דירת", "דירה", "בית", "משפחת", "של", "את", "עם", "-", "ב", "ה"}


def clean_name(name: str) -> str:
    n = EMOJI.sub("", name or "").strip(" -|:·")
    return re.sub(r"\s+", " ", n)[:60]


def keywords_of(*texts: str) -> list[str]:
    out: list[str] = []
    for t in texts:
        for w in re.findall(r"[֐-׿A-Za-z0-9'\-]{2,}", t or ""):
            w = w.strip("'-")
            if len(w) >= 2 and w not in STOP and w not in out:
                out.append(w)
    return out[:12]


class Projects:
    def __init__(self, db, perms, store, domains, tasks):
        self.db = db
        self.perms = perms
        self.store = store
        self.domains = domains
        self.tasks = tasks
        self.notifier = None  # set by the agent service

    # -- records ------------------------------------------------------------------------
    def get(self, pid: int) -> dict | None:
        r = self.db.one("SELECT * FROM projects WHERE id = ?", (pid,))
        return dict(r) if r else None

    def create(self, name: str, client_name: str = "", status: str = "active", origin: str = "manual",
               chat_jid: str = "", link_status: str = "confirmed", reason: str = "") -> int:
        name = clean_name(name)
        ts = now_ts()
        cur = self.db.execute(
            "INSERT INTO projects(name, client_name, keywords, status, origin, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (name, client_name, json.dumps(keywords_of(name, client_name), ensure_ascii=False), status, origin, ts, ts))
        pid = cur.lastrowid
        if chat_jid:
            self.link(pid, chat_jid, link_status, reason)
        return pid

    def link(self, pid: int, chat_jid: str, status: str = "confirmed", reason: str = "") -> None:
        self.db.execute(
            "INSERT INTO project_chats(project_id, chat_jid, status, reason, created_at) VALUES (?,?,?,?,?) "
            "ON CONFLICT(project_id, chat_jid) DO UPDATE SET status = excluded.status",
            (pid, chat_jid, status, reason, now_ts()))
        if status == "confirmed":
            self.assign_tasks(chat_jid)

    def set_status(self, pid: int, status: str) -> None:
        self.db.execute("UPDATE projects SET status = ?, updated_at = ? WHERE id = ?", (status, now_ts(), pid))
        if status == "active":
            self.db.execute("UPDATE project_chats SET status = 'confirmed' WHERE project_id = ? AND status = 'suggested'",
                            (pid,))
            for r in self.db.query("SELECT chat_jid FROM project_chats WHERE project_id = ?", (pid,)):
                self.assign_tasks(r["chat_jid"])
        elif status == "rejected":
            self.db.execute("UPDATE project_chats SET status = 'rejected' WHERE project_id = ?", (pid,))

    def set_stage(self, pid: int, stage: str) -> None:
        self.db.execute("UPDATE projects SET stage = ?, stage_source = 'owner', updated_at = ? WHERE id = ?",
                        (stage, now_ts(), pid))

    def set_rounds(self, pid: int, n: int | None) -> None:
        self.db.execute("UPDATE projects SET max_revision_rounds = ?, updated_at = ? WHERE id = ?", (n, now_ts(), pid))

    def find(self, query: str, statuses=("active", "suggested", "paused")) -> list[dict]:
        q = (query or "").strip().strip('"\'')
        q = re.sub(r"^(?:ה)?(?:פרויקט|פרוייקט)\s+", "", q)
        if not q:
            return []
        marks = ",".join("?" * len(statuses))
        rows = [dict(r) for r in self.db.query(
            f"SELECT * FROM projects WHERE status IN ({marks}) AND (name LIKE ? OR client_name LIKE ? OR keywords LIKE ?) "
            "ORDER BY status = 'active' DESC, updated_at DESC LIMIT 8", (*statuses, f"%{q}%", f"%{q}%", f"%{q}%"))]
        exact = [r for r in rows if r["name"] == q or r["client_name"] == q]
        return exact or rows

    def list(self, statuses=("active", "suggested", "paused")) -> list[dict]:
        marks = ",".join("?" * len(statuses))
        return [dict(r) for r in self.db.query(
            f"SELECT * FROM projects WHERE status IN ({marks}) ORDER BY status = 'active' DESC, updated_at DESC",
            statuses)]

    def chats(self, pid: int, include_suggested: bool = True) -> list[str]:
        sts = ("confirmed", "suggested") if include_suggested else ("confirmed",)
        return [r["chat_jid"] for r in self.db.query(
            f"SELECT pc.chat_jid FROM project_chats pc WHERE pc.project_id = ? AND pc.status IN ({','.join('?' * len(sts))}) "
            f"AND {self.perms.vis('pc.chat_jid')}", (pid, *sts))]

    # -- which project a message belongs to ------------------------------------------------
    def project_for(self, chat_jid: str, text: str = "") -> int | None:
        """The chat's only active project; with several, the one whose keywords appear in the text
        (exactly one), else None - never a guess."""
        if not chat_jid:
            return None
        rows = self.db.query(
            "SELECT p.id, p.keywords FROM project_chats pc JOIN projects p ON p.id = pc.project_id "
            "WHERE pc.chat_jid = ? AND pc.status = 'confirmed' AND p.status = 'active'", (chat_jid,))
        if len(rows) == 1:
            return rows[0]["id"]
        if not rows or not text:
            return None
        hits = [r["id"] for r in rows if any(k in text for k in json.loads(r["keywords"] or "[]") if len(k) >= 3)]
        return hits[0] if len(hits) == 1 else None

    def match_text(self, text: str) -> int | None:
        """The one active project whose name, client or keywords appear in free text, else None."""
        t = text or ""
        if not t.strip():
            return None
        hits = []
        for r in self.db.query("SELECT id, name, client_name, keywords FROM projects WHERE status = 'active'"):
            name = re.sub(r"^(?:פרויקט|פרוייקט)\s+", "", r["name"] or "")
            words = [w for w in json.loads(r["keywords"] or "[]") if len(w) >= 3]
            if (name and name in t) or (r["client_name"] and len(r["client_name"]) >= 3 and r["client_name"] in t) \
                    or any(re.search(r"(?:^|[\s,.:;\-(])(?:[הבלומש]|מה)?" + re.escape(w) + r"(?=$|[\s,.:;\-)?!])", t)
                           for w in words):
                hits.append(r["id"])
        return hits[0] if len(hits) == 1 else None

    def client_chat(self, pid: int) -> str:
        """Where a message to the client goes: a confirmed chat marked as the client, else the project's only
        private chat, else its only group. "" when it is not clear."""
        jids = self.chats(pid, include_suggested=False)
        if not jids:
            return ""
        if self.domains:
            clients = [j for j in jids if (self.domains.profile(j) or {}).get("role") == "client"]
            if len(clients) == 1:
                return clients[0]
        private = [j for j in jids if not j.endswith("@g.us")]
        groups = [j for j in jids if j.endswith("@g.us")]
        if len(private) == 1 and not groups:
            return private[0]
        if len(groups) == 1:
            return groups[0]
        return ""

    def assign_tasks(self, chat_jid: str | None = None) -> int:
        """Open tasks without a project get their chat's project (or the one their words name)."""
        where = "t.project_id IS NULL AND t.chat_jid IS NOT NULL AND t.chat_jid != '' AND t.status NOT IN " \
                "('done','dismissed','cancelled')"
        params: tuple = ()
        if chat_jid:
            where += " AND t.chat_jid = ?"
            params = (chat_jid,)
        n = 0
        for t in self.db.query(f"SELECT t.id, t.chat_jid, t.title, t.quote, t.project FROM tasks t WHERE {where} "
                               "AND t.chat_jid IN (SELECT chat_jid FROM project_chats WHERE status = 'confirmed')", params):
            pid = self.project_for(t["chat_jid"], f"{t['title']} {t['quote'] or ''}")
            if pid:
                p = self.get(pid)
                self.db.execute("UPDATE tasks SET project_id = ?, project = CASE WHEN project IS NULL OR project = '' "
                                "THEN ? ELSE project END WHERE id = ?", (pid, p["name"] if p else "", t["id"]))
                n += 1
        return n

    # -- suggestions ---------------------------------------------------------------------
    def suggest(self) -> list[int]:
        """New project suggestions from readable group names and client chats (each chat once)."""
        out = []
        rows = self.db.query(
            f"""SELECT c.jid, c.name FROM chats c
                WHERE {self.perms.vis('c.jid')} AND c.name IS NOT NULL AND c.name != ''
                  AND c.jid NOT IN (SELECT chat_jid FROM project_chats)
                  AND c.jid NOT IN (SELECT chat_jid FROM chat_profile WHERE domain = 'personal')
                  AND NOT EXISTS (SELECT 1 FROM kv WHERE key = 'project_seen:' || c.jid)
                LIMIT 200""")
        for r in rows:
            jid, name = r["jid"], clean_name(r["name"])
            self.db.kv_set("project_seen:" + jid, 1)
            prof = self.domains.profile(jid) if self.domains else {"domain": "unknown", "role": ""}
            is_group = jid.endswith("@g.us")
            fam = FAMILY.search(name)
            if prof["domain"] == "personal" or NOT_PROJECT.search(name):
                continue
            if is_group and (NAME_HINT.search(" " + name + " ") or fam):
                reason = "שם הקבוצה"
            elif not is_group and prof.get("role") == "client":
                reason = "צ'אט שסומן כלקוח"
                name = f"פרויקט {name}"
            else:
                continue
            existing = self.find(fam.group(1) if fam else name, statuses=("active", "suggested", "paused", "rejected"))
            if existing and (existing[0]["status"] != "rejected"):
                self.link(existing[0]["id"], jid, "suggested", reason)
                continue
            if existing:
                continue
            pid = self.create(name, client_name=fam.group(1) if fam else "", status="suggested", origin="auto",
                              chat_jid=jid, link_status="suggested", reason=reason)
            out.append(pid)
            if self.notifier:
                self.notifier.add(
                    "project_suggested",
                    f"📁 *זיהיתי פרויקט אפשרי:* {name}\n({reason}: {clean_name(r['name'])})",
                    f"project_suggested:{pid}", level="normal", chat_jid=jid,
                    data={"items": [["✅ כן, זה פרויקט", "project_status", {"project_id": pid, "status": "active"}],
                                    ["❌ לא פרויקט", "project_status", {"project_id": pid, "status": "rejected"}]]})
        return out

    # -- the card -----------------------------------------------------------------------
    def card_data(self, pid: int) -> dict:
        """Everything still open in a project, from permission-filtered records only."""
        db, vis = self.db, self.perms.vis
        chats = self.chats(pid)
        marks = ",".join("?" * len(chats)) or "''"
        open_tasks = self.tasks.list(project_id=pid, limit=200, include_snoozed=True)
        waiting = [t for t in open_tasks if t.kind == "client_wait"]
        mine = [t for t in open_tasks if t.kind != "client_wait"]
        blocked = [t for t in open_tasks if t.status == "blocked"]
        now = now_ts()
        overdue = [t for t in open_tasks if t.due_at and t.due_at < now]
        changes = [dict(r) for r in db.query(
            f"SELECT * FROM design_changes d WHERE d.project_id = ? AND d.status IN ('requested','approved',"
            f"'needs_clarification') AND {vis('d.chat_jid')} ORDER BY d.requested_at", (pid,))]
        decisions_pending = [dict(r) for r in db.query(
            f"SELECT * FROM decisions d WHERE d.project_id = ? AND d.status = 'pending' AND {vis('d.chat_jid')} "
            "ORDER BY d.ts DESC LIMIT 20", (pid,))]
        decisions = [dict(r) for r in db.query(
            f"SELECT * FROM decisions d WHERE d.project_id = ? AND d.status = 'approved' AND {vis('d.chat_jid')} "
            "ORDER BY d.ts DESC LIMIT 20", (pid,))]
        rounds = [dict(r) for r in db.query(
            f"SELECT * FROM plan_rounds r WHERE r.project_id = ? AND {vis('r.chat_jid')} ORDER BY r.delivered_at",
            (pid,))]
        finance = [dict(r) for r in db.query(
            f"SELECT * FROM finance_items f WHERE f.project_id = ? AND f.status = 'open' AND {vis('f.chat_jid')} "
            "ORDER BY f.ts DESC LIMIT 30", (pid,))]
        last_msg = db.scalar(
            f"SELECT MAX(m.ts) FROM messages m WHERE m.chat_jid IN ({marks}) AND {vis('m.chat_jid')}", tuple(chats), 0) \
            if chats else 0
        return {"project": self.get(pid), "chats": chats, "tasks": mine, "waiting": waiting, "blocked": blocked,
                "overdue": overdue, "changes": changes, "decisions_pending": decisions_pending,
                "decisions": decisions, "rounds": rounds, "finance": finance, "last_msg": last_msg or 0}
