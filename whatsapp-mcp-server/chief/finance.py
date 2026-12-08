"""Money in the studio's chats: quotes (received and sent), payments due, payments reported, orders,
deliveries and installations - with VAT, quote versions, deviations and exclusions.

Rules, never a guess:
  * an amount is only a number with a currency word (₪, ש"ח, שקל, "12 אלף") - never a date or a size;
  * VAT is "כולל" / "+ מע"מ" only when written; otherwise it is shown as unknown (rate: VAT_RATE);
  * nothing is ever marked paid by itself: a "שילמתי / העברתי" from someone else asks the owner;
    only her own "שילמתי" closes her own payment;
  * deliveries, installations and payments get a reminder only from an explicit date in the message;
  * no purchase, payment or commitment is ever made - the assistant only keeps track.
Personal chats are left to personal.py. Everything is keyed by chat_jid (purged with the chat) and read
through the permission filter.
"""

from __future__ import annotations

import re

from .dates import parse_when
from .design import item_of, plan_set_of
from .extraction import short
from .timeutil import local_dt_at, now_ts, to_local

VAT_RATE = 0.18
NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?"
CUR = r"(?:₪|ש\"ח|ש״ח|שח|שקלים|שקל|ils|nis)"
AMOUNT = re.compile(rf"₪\s?(?P<a>{NUM})(?:\s?(?P<ka>אלף|k))?|(?P<b>{NUM})\s?(?P<kb>אלף|k)?\s?{CUR}|(?P<c>{NUM})\s?אלף",
                    re.IGNORECASE)
VAT_PLUS = re.compile(r"\+\s?מע|פלוס מע|לא כולל מע|ללא מע|לפני מע|before vat|\+\s?vat|plus vat", re.IGNORECASE)
VAT_INCL = re.compile(r"כולל מע|כולל מעמ|incl\.?\s?vat|including vat", re.IGNORECASE)
QUOTE = re.compile(r"הצעת מחיר|הצעה|הצ\"מ|מחיר|עלות|יעלה|יעלו|סה\"כ|סה״כ|סך הכל|תמחור|quote|total", re.IGNORECASE)
PAY_DUE = re.compile(r"לתשלום|יש לשלם|נא (?:להעביר|לשלם)|להעביר (?:תשלום|את התשלום)|חשבונית לתשלום|מקדמה|"
                     r"תשלום (?:ראשון|שני|שלישי|אחרון|הבא|נוסף)|יתרה|יתרת (?:ה)?תשלום|דרישת תשלום|payment due",
                     re.IGNORECASE)
PAID = re.compile(r"שילמתי|שילמנו|העברתי|העברנו|הועבר(?:ה)? (?:ה)?(?:תשלום|כסף|סכום)|התשלום (?:בוצע|עבר|התקבל)|"
                  r"קיבלתי את התשלום|התקבל(?:ה)? (?:ה)?העברה|שולם|paid|transferred", re.IGNORECASE)
PAID_SURE = re.compile(r"שילמתי|שילמנו|שולם|התשלום (?:בוצע|עבר|התקבל)|קיבלתי את התשלום|paid", re.IGNORECASE)
ORDER = re.compile(r"הזמנתי|הזמנו|הוזמן|הוזמנה|הוזמנו|ההזמנה (?:יצאה|בוצעה|אושרה)|ביצעתי הזמנה|order(?:ed| placed)",
                   re.IGNORECASE)
DELIVERY = re.compile(r"אספקה|יסופק|יסופקו|יגיע|יגיעו|תגיע|משלוח|הובלה|delivery", re.IGNORECASE)
INSTALL = re.compile(r"התקנה|יתקינו|יתקין|מתקין|הרכבה|ירכיבו|installation", re.IGNORECASE)
EXCLUDED = re.compile(r"(?:לא כולל|לא כלול(?:ה|ים)?|ללא|בתוספת תשלום על|בתוספת)\s*:?\s*([^.\n]{3,90})")
DEVIATION = 0.10
KIND_HE = {"quote_in": "הצעה שהתקבלה", "quote_out": "הצעה ששלחת", "payment_due": "תשלום", "payment_reported": "דיווח תשלום",
           "order": "הזמנה", "delivery": "אספקה", "installation": "התקנה"}
