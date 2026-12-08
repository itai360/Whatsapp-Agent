"""Documents and the organised knowledge of the studio.

* Every document (and every image whose caption names it) in a readable chat gets a type - quote,
  invoice, contract, plan, render, spec, other - a plan set (חשמל, אינסטלציה ...) and a version, from
  its file name and caption only. Content is never executed; the text of a file is read only by the
  sandboxed extractor (media.py / extract_worker.py).
* `search` looks through what the assistant already organised - decisions, design changes, money items,
  meeting summaries and documents - always through the permission filter, so a hidden chat leaves no trace.
"""

from __future__ import annotations

import re

from .design import plan_set_of

DOC_TYPES = [
    ("invoice", re.compile(r"חשבונית|קבלה|invoice|receipt", re.IGNORECASE)),
    ("quote", re.compile(r"הצעת מחיר|הצעות מחיר|הצ\"מ|הצעה|quote|quotation|proposal|offer", re.IGNORECASE)),
    ("contract", re.compile(r"חוזה|הסכם|contract|agreement", re.IGNORECASE)),
    ("spec", re.compile(r"מפרט|כתב כמויות|spec\b|specification|boq", re.IGNORECASE)),
    ("render", re.compile(r"הדמיה|הדמיות|render|visuali[sz]", re.IGNORECASE)),
    ("plan", re.compile(r"תוכנית|תכנית|תוכניות|תכניות|גרמושק|חתך|חזית|פריסה|פריסות|קונסטרוקציה|plan|layout|"
                        r"\.dwg$|\.dxf$", re.IGNORECASE)),
]
DOC_HE = {"quote": "הצעת מחיר", "invoice": "חשבונית / קבלה", "contract": "חוזה", "plan": "תוכנית", "render": "הדמיה",
          "spec": "מפרט / כתב כמויות", "other": "מסמך"}
DOC_ICON = {"quote": "🧾", "invoice": "💳", "contract": "📜", "plan": "📐", "render": "🖼️", "spec": "📋", "other": "📄"}
DOC_WORDS = {"תוכניות": "plan", "תכניות": "plan", "תוכנית": "plan", "הדמיות": "render", "חוזים": "contract",
             "חשבוניות": "invoice", "מפרטים": "spec", "מסמכים": None, "קבצים": None, "תכנית": "plan", "הדמיה": "render"}
VERSION = re.compile(r"(?:(?<![A-Za-z])v\.?\s?(\d{1,2})(?!\d)|(?:גרסה|גרסא|גירסה|(?<![A-Za-z])ver(?:sion)?)\s*[-_. ]?(\d{1,2})|"
                     r"(?<![A-Za-z])rev\.?\s?([A-Za-z0-9]{1,2})(?![A-Za-z0-9]))", re.IGNORECASE)
TRAILING_V = re.compile(r"[_\- ]0?(\d)(?=\.\w{2,4}$)")  # "מטבח_02.pdf"
FINAL_V = re.compile(r"סופי|סופית|final", re.IGNORECASE)
DOC_EXT = re.compile(r"\.(pdf|docx?|xlsx?|pptx?|dwg|dxf|odt|ods|rtf|txt|csv)$", re.IGNORECASE)
HEB_PREFIX = re.compile(r"^(?:ו?[הבלמש]|ו)(?=[א-ת]{3,})")
STOP = {"של", "על", "את", "עם", "מה", "יש", "לי", "לנו", "גם", "או", "זה", "זו", "כל", "הכל", "בפרויקט", "פרויקט"}


def classify(filename: str, caption: str = "", media_type: str = "document") -> dict | None:
    """{"doc_type", "plan_set", "version"} from a file's name and caption, or None (a plain photo)."""
    name = filename or ""
    text = f"{name} {caption or ''}"
    doc_type = next((t for t, rx in DOC_TYPES if rx.search(name)), "") or \
        next((t for t, rx in DOC_TYPES if rx.search(caption or "")), "")
    if not doc_type and media_type == "document" and plan_set_of(name) and not re.search(r"\.(xlsx?|csv|txt)$", name, re.IGNORECASE):
        doc_type = "plan"  # "חשמל_v3.pdf": a file named after a plan set is a plan
    if not doc_type:
        if media_type == "document" and (DOC_EXT.search(name) or name):
            doc_type = "other"
        else:
            return None
    version = ""
    m = VERSION.search(name) or VERSION.search(caption or "") or (TRAILING_V.search(name) if media_type == "document" else None)
    if m:
        version = next(g for g in m.groups() if g)
    if FINAL_V.search(text):
        version = (version + " " if version else "") + "סופי"
    plan_set = plan_set_of(text) if doc_type in ("plan", "render", "spec") else ""
    return {"doc_type": doc_type, "plan_set": plan_set if plan_set != "כללי" else "", "version": version}


def word_groups(q: str) -> list[list[str]]:
    """Each search word with its form without a Hebrew one-letter prefix (ה, ב, ל, מ, ש, ו)."""
    out: list[list[str]] = []
    for w in re.findall(r"[֐-׿A-Za-z0-9]{2,}", q or ""):
        if w in STOP:
            continue
        g = [w]
        s = HEB_PREFIX.sub("", w)
        if s != w and len(s) >= 2:
            g.append(s)
        if g not in out:
            out.append(g)
    return out[:4]


def stems(q: str) -> list[str]:
    return [x for g in word_groups(q) for x in g][:8]


