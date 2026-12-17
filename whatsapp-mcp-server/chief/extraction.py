"""Follow-up / commitment detection.

Works offline with Hebrew + English heuristics (no data leaves the machine).
When the owner approved an AI provider, chief.llm.extract can refine the
results (see LLMExtractor) - the heuristics stay the baseline.

Processing is incremental over messages.rowid and idempotent (dedupe keys).
Resolution is by later messages in the same chat:
  * owner replies substantively            -> follow-up closes ("ענית")
  * owner replies with a deferral ("אבדוק") -> follow-up becomes a commitment
  * owner sends a file / "מצורף" / "שלחתי"  -> commitment closes
  * client replies                         -> client_wait closes
Manual decisions are never overridden (Tasks.auto_resolve).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from . import calendar_events as cal
from . import invoices as inv
from .autoreply import AutoReplies
from .dates import parse_deadline, parse_when
from .db import Database
from .hebrew import frm, to
from .permissions import Permissions
from .store import Msg, Store
from .tasks import Tasks
from .timeutil import now_ts, to_local

log = logging.getLogger("chief.extraction")

ACK = re.compile(
    r"^\s*(תודה(?: רבה)?|תודה!+|אוקי+|אוקיי+|סבבה|מעולה|יופי|אחלה|מושלם|בסדר|קיבלתי|ok(?:ay)?|thanks?(?: you)?|"
    r"great|perfect|cool|👍|🙏|❤️|😊|🙂|👌|💪|✔️|✅)[\s!.,🙏👍😊❤️]*$",
    re.I,
)
REQUEST_WORDS = re.compile(
    r"(אפשר|תוכל|תוכלי|תוכלו|תשלח|תשלחי|תשלחו|תעביר|תעבירי|תחזור|תחזרי|תעדכן|תעדכני|תאשר|תאשרי|מתי|מה (?:עם|לגבי|קורה)|"
    r"אשמח|צריך|צריכה|צריכים|דחוף|בבקשה|נא\s|יש מצב|איפה|האם|מחכה|מחכים|תבדוק|תבדקי|can you|could you|would you|please|"
    r"when will|when can|any update|let me know|need|waiting|asap|\?)",
    re.I,
)
QUOTE_WORDS = re.compile(r"(הצעת מחיר|הצעה|כמה (?:זה )?עולה|מחיר|תמחור|quote|pricing|price|estimate)", re.I)
URGENT_WORDS = re.compile(r"(דחוף|בדחיפות|מיידי|asap|urgent|emergency|חירום|עוד היום|היום!)", re.I)
HIGH_WORDS = re.compile(r"(חשוב|בהקדם|מהר|important|soon|עד מחר|היום)", re.I)
COMMIT_WORDS = re.compile(
    r"(אשלח|אשלח לך|אעביר|אכין|אחזור אליך|אחזור אלייך|אחזור אליכם|אבדוק|אעדכן|אטפל|אסדר|אדאג|אתקשר|"
    r"נשלח|נעביר|נחזור|נבדוק|נעדכן|"
    r"i'?ll send|i will send|i'?ll check|i'?ll get back|will get back|i'?ll update|i'?ll call|i'?ll prepare|i'?ll handle)",
    re.I,
)
DEFER_WORDS = re.compile(
    r"(אחזור אלי|אבדוק ואעדכן|אבדוק ואחזור|אבדוק|אעדכן|בקרוב|רגע|עוד מעט|let me check|i'?ll get back|will get back)",
    re.I,
)
FULFIL_WORDS = re.compile(r"(מצורף|מצורפת|מצורפים|שלחתי|הנה ה|הנה|העברתי|attached|here is|here's|sent you)", re.I)
# the other side promises something ("אשלח לך מחר את המידות", "ההתקנה תהיה ביום שלישי")
OTHER_PROMISE = re.compile(
    r"(אשלח|אעביר|אכין|אבדוק|אחזור אלי|אעדכן|אגיע|נגיע|נשלח|נעביר|נכין|נבדוק|נחזור|נעדכן|נתקין|נספק|"
    r"יגיע|תגיע|יגיעו|תקבלי|תקבל|האספקה|ההתקנה|i'?ll send|will send|i'?ll check|will deliver)", re.I)
# the owner asks someone for something and will wait for it
OWNER_ASK = re.compile(
    r"(תשלח|תשלחי|תשלחו|תעביר|תעבירי|תעבירו|אשמח לקבל|אשמח שתשלח|אשמח שתעביר|אשמח לאישור|אשמח להצעת|מחכה ל|"
    r"מחכה לאישור|ממתינה ל|תעדכן|תעדכני|תעדכנו|תאשר|תאשרי|תאשרו|תבדוק|תבדקי|תבדקו|צריכה ממך|צריכה מכם|"
    r"תזכורת לגבי|להעביר את התשלום|העברת התשלום|את המקדמה|please send|can you send|waiting for)", re.I)
APPROVE_WORDS = re.compile(r"(מאשר|מאשרת|מאשרים|אושר|מאושר|סגרנו|סגור|approved|confirmed)", re.I)
PAID_WORDS = re.compile(r"(העברתי|שילמתי|הועבר|בוצעה העברה|ביט|פייבוקס|paid|transferred)", re.I)
PAY_ASK = re.compile(r"(תשלום|מקדמה|העברה בנקאית|יתרה|payment|invoice due)", re.I)
APPROVAL_ASK = re.compile(r"(אישור|לאשר|תאשר|תאשרי|תאשרו|approve)", re.I)


def is_ack(text: str) -> bool:
    return bool(ACK.match(text or ""))


def is_request(text: str) -> bool:
    t = (text or "").strip()
    if not t or is_ack(t):
        return False
    return bool(REQUEST_WORDS.search(t))


def priority_of(text: str) -> str:
    if URGENT_WORDS.search(text or ""):
        return "urgent"
    if HIGH_WORDS.search(text or ""):
        return "high"
    return "normal"


MENTION = re.compile(r"@(\d{7,16})\b")


def humanize_mentions(text: str, own_ids: set[str], name_of=None) -> str:
    """'@972501234567 can you...' -> '@אתה can you...' / '@דנה ...'."""
    def sub(mt: re.Match) -> str:
        digits = mt.group(1)
        if digits in own_ids:
            return "@אתה"
        name = name_of(f"{digits}@s.whatsapp.net") if name_of else ""
        return f"@{name}" if name else mt.group(0)
    return MENTION.sub(sub, text or "")


def short(text: str, n: int = 80) -> str:
    t = re.sub(r"\s+", " ", text or "").strip()
    return t if len(t) <= n else t[: n - 1] + "…"


@dataclass
class ExtractStats:
    scanned: int = 0
    created: int = 0
    merged: int = 0
    resolved: int = 0
    new_urgent: list | None = None


class Extractor:
    MAX_AGE_CREATE = 7 * 86400  # don't open follow-ups for old (history) messages
    MAX_AGE_INVOICE = 30 * 86400  # invoice requests stay relevant longer (catch-up after a history import)

    def __init__(self, db: Database, store: Store, tasks: Tasks, perms: Permissions, tz: ZoneInfo):
        self.own_ids: set[str] = set()  # digits of the owner's own phone / LID, for "@mention" display
        self.db = db
        self.store = store
        self.tasks = tasks
        self.perms = perms
        self.tz = tz
        self.calendar = None  # set by the agent service (calendar_events.Calendar)
        self.analyzers: list = []  # set by the agent service: design work, finance, personal life, leads
        self.auto = AutoReplies(db, tasks)  # the owner's automatic replies are not promises and not answers
        self._undone: set[str] = set()

    def run(self, batch: int = 300) -> ExtractStats:
        st = ExtractStats(new_urgent=[])
        if not self.db.kv_get("autoreply_sweep_v1"):
            try:
                st.resolved += self.auto.sweep()
            finally:
                self.db.kv_set("autoreply_sweep_v1", now_ts())
        cursor = int(self.db.kv_get("extract_cursor", 0) or 0)
        while True:
            rows = self.db.query(
                f"""SELECT m.rowid AS rid, m.id, m.chat_jid FROM messages m
                    WHERE m.rowid > ? AND {self.perms.vis('m.chat_jid')} ORDER BY m.rowid LIMIT ?""",
                (cursor, batch),
            )
            max_rid = self.db.scalar("SELECT MAX(rowid) FROM messages", (), 0)
            if not rows:
                if max_rid and max_rid > cursor:
                    self.db.kv_set("extract_cursor", max_rid)
                break
            for r in rows:
                cursor = r["rid"]
                m = self.store.message(r["id"], r["chat_jid"])
                if m:
                    st.scanned += 1
                    self.process(m, st)
            self.db.kv_set("extract_cursor", cursor)
            if len(rows) < batch:
                break
        return st

    # -- per message ------------------------------------------------------------------
    def process(self, m: Msg, st: ExtractStats) -> None:
        text = self._text(m)
        if m.is_from_me and self.auto.is_auto(text):
            # an away message / a saved reply sent to many: not a promise, not an answer
            key = text.strip()
            if key not in self._undone:
                self._undone.add(key)
                st.resolved += self.auto.undo(key)
            return
        if not self._school_group(m):
            # kindergarten / school groups: no follow-ups, promises or calendar suggestions per message -
            # only the actionable items the personal analyzer picks up, sent as one summary
            if self.calendar is not None and text:
                self._event(m, text, st)
            if m.is_from_me:
                self._outgoing(m, text, st)
            else:
                self._incoming(m, text, st)
        for a in self.analyzers:
            try:
                a.process(m, text)
            except Exception:  # one analyzer never stops the others or the extraction cursor
                log.exception("analyzer %s failed", type(a).__name__)

    def _school_group(self, m: Msg) -> bool:
        domains = getattr(self.tasks, "domains", None)
        return bool(m.is_group and domains and domains.profile(m.chat_jid)["role"] == "school")

    def _event(self, m: Msg, text: str, st: ExtractStats) -> None:
        """A meeting / event with an explicit time -> a calendar suggestion (never added by itself)."""
        if now_ts() - m.ts > cal.MAX_MSG_AGE:
            return
        if m.is_group and not (m.is_from_me or m.mentions_me or self._replies_to_me(m)):
            return
        if m.is_group and "@" in text:
            text = humanize_mentions(text, self.own_ids, self.store.contact_name)
        ev = cal.detect(text, to_local(m.ts, self.tz))
        if not ev:
            return
        start = int(ev["start"].timestamp())
        if start <= now_ts() or start - now_ts() > cal.MAX_AHEAD:
            return
        who = m.chat_name if (m.is_from_me or not m.is_group) else (m.sender_name or m.chat_name)
        title = f"{ev['kind']} עם {who}" if not m.is_group else f"{ev['kind']} - {m.chat_name}"
        _, created = self.calendar.suggest(
            title, start, all_day=ev["all_day"], chat_jid=m.chat_jid, chat_name=m.chat_name, person_name=who,
            location=ev["location"], quote=short(text, 300), source_message_id=m.id)
        st.created += int(created)

    def _text(self, m: Msg) -> str:
        t = m.content or ""
        if m.media_type:
            row = self.db.one("SELECT text FROM media_index WHERE message_id = ? AND chat_jid = ? AND status='done'",
                              (m.id, m.chat_jid))
            if row and row[0] and m.media_type == "audio":
                t = (t + " " + row[0]).strip()
        return t

    def _incoming(self, m: Msg, text: str, st: ExtractStats) -> None:
        if m.is_group and "@" in text:
            text = humanize_mentions(text, self.own_ids, self.store.contact_name)
        # Things the owner waits for in this chat. A question closes on any real
        # answer; a request / a promise closes only when it is delivered (a file,
        # "מצורף", an approval, a payment) - "אשלח מחר" turns it into a promise.
        stamp = f"{to_local(m.ts, self.tz):%d/%m %H:%M}"
        addressed = not m.is_group or m.mentions_me or self._replies_to_me(m)
        promise = bool(OTHER_PROMISE.search(text)) and not is_ack(text) and addressed
        delivered = (m.media_type in ("document", "image", "video") or bool(FULFIL_WORDS.search(text))
                     or bool(APPROVE_WORDS.search(text)) or bool(PAID_WORDS.search(text)))
        due = (parse_deadline(text, to_local(m.ts, self.tz)) or self._explicit_day(text, to_local(m.ts, self.tz))
               if promise else None)
        handled_promise = False
        for t in self.tasks.list(kinds=("client_wait",), chat_jid=m.chat_jid, include_snoozed=True):
            if m.id in t.source_message_ids or t.waiting_since > m.ts or is_ack(text):
                continue
            if m.is_group and not addressed:
                continue
            typ = (t.details or {}).get("type", "question")
            if typ == "question" or (delivered and not (promise and not m.media_type)):
                if self.tasks.auto_resolve(t.id, m.id, f"{m.who} ענה/תה {stamp}"):
                    st.resolved += 1
            elif promise and not t.manual_lock:
                self.tasks.merge_details(t.id, {"promised": short(text, 200)})
                if due and not t.due_at:
                    self.tasks.update(t.id, actor="auto", due_at=int(due.dt.timestamp()), due_text=due.text)
                handled_promise = True
        # details for an invoice that is already open in this chat (filled, never overwritten)
        found = inv.parse_details(text)
        if found:
            for t in self.tasks.list(kinds=("invoice",), chat_jid=m.chat_jid, include_snoozed=True):
                if m.ts >= t.waiting_since - 86400:
                    self.tasks.merge_details(t.id, found)
        age = now_ts() - m.ts
        if m.is_group and not (m.mentions_me or self._replies_to_me(m)):
            return
        if age <= self.MAX_AGE_INVOICE and inv.is_issue_request(text):
            self._invoice(m, text, st, requested_by=m.sender_name or m.chat_name)
            return
        if age > self.MAX_AGE_CREATE:
            return
        if promise and not delivered:
            if not handled_promise:
                self._others_promise(m, text, due, st)
            return
        if not is_request(text) and not (m.media_type == "document" and not m.is_group):
            return
        kind = "quote" if QUOTE_WORDS.search(text) else "followup"
        who = m.sender_name or m.chat_name
        prio = priority_of(text)
        due = parse_deadline(text, to_local(m.ts, self.tz))
        title = f"לענות {to(who)}" + (f" ({m.chat_name})" if m.is_group else "") + f": {short(text, 60)}"
        if kind == "quote":
            title = f"הצעת מחיר {to(who)}: {short(text, 60)}"
        quote = short(text, 300)
        if m.media_type == "document" and not text:
            title = f"לעבור על קובץ {frm(who)}: {m.filename}"
            quote = f"📎 {m.filename}"
            prio = "low"
        tid, created = self.tasks.create(
            title, kind, person_name=who, person_jid=m.sender_jid, chat_jid=m.chat_jid, chat_name=m.chat_name,
            source_message_ids=[m.id], quote=quote, waiting_since=m.ts, priority=prio,
            due_at=int(due.dt.timestamp()) if due else None, due_text=due.text if due else "",
            confidence=0.6 if m.is_group else 0.7, dedupe_key=f"{kind}:{m.chat_jid}:{m.id}",
        )
        if created:
            st.created += 1
            if prio == "urgent":
                st.new_urgent.append(tid)  # type: ignore[union-attr]
        else:
            st.merged += 1

    def _others_promise(self, m: Msg, text: str, due, st: ExtractStats) -> None:
        who = m.sender_name or m.chat_name
        tid, created = self.tasks.create(
            f"מחכה {to(who)}: {short(text, 60)}", "client_wait", person_name=who, person_jid=m.sender_jid,
            chat_jid=m.chat_jid, chat_name=m.chat_name, source_message_ids=[m.id], quote=short(text, 300),
            waiting_since=m.ts, priority="normal", confidence=0.6,
            due_at=int(due.dt.timestamp()) if due else None, due_text=due.text if due else "",
            dedupe_key=f"promise:{m.chat_jid}:{m.id}", details={"type": "promise"}, merge=False)
        st.created += int(created)

    def _invoice(self, m: Msg, text: str, st: ExtractStats, requested_by: str, promised: bool = False) -> None:
        who = m.chat_name if (promised or not m.is_group) else requested_by
        details = inv.parse_details(text, request=True)
        # details written shortly before the request in the same chat ("על שם ... ח.פ ...")
        for prev in self.store.messages(chat_jid=m.chat_jid, limit=8, until=m.ts):
            if prev.id != m.id and not prev.is_from_me and m.ts - prev.ts <= 3 * 86400:
                details = inv.merge_details(details, inv.parse_details(prev.content or ""))
        title = f"להוציא חשבונית {to(who)}" + (f" - {details['amount']}" if details.get("amount") else "")
        tid, created = self.tasks.create(
            title, "invoice", person_name=who, person_jid=m.chat_jid if not m.is_group else m.sender_jid,
            chat_jid=m.chat_jid, chat_name=m.chat_name, source_message_ids=[m.id], quote=short(text, 300),
            waiting_since=m.ts, priority=priority_of(text), confidence=0.7 if not promised else 0.65,
            dedupe_key=f"invoice:{m.chat_jid}:{m.id}", details=details,
        )
        st.created += int(created)
        st.merged += int(not created)

    def _replies_to_me(self, m: Msg) -> bool:
        if not m.quoted_id:
            return False
        r = self.db.one("SELECT is_from_me FROM messages WHERE id = ? AND chat_jid = ?", (m.quoted_id, m.chat_jid))
        return bool(r and r[0])

    def _outgoing(self, m: Msg, text: str, st: ExtractStats) -> None:
        local = to_local(m.ts, self.tz)
        stamp = f"{local:%d/%m %H:%M}"
        deferral = bool(DEFER_WORDS.search(text)) and len(text) < 120
        fulfil = bool(m.media_type in ("document", "image", "video")) or bool(FULFIL_WORDS.search(text))
        invoice_done = bool(inv.OWNER_DONE.search(text)) or bool(
            m.media_type == "document" and inv.INVOICE_FILE.search(m.filename or ""))
        invoice_promise = bool(inv.OWNER_PROMISE.search(text)) and not invoice_done
        promise = bool(COMMIT_WORDS.search(text)) and not fulfil and not invoice_promise
        due = (parse_deadline(text, local) or self._explicit_day(text, local)) if promise or deferral else None
        converted = False
        # 1) follow-ups in this chat that this message answers
        for t in self.tasks.list(kinds=("followup", "quote"), chat_jid=m.chat_jid, include_snoozed=True):
            if t.waiting_since >= m.ts:
                continue
            if m.is_group and m.quoted_id and m.quoted_id not in t.source_message_ids:
                continue
            if (deferral or promise) and not fulfil:
                # "I'll send it Thursday" turns the request into a commitment that
                # keeps the client's original words (and their deadline, if any)
                title = (f"הבטחת {to(t.person_name)}: {short(text, 60)}" if promise
                         else f"לחזור {to(t.person_name)}: {short(t.quote, 60)}")
                converted |= self.tasks.convert(
                    t.id, "commitment", "open", title=title,
                    add_message_id=m.id, due_at=int(due.dt.timestamp()) if due else None,
                    due_text=due.text if due else "", waiting_since=m.ts)
                continue
            if is_ack(text) and not fulfil:
                continue
            if self.tasks.auto_resolve(t.id, m.id, f"ענית ב-{stamp}"):
                st.resolved += 1
        # 2a) invoices issued / sent by this message
        if invoice_done:
            for t in self.tasks.list(kinds=("invoice",), chat_jid=m.chat_jid, include_snoozed=True):
                if t.waiting_since <= m.ts and m.id not in t.source_message_ids:
                    if self.tasks.auto_resolve(t.id, m.id, f"החשבונית נשלחה ב-{stamp}"):
                        st.resolved += 1
        # 2) commitments fulfilled by this message
        if fulfil:
            for t in self.tasks.list(kinds=("commitment",), chat_jid=m.chat_jid, include_snoozed=True):
                if t.waiting_since < m.ts and m.id not in t.source_message_ids:
                    if self.tasks.auto_resolve(t.id, m.id, f"נשלח ב-{stamp}"):
                        st.resolved += 1
        if now_ts() - m.ts > self.MAX_AGE_CREATE:
            return
        # 3) the owner promised an invoice ("אוציא לך חשבונית מחר")
        if invoice_promise:
            if not self.tasks.list(kinds=("invoice",), chat_jid=m.chat_jid, include_snoozed=True):
                self._invoice(m, text, st, requested_by=m.chat_name, promised=True)
            return
        # 3b) new commitment ("אשלח לך מחר את הקבצים")
        if converted:
            return
        if promise:
            who = m.chat_name
            tid, created = self.tasks.create(
                f"הבטחת {to(who)}: {short(text, 60)}", "commitment", person_name=who,
                person_jid=m.chat_jid if not m.is_group else "", chat_jid=m.chat_jid, chat_name=m.chat_name,
                source_message_ids=[m.id], quote=short(text, 300), waiting_since=m.ts, priority=priority_of(text),
                due_at=int(due.dt.timestamp()) if due else None, due_text=due.text if due else "",
                confidence=0.65, dedupe_key=f"commitment:{m.chat_jid}:{m.id}",
            )
            st.created += int(created)
            st.merged += int(not created)
        # 4) the owner asked someone for something (a quote, measurements, an
        #    approval, a payment) or asked a question in a direct chat
        elif not deferral and not fulfil and (OWNER_ASK.search(text) or (not m.is_group and text.strip().endswith("?"))):
            ask = bool(OWNER_ASK.search(text))
            who = m.chat_name
            if QUOTE_WORDS.search(text):
                title = f"הצעת מחיר {frm(who)}"
            elif PAY_ASK.search(text):
                title = f"תשלום {frm(who)}"
            elif APPROVAL_ASK.search(text):
                title = f"אישור {frm(who)}: {short(text, 50)}"
            else:
                title = f"מחכה {to(who)}: {short(text, 60)}"
            ask_due = parse_deadline(text, local)
            self.tasks.create(
                title, "client_wait", person_name=who,
                person_jid=m.chat_jid if not m.is_group else "", chat_jid=m.chat_jid, chat_name=m.chat_name,
                source_message_ids=[m.id], quote=short(text, 300), waiting_since=m.ts,
                priority="normal" if ask else "low", confidence=0.6 if ask else 0.5,
                due_at=int(ask_due.dt.timestamp()) if ask_due else None, due_text=ask_due.text if ask_due else "",
                dedupe_key=f"client_wait:{m.chat_jid}:{m.id}", details={"type": "request" if ask else "question"},
            )

    @staticmethod
    def _explicit_day(text: str, local):
        if re.search(r"(מחר|היום|מחרתיים|יום (?:ראשון|שני|שלישי|רביעי|חמישי|שישי)|בשבוע הבא|tomorrow|today|next week)", text, re.I):
            return parse_when(text, local, default_hour=18)
        return None