KIND_ICON = {"quote_in": "🧾", "quote_out": "📤", "payment_due": "💳", "payment_reported": "✔️", "order": "🛒",
             "delivery": "🚚", "installation": "🔧"}


def amounts(text: str) -> list[float]:
    out = []
    for m in AMOUNT.finditer(text or ""):
        raw = m.group("a") or m.group("b") or m.group("c")
        try:
            v = float(raw.replace(",", ""))
        except ValueError:
            continue
        if m.group("c") or (m.group("ka") or m.group("kb") or "").strip():
            v *= 1000
        if v >= 50:  # "2 ₪" is not a quote
            out.append(v)
    return out


def vat_of(text: str) -> str:
    if VAT_PLUS.search(text or ""):
        return "plus"
    if VAT_INCL.search(text or ""):
        return "incl"
    return ""


def gross(amount: float | None, vat: str) -> float | None:
    """With VAT (when it is known to be "+ מע"מ"); otherwise the amount as written."""
    if amount is None:
        return None
    return round(amount * (1 + VAT_RATE), 2) if vat == "plus" else amount


def net(amount: float | None, vat: str) -> float | None:
    if amount is None:
        return None
    return round(amount / (1 + VAT_RATE), 2) if vat == "incl" else amount


def money(v: float | None) -> str:
    if v is None:
        return ""
    return f"{v:,.0f} ₪" if v == int(v) or v >= 1000 else f"{v:,.2f} ₪"


def money_vat(amount: float | None, vat: str) -> str:
    if amount is None:
        return "בלי סכום"
    if vat == "plus":
        return f"{money(amount)} + מע\"מ ({money(gross(amount, vat))} כולל)"
    if vat == "incl":
        return f"{money(amount)} כולל מע\"מ"
    return f"{money(amount)} (לא צוין מע\"מ)"


def exclusions(text: str) -> str:
    parts = []
    for m in EXCLUDED.finditer(text or ""):
        chunk = m.group(1).strip(" ,;:-")
        if re.match(r"^(?:מע|vat)", chunk, re.IGNORECASE):
            continue
        parts.append(re.sub(r"\s+", " ", chunk))
    return "; ".join(parts)[:200]


def subject_of(text: str) -> str:
    m = re.search(r"(?:הצעת מחיר|הצעה|מחיר|עלות)\s+(?:ל|על|עבור|של)\s*([^\d.,\n₪]{2,40})", text or "")
    if m:
        words = re.findall(r"[֐-׿A-Za-z]+", m.group(1))
        return " ".join(words[:4])
    return item_of(text) or plan_set_of(text) or ""