class Knowledge:
    def __init__(self, db, perms, projects):
        self.db = db
        self.perms = perms
        self.projects = projects

    # -- per message (an extractor analyzer) ------------------------------------------------
    def process(self, m, text: str) -> None:
        if m.media_type not in ("document", "image"):
            return
        info = classify(m.filename, m.content, m.media_type)
        if not info:
            return
        self.db.execute(
            "INSERT OR IGNORE INTO doc_meta(message_id, chat_jid, doc_type, plan_set, version, sender, ts) "
            "VALUES (?,?,?,?,?,?,?)",
            (m.id, m.chat_jid, info["doc_type"], info["plan_set"], info["version"], m.who, m.ts))

    # -- documents ------------------------------------------------------------------------
    def docs(self, pid: int | None = None, doc_type: str | None = None, query: str = "", limit: int = 40) -> list[dict]:
        where = [self.perms.vis("d.chat_jid")]
        params: list = []
        if pid:
            chats = self.projects.chats(pid)
            if not chats:
                return []
            where.append(f"d.chat_jid IN ({','.join('?' * len(chats))})")
            params += chats
        if doc_type:
            where.append("d.doc_type = ?")
            params.append(doc_type)
        for g in word_groups(query)[:3]:  # every word, in any of its forms
            where.append("(" + " OR ".join("(m.filename LIKE ? OR m.content LIKE ? OR d.plan_set LIKE ?)" for _ in g) + ")")
            for w in g:
                params += [f"%{w}%"] * 3
        rows = [dict(r) for r in self.db.query(
            "SELECT d.*, m.filename, m.content AS caption, m.is_from_me FROM doc_meta d JOIN messages m "
            "ON m.id = d.message_id AND m.chat_jid = d.chat_jid WHERE " + " AND ".join(where)
            + " ORDER BY d.ts DESC LIMIT ?", (*params, limit))]
        seen: set = set()
        for r in rows:  # newest first: the first of each kind is the latest version
            key = (r["doc_type"], r["plan_set"], r["chat_jid"] if not pid else "")
            r["latest"] = key not in seen
            seen.add(key)
        return rows

    # -- knowledge search -----------------------------------------------------------------
    def search(self, q: str, pid: int | None = None, limit: int = 12) -> list[dict]:
        words = stems(q)
        if not words:
            return []
        vis = self.perms.vis
        hits: list[dict] = []

        def like(cols: list[str]) -> tuple[str, list]:
            parts, ps = [], []
            for w in words:
                for c in cols:
                    parts.append(f"{c} LIKE ?")
                    ps.append(f"%{w}%")
            return "(" + " OR ".join(parts) + ")", ps

        def scope(alias: str) -> tuple[str, list]:
            return (f" AND {alias}.project_id = ?", [pid]) if pid else ("", [])

        w, ps = like(["d.subject", "d.text"])
        sc, sp = scope("d")
        for r in self.db.query(f"SELECT d.* FROM decisions d WHERE d.status IN ('approved','pending') AND {w} "
                               f"AND {vis('d.chat_jid')}{sc} ORDER BY d.ts DESC LIMIT 30", (*ps, *sp)):
            hits.append({"kind": "decision", "id": r["id"], "project_id": r["project_id"], "ts": r["ts"],
                         "text": r["text"], "title": r["subject"], "status": r["status"], "who": r["decided_by"]})
        w, ps = like(["c.item", "c.space", "c.request"])
        sc, sp = scope("c")
        for r in self.db.query(f"SELECT c.* FROM design_changes c WHERE c.status NOT IN ('superseded','rejected') "
                               f"AND {w} AND {vis('c.chat_jid')}{sc} ORDER BY c.requested_at DESC LIMIT 30", (*ps, *sp)):
            hits.append({"kind": "change", "id": r["id"], "project_id": r["project_id"], "ts": r["requested_at"],
                         "text": r["request"], "title": " ".join(x for x in (r["item"], r["space"]) if x),
                         "status": r["status"], "who": r["requested_by"]})
        w, ps = like(["f.subject", "f.counterparty", "f.quote"])
        sc, sp = scope("f")
        for r in self.db.query(f"SELECT f.* FROM finance_items f WHERE f.status != 'cancelled' AND {w} "
                               f"AND {vis('f.chat_jid')}{sc} ORDER BY f.ts DESC LIMIT 30", (*ps, *sp)):
            hits.append({"kind": "finance", "id": r["id"], "project_id": r["project_id"], "ts": r["ts"],
                         "text": r["quote"] or r["subject"], "title": r["counterparty"] or r["subject"],
                         "status": r["status"], "amount": r["amount"], "fkind": r["kind"]})
        w, ps = like(["n.title", "n.summary"])
        sc, sp = scope("n")
        for r in self.db.query(f"SELECT n.* FROM meeting_notes n WHERE n.status != 'discarded' AND {w}{sc} "
                               "ORDER BY n.created_at DESC LIMIT 20", (*ps, *sp)):
            hits.append({"kind": "meeting", "id": r["id"], "project_id": r["project_id"], "ts": r["created_at"],
                         "text": r["summary"], "title": r["title"], "status": r["status"]})
        for r in self.docs(pid, query=q, limit=10):
            hits.append({"kind": "doc", "id": r["message_id"], "chat_jid": r["chat_jid"], "project_id": pid,
                         "ts": r["ts"], "text": r["caption"] or "", "title": r["filename"] or DOC_HE[r["doc_type"]],
                         "status": "latest" if r["latest"] else "", "doc_type": r["doc_type"]})

        def score(h: dict) -> int:
            blob = f"{h.get('title', '')} {h.get('text', '')}"
            return sum(1 for x in words if x in blob)

        groups = word_groups(q)

        def matched(h: dict) -> int:
            blob = f"{h.get('title', '')} {h.get('text', '')}"
            return sum(1 for g in groups if any(x in blob for x in g))

        need = min(2, len(groups))
        hits = [h for h in hits if matched(h) >= need]
        hits.sort(key=lambda h: (-matched(h), -score(h), -(h["ts"] or 0)))
        return hits[:limit]
