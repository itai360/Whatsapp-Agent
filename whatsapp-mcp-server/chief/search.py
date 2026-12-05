"""Full-text search over messages, voice transcripts and document text.

SQLite FTS5 with the trigram tokenizer, which works for Hebrew (no word
segmentation or stemming needed - "בלוגו" still contains "לוגו"). Results
are always filtered by the chat permission at query time, so a chat hidden
after it was indexed never shows up even before the purge finishes.

Indexing is incremental: a cursor over messages.rowid in the kv table. Edits
and deletions arrive as `message_changed` events and re-index that row.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from .db import Database
from .permissions import Permissions

log = logging.getLogger("chief.search")

STOP_WORDS = set(
    """של את על מה מי איך לי עם זה זו הוא היא אם גם כל יש אני אתה את אנחנו הם הן לא כן או אבל כי רק עוד כבר
    היה הייתה היו להיות שלי שלך שלו שלה אותו אותה אצל בין אל מתי איפה למה כמה האם תמצא תחפש חפש מצא
    the a an of to in on for and or is are was were what who when where how did does do with about from find search
    אמר אמרה אמרו כתב כתבה כתבו ביקש ביקשה ביקשו דיבר דיברה סיפר סיפרה לגבי בנוגע בקשר שאל שאלה עליי עליו עליה
    said wrote asked told regarding""".split()
)
TO_FINAL = {"כ": "ך", "מ": "ם", "נ": "ן", "פ": "ף", "צ": "ץ"}
HEB_PREFIXES = ("וה", "שה", "וב", "ול", "ומ", "וש", "כש", "מה", "בה", "לה", "ו", "ה", "ב", "ל", "מ", "ש", "כ")
_WORD = re.compile(r"[\w֐-׿]+", re.UNICODE)


def _fts_quote(s: str) -> str:
    return '"' + s.replace('"', '""') + '"'


def tokenize_query(q: str) -> list[list[str]]:
    """Return groups of alternative spellings per meaningful word."""
    groups = []
    for w in _WORD.findall(q.lower()):
        if w in STOP_WORDS or len(w) < 2:
            continue
        alts = {w}
        if re.match(r"[֐-׿]", w):
            for p in HEB_PREFIXES:
                if w.startswith(p) and len(w) - len(p) >= 3:
                    alts.add(w[len(p):])
            # plural endings, with the final-letter form of the stem
            # ("דדליינים" -> "דדליינ" -> "דדליין", "מסמכים" -> "מסמך")
            for suf in ("ים", "ות"):
                if w.endswith(suf) and len(w) - 2 >= 3:
                    stem = w[:-2]
                    alts.add(stem)
                    if stem[-1] in TO_FINAL:
                        alts.add(stem[:-1] + TO_FINAL[stem[-1]])
        groups.append(sorted(alts, key=len))
    return groups


@dataclass
class Hit:
    doc_type: str
    ref_id: str
    chat_jid: str
    chat_name: str
    sender_name: str
    ts: int
    snippet: str
    text: str

    def as_dict(self) -> dict:
        return dict(self.__dict__)


class Search:
    def __init__(self, db: Database, perms: Permissions):
        self.db = db
        self.perms = perms

    @property
    def trigram(self) -> bool:
        return self.db.fts_tokenizer.startswith("trigram")

    # -- indexing -----------------------------------------------------------------
    def _doc_text(self, content: str, filename: str, media_type: str) -> str:
        parts = [content or ""]
        if filename:
            parts.append(f"[{media_type or 'file'}: {filename}]")
        return " ".join(p for p in parts if p).strip()

    def _sender(self, r) -> str:
        if r["is_from_me"]:
            return "אני"
        return r["sender_name"] or r["chat_name"] or ""

    def index_new(self, batch: int = 500) -> int:
        cursor = int(self.db.kv_get("search_cursor", 0) or 0)
        total = 0
        while True:
            rows = self.db.query(
                f"""SELECT m.rowid AS rid, m.id, m.chat_jid, m.content, m.filename, m.media_type, m.ts, m.is_from_me,
                           m.sender_name, c.name AS chat_name,
                           {self.perms.vis('m.chat_jid')} AS visible, COALESCE(m.deleted,0) AS deleted
                    FROM messages m LEFT JOIN chats c ON c.jid = m.chat_jid
                    WHERE m.rowid > ? ORDER BY m.rowid LIMIT ?""",
                (cursor, batch),
            )
            if not rows:
                break
            with self.db.tx() as c:
                for r in rows:
                    cursor = r["rid"]
                    if not r["visible"] or r["deleted"]:
                        continue
                    text = self._doc_text(r["content"], r["filename"], r["media_type"])
                    if not text:
                        continue
                    c.execute("DELETE FROM search_fts WHERE doc_type = 'message' AND ref_id = ? AND chat_jid = ?",
                              (r["id"], r["chat_jid"]))
                    c.execute(
                        "INSERT INTO search_fts(text, chat_name, sender_name, doc_type, ref_id, chat_jid, ts) "
                        "VALUES (?, ?, ?, 'message', ?, ?, ?)",
                        (text, r["chat_name"] or "", self._sender(r), r["id"], r["chat_jid"], r["ts"] or 0),
                    )
                    total += 1
            self.db.kv_set("search_cursor", cursor)
            if len(rows) < batch:
                break
        # transcripts / document text finished since the last run
        mcur = int(self.db.kv_get("media_search_cursor", 0) or 0)
        newest = mcur
        for r in self.db.query("SELECT message_id, chat_jid, updated_at FROM media_index WHERE status = 'done' "
                               "AND updated_at >= ? ORDER BY updated_at LIMIT 200", (mcur,)):
            self.index_media(r["message_id"], r["chat_jid"])
            newest = max(newest, (r["updated_at"] or 0) + 1)
            total += 1
        if newest != mcur:
            self.db.kv_set("media_search_cursor", newest)
        return total

    def reindex_message(self, message_id: str, chat_jid: str) -> None:
        self.db.execute("DELETE FROM search_fts WHERE ref_id = ? AND chat_jid = ? AND doc_type = 'message'",
                        (message_id, chat_jid))
        r = self.db.one(
            f"""SELECT m.id, m.chat_jid, m.content, m.filename, m.media_type, m.ts, m.is_from_me, m.sender_name,
                       c.name AS chat_name, {self.perms.vis('m.chat_jid')} AS visible, COALESCE(m.deleted,0) AS deleted
                FROM messages m LEFT JOIN chats c ON c.jid = m.chat_jid WHERE m.id = ? AND m.chat_jid = ?""",
            (message_id, chat_jid),
        )
        if not r or not r["visible"] or r["deleted"]:
            if r and r["deleted"]:
                self.db.execute("DELETE FROM search_fts WHERE ref_id = ? AND chat_jid = ?", (message_id, chat_jid))
                self.db.execute("DELETE FROM media_index WHERE message_id = ? AND chat_jid = ?", (message_id, chat_jid))
            return
        text = self._doc_text(r["content"], r["filename"], r["media_type"])
        if text:
            self.db.execute(
                "INSERT INTO search_fts(text, chat_name, sender_name, doc_type, ref_id, chat_jid, ts) "
                "VALUES (?, ?, ?, 'message', ?, ?, ?)",
                (text, r["chat_name"] or "", self._sender(r), r["id"], r["chat_jid"], r["ts"] or 0),
            )

    def reindex_chat(self, chat_jid: str) -> int:
        """After a chat becomes readable again (hidden -> read_only)."""
        self.db.execute("DELETE FROM search_fts WHERE chat_jid = ?", (chat_jid,))
        ids = self.db.query("SELECT id FROM messages WHERE chat_jid = ?", (chat_jid,))
        for r in ids:
            self.reindex_message(r[0], chat_jid)
        for r in self.db.query("SELECT message_id FROM media_index WHERE chat_jid = ? AND status = 'done'", (chat_jid,)):
            self.index_media(r[0], chat_jid)
        return len(ids)

    def index_media(self, message_id: str, chat_jid: str) -> None:
        r = self.db.one(
            f"""SELECT mi.kind, mi.text, mi.filename, m.ts, m.is_from_me, m.sender_name, c.name AS chat_name,
                       {self.perms.vis('mi.chat_jid')} AS visible
                FROM media_index mi LEFT JOIN messages m ON m.id = mi.message_id AND m.chat_jid = mi.chat_jid
                LEFT JOIN chats c ON c.jid = mi.chat_jid
                WHERE mi.message_id = ? AND mi.chat_jid = ?""",
            (message_id, chat_jid),
        )
        self.db.execute("DELETE FROM search_fts WHERE ref_id = ? AND chat_jid = ? AND doc_type != 'message'",
                        (message_id, chat_jid))
        if not r or not r["visible"] or not r["text"]:
            return
        self.db.execute(
            "INSERT INTO search_fts(text, chat_name, sender_name, doc_type, ref_id, chat_jid, ts) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (r["text"], r["chat_name"] or "", "אני" if r["is_from_me"] else (r["sender_name"] or r["chat_name"] or ""),
             r["kind"] or "document", message_id, chat_jid, r["ts"] or 0),
        )

    # -- querying -------------------------------------------------------------------
    def search(self, query: str, chat_jid: str | None = None, since: int | None = None, until: int | None = None,
               doc_types: list[str] | None = None, limit: int = 10) -> list[Hit]:
        groups = tokenize_query(query)
        if not groups:
            return []
        fts_groups = []
        for g in groups:
            alts = [a for a in g if len(a) >= 3] if self.trigram else g
            if not alts:
                continue
            if self.trigram:
                fts_groups.append("(" + " OR ".join(_fts_quote(a) for a in alts) + ")")
            else:
                fts_groups.append("(" + " OR ".join(_fts_quote(a) + "*" for a in alts) + ")")
        hits: list[Hit] = []
        if fts_groups:
            for joiner in (" AND ", " OR "):
                hits = self._run(joiner.join(fts_groups), chat_jid, since, until, doc_types, limit)
                if hits or len(fts_groups) == 1:
                    break
        if not hits:
            hits = self._like(groups, chat_jid, since, until, limit)
        return hits

    def _filters(self, chat_jid, since, until, doc_types) -> tuple[str, list]:
        where = [self.perms.vis("search_fts.chat_jid")]
        params: list = []
        if chat_jid:
            where.append("search_fts.chat_jid = ?")
            params.append(chat_jid)
        if since is not None:
            where.append("CAST(search_fts.ts AS INTEGER) >= ?")
            params.append(since)
        if until is not None:
            where.append("CAST(search_fts.ts AS INTEGER) < ?")
            params.append(until)
        if doc_types:
            where.append(f"search_fts.doc_type IN ({','.join('?' * len(doc_types))})")
            params += doc_types
        return " AND ".join(where), params

    def _run(self, match: str, chat_jid, since, until, doc_types, limit) -> list[Hit]:
        where, params = self._filters(chat_jid, since, until, doc_types)
        try:
            rows = self.db.query(
                f"""SELECT search_fts.doc_type, search_fts.ref_id, search_fts.chat_jid, search_fts.chat_name, search_fts.sender_name, CAST(search_fts.ts AS INTEGER) AS ts,
                           snippet(search_fts, 0, '*', '*', '…', 14) AS snip, search_fts.text
                    FROM search_fts WHERE search_fts MATCH ? AND {where}
                    ORDER BY bm25(search_fts), ts DESC LIMIT ?""",
                (match, *params, limit),
            )
        except Exception as e:  # malformed query - fall back to LIKE
            log.debug("fts query failed: %s", e)
            return []
        return [Hit(r["doc_type"], r["ref_id"], r["chat_jid"], r["chat_name"], r["sender_name"], r["ts"],
                    r["snip"], r["text"]) for r in rows]

    def _like(self, groups, chat_jid, since, until, limit) -> list[Hit]:
        where, params = self._filters(chat_jid, since, until, None)
        likes = []
        for g in groups:
            likes.append("(" + " OR ".join("search_fts.text LIKE ?" for _ in g) + ")")
            params += [f"%{a}%" for a in g]
        rows = self.db.query(
            f"""SELECT search_fts.doc_type, search_fts.ref_id, search_fts.chat_jid, search_fts.chat_name, search_fts.sender_name, CAST(search_fts.ts AS INTEGER) AS ts, search_fts.text
                FROM search_fts WHERE {where} AND {' AND '.join(likes)} ORDER BY ts DESC LIMIT ?""",
            (*params, limit),
        )
        return [Hit(r["doc_type"], r["ref_id"], r["chat_jid"], r["chat_name"], r["sender_name"], r["ts"],
                    _snip(r["text"], groups), r["text"]) for r in rows]


def _snip(text: str, groups: list[list[str]], width: int = 90) -> str:
    low = text.lower()
    for g in groups:
        for a in g:
            i = low.find(a)
            if i >= 0:
                start = max(0, i - width // 2)
                s = text[start:start + width]
                return ("…" if start else "") + s + ("…" if start + width < len(text) else "")
    return text[:width]