class Finance:
    def __init__(self, db, perms, store, projects, domains, tasks, tz):
        self.db = db
        self.perms = perms
        self.store = store
        self.projects = projects
        self.domains = domains
        self.tasks = tasks
        self.tz = tz
        self.notifier = None

    # -- per message (an extractor analyzer) ------------------------------------------------
    def process(self, m, text: str) -> None:
        if not text or (self.domains and self.domains.profile(m.chat_jid)["domain"] == "personal"):
            return
        pid = self.projects.project_for(m.chat_jid, text)
        if m.is_group and not pid and not m.is_from_me and not m.mentions_me:
            return  # a price in some group is not the studio's money
        amts = amounts(text)
        vat = vat_of(text)
        amount = max(amts) if amts else None
        who = m.chat_name if m.is_from_me else (m.sender_name or m.chat_name)
        if PAID.search(text) and (amts or PAID_SURE.search(text) or re.search(r"תשלום|מקדמה|חשבונית|יתרה|כסף", text)):
            return self._paid(m, text, pid, amount, who)
        if PAY_DUE.search(text) and amts:
            fid = self._add(m, "payment_due", pid, amount, vat, text, who, "in" if m.is_from_me else "out",
                            due=self._due(text, m.ts))
            f = self.get(fid) if fid and not m.is_from_me else None
            dev = self.deviation(f) if f else None
            if dev and self.notifier and now_ts() - m.ts < 7 * 86400:
                self.notifier.add(
                    "finance_deviation",
                    f"⚠️ *חריגה מהצעת המחיר · {who}*\nמבקשים {money_vat(amount, vat)} - "
                    f"גבוה ב-{round(dev * 100)}% מההצעה האחרונה שלהם.\n\"{short(text, 120)}\"",
                    f"finance_deviation:{fid}", chat_jid=m.chat_jid, level="high",
                    data={"items": [["🧾 פרטים", "fin_item", {"fin_id": fid}]]})
            return None
        if QUOTE.search(text) and amts:
            return self._quote(m, text, pid, amount, vat, who)
        if ORDER.search(text):
            return self._add(m, "order", pid, amount, vat, text, who, "out", due=self._due(text, m.ts))
        due = self._due(text, m.ts)
        if INSTALL.search(text) and due:
            return self._add(m, "installation", pid, amount, vat, text, who, "", due=due)
        if DELIVERY.search(text) and due:
            return self._add(m, "delivery", pid, amount, vat, text, who, "", due=due)
        return None

    def _due(self, text: str, ts: int) -> int | None:
        if not re.search(r"(?:^|\s)(?:עד|ב|ביום|מחר|מחרתיים|היום|בשבוע הבא|יום [א-ו]['׳]?|\d{1,2}[./]\d{1,2})", text):
            return None
        w = parse_when(text, to_local(ts, self.tz), default_hour=9)
        return int(w.dt.timestamp()) if w else None

    def _add(self, m, kind: str, pid, amount, vat, text, who, direction, due=None, subject="", version=1) -> int | None:
        ts = now_ts()
        cur = self.db.execute(
            "INSERT OR IGNORE INTO finance_items(project_id, chat_jid, kind, counterparty, subject, amount, vat, due_at, "
            "status, version, quote, source_message_id, ts, domain, created_at, updated_at, direction, excluded) "
            "VALUES (?,?,?,?,?,?,?,?, 'open', ?,?,?,?, 'business', ?,?,?,?)",
            (pid, m.chat_jid, kind, who, subject or subject_of(text), amount, vat, due, version, short(text, 400), m.id,
             m.ts, ts, ts, direction, exclusions(text) if kind in ("quote_in", "quote_out") else ""))
        return cur.lastrowid if cur.rowcount else None

    def _quote(self, m, text, pid, amount, vat, who) -> None:
        kind = "quote_out" if m.is_from_me else "quote_in"
        subject = subject_of(text)
        prev = self.db.one(
            "SELECT * FROM finance_items WHERE chat_jid = ? AND kind = ? AND status = 'open' AND ts <= ? "
            "AND (project_id IS ? OR project_id = ?) ORDER BY ts DESC LIMIT 1", (m.chat_jid, kind, m.ts, pid, pid))
        if prev and prev["subject"] and subject and prev["subject"] != subject:
            prev = None  # a quote for something else
        fid = self._add(m, kind, pid, amount, vat, text, who, "in" if m.is_from_me else "out",
                        subject=subject or (prev["subject"] if prev else ""), version=(prev["version"] + 1) if prev else 1)
        if not fid:
            return
        if prev and prev["excluded"] and not exclusions(text):  # say where it came from - not a guess about v2
            self.db.execute("UPDATE finance_items SET excluded = ? WHERE id = ?",
                            (f"(בגרסה {prev['version']}) {prev['excluded']}"[:200], fid))
        if kind == "quote_in":  # "הצעת מחיר מ..." that the owner was waiting for has arrived
            for t in self.tasks.list(kinds=("client_wait",), chat_jid=m.chat_jid, include_snoozed=True):
                if t.title.startswith("הצעת מחיר"):
                    self.tasks.set_status(t.id, "done", actor="auto")
        if not prev:
            return
        self.db.execute("UPDATE finance_items SET status = 'superseded', updated_at = ? WHERE id = ?", (now_ts(), prev["id"]))
        old, new = net(prev["amount"], prev["vat"]), net(amount, vat)
        if self.notifier and old and new and abs(new - old) / old > DEVIATION and now_ts() - m.ts < 7 * 86400:
            pct = round((new - old) / old * 100)
            self.notifier.add(
                "quote_changed",
                f"{'📈' if pct > 0 else '📉'} *הצעה מעודכנת · {who}*" + (f" ({subject})" if subject else "")
                + f"\nגרסה {prev['version']}: {money_vat(prev['amount'], prev['vat'])}\n"
                f"גרסה {prev['version'] + 1}: {money_vat(amount, vat)} ({'+' if pct > 0 else ''}{pct}%)",
                f"quote_changed:{fid}", chat_jid=m.chat_jid, level="normal",
                data={"items": [["🧾 פרטי ההצעה", "fin_item", {"fin_id": fid}]]})

    def _paid(self, m, text, pid, amount, who) -> None:
        direction = "out" if m.is_from_me else "in"
        rid = self._add(m, "payment_reported", pid, amount, vat_of(text), text, who, direction)
        if not rid:
            return
        due = self.db.one(
            "SELECT * FROM finance_items WHERE chat_jid = ? AND kind = 'payment_due' AND status = 'open' AND direction = ? "
            "AND ts <= ? ORDER BY (amount = ?) DESC, ts DESC LIMIT 1", (m.chat_jid, direction, m.ts, amount or -1))
        if not due:
            return
        if m.is_from_me:  # her own word is the evidence for her own payment
            self.set_status(due["id"], "done")
            return
        if self.notifier and now_ts() - m.ts < 7 * 86400:
            self.notifier.add(
                "payment_reported",
                f"💳 *{who}* כתב/ה ששולם: \"{short(text, 120)}\"\n"
                f"התשלום הפתוח: {money_vat(due['amount'], due['vat'])}. לסמן כשולם?",
                f"payment_reported:{rid}", chat_jid=m.chat_jid, level="normal",
                data={"items": [["✅ כן, התקבל", "fin_set", {"fin_id": due["id"], "status": "done"}],
                                ["⏳ עוד לא ראיתי", "noop", {}]]})

    # -- deviations from the quote ------------------------------------------------------------
    def deviation(self, f: dict) -> float | None:
        """How much a payment asks above the latest quote from the same chat (fraction), or None."""
        if f["kind"] != "payment_due" or not f["amount"]:
            return None
        q = self.db.one("SELECT amount, vat FROM finance_items WHERE chat_jid = ? AND kind = 'quote_in' "
                        "AND status IN ('open','done') AND ts <= ? AND amount IS NOT NULL ORDER BY ts DESC LIMIT 1",
                        (f["chat_jid"], f["ts"]))
        if not q:
            return None
        quoted, asked = net(q["amount"], q["vat"]), net(f["amount"], f["vat"])
        if not quoted:
            return None
        d = (asked - quoted) / quoted
        return d if d > DEVIATION else None

    # -- reading --------------------------------------------------------------------------------
    def get(self, fid: int) -> dict | None:
        r = self.db.one(f"SELECT * FROM finance_items f WHERE f.id = ? AND {self.perms.vis('f.chat_jid')}", (fid,))
        return dict(r) if r else None

    def items(self, pid: int | None = None, kinds: tuple | None = None, statuses=("open",), limit: int = 60) -> list[dict]:
        where = [f"f.status IN ({','.join('?' * len(statuses))})", self.perms.vis("f.chat_jid")]
        params: list = list(statuses)
        if pid:
            where.append("f.project_id = ?")
            params.append(pid)
        if kinds:
            where.append(f"f.kind IN ({','.join('?' * len(kinds))})")
            params += list(kinds)
        return [dict(r) for r in self.db.query(
            f"SELECT f.* FROM finance_items f WHERE {' AND '.join(where)} ORDER BY COALESCE(f.due_at, f.ts) LIMIT ?",
            (*params, limit))]

    def missing_quotes(self, pid: int | None = None) -> list:
        """Quotes the owner asked for that did not arrive (the "הצעת מחיר מ..." waiting items)."""
        rows = self.tasks.list(kinds=("client_wait",), project_id=pid, include_snoozed=True, limit=50)
        return [t for t in rows if t.title.startswith("הצעת מחיר")]

    def compare(self, pid: int | None, q: str = "") -> list[dict]:
        rows = self.items(pid, kinds=("quote_in",))
        words = [w for w in re.findall(r"[֐-׿A-Za-z]{2,}", q or "") if w not in ("של", "על", "עבור", "בין")]
        if words:
            def hit(r):
                blob = f"{r['subject']} {r['quote']} {r['counterparty']}"
                return any(w in blob or w[1:] in blob for w in words)

            rows = [r for r in rows if hit(r)]
        for r in rows:
            r["gross"] = gross(r["amount"], r["vat"])
        return sorted([r for r in rows if r["amount"]], key=lambda r: r["gross"])

    def set_status(self, fid: int, status: str) -> bool:
        if status not in ("open", "done", "cancelled"):
            raise ValueError(status)
        return self.db.execute("UPDATE finance_items SET status = ?, updated_at = ? WHERE id = ?",
                               (status, now_ts(), fid)).rowcount == 1

    def totals(self, pid: int | None = None) -> dict:
        out = {"collect": 0.0, "pay": 0.0, "quotes_in": 0, "unknown_vat": 0}
        for f in self.items(pid, kinds=("payment_due",)):
            g = gross(f["amount"], f["vat"]) or 0
            out["collect" if f["direction"] == "in" else "pay"] += g
            out["unknown_vat"] += int(not f["vat"])
        out["quotes_in"] = len(self.items(pid, kinds=("quote_in",)))
        return out

    # -- reminders --------------------------------------------------------------------------------
    def tick(self) -> int:
        """A reminder the evening before a delivery / installation and on the morning a payment is due."""
        if not self.notifier:
            return 0
        now = now_ts()
        n = 0
        for f in self.db.query(
                f"SELECT f.* FROM finance_items f WHERE f.status = 'open' AND f.due_at BETWEEN ? AND ? "
                f"AND f.kind IN ('delivery','installation','payment_due','order') AND {self.perms.vis('f.chat_jid')}",
                (now, now + 40 * 3600)):
            local = to_local(f["due_at"], self.tz)
            if f["kind"] == "payment_due":
                at = local_dt_at(self.tz, local, 9, 0).timestamp()
                head = "💳 *היום: תשלום*" if f["direction"] != "in" else "💰 *היום: לגבות תשלום*"
            else:
                at = local_dt_at(self.tz, local, 18, 0).timestamp() - 86400
                head = f"{KIND_ICON[f['kind']]} *מחר: {KIND_HE[f['kind']]}*"
            if now < at:
                continue
            p = self.projects.get(f["project_id"]) if f["project_id"] else None
            text = (f"{head} · {f['counterparty']}" + (f" · {p['name']}" if p else "")
                    + (f"\n{money_vat(f['amount'], f['vat'])}" if f["amount"] else "") + f"\n\"{short(f['quote'], 120)}\"")
            if self.notifier.add("finance_due", text, f"finance_due:{f['id']}:{f['due_at']}", chat_jid=f["chat_jid"],
                                 level="normal", data={"items": [["✅ בוצע", "fin_set", {"fin_id": f["id"], "status": "done"}],
                                                                 ["🧾 פרטים", "fin_item", {"fin_id": f["id"]}]]}):
                n += 1
        return n
