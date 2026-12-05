"""Invoice reminders ("הוצאת חשבוניות").

The assistant does NOT issue invoices. It notices that someone asked for an
invoice (or that the owner promised one), keeps an "invoice to issue" item,
and collects the details needed to issue it correctly - only details that
were actually written in the chat, never guessed:

  amount       "1,200 ₪", "₪850", "3000 ש\"ח" (with a currency marker only)
  vat          "כולל מע\"מ" / "לא כולל מע\"מ" / "+ מע\"מ"
  company_id   a number labelled ח.פ / ע.מ / עוסק מורשה / ת.ז (8-9 digits)
  bill_to      "על שם ..."
  email        an e-mail address
  for_what     "עבור / על / בגין ..." in the request itself

Missing fields are listed so the owner knows what to ask for. Details that
arrive later in the same chat fill empty fields; they never overwrite.
"""

from __future__ import annotations

import json
import re

INVOICE_WORDS = re.compile(r"(חשבונית|חשבוניות|חשבון עסקה|קבלה|קבלות|invoice|receipt)", re.I)
# a client sending *their own* invoice / receipt is not a request to issue one
RECEIVED_WORDS = re.compile(r"(מצורפת|מצורף|מצורפות|הנה ה?חשבונית|שלחתי (?:לך )?(?:את ה)?חשבונית|attached|here is (?:the|my) invoice)", re.I)
ISSUE_REQUEST = re.compile(
    r"(תוציא|תוציאי|להוציא|תפיק|תפיקי|להפיק|תשלח|תשלחי|לשלוח|תעביר|תעבירי|אפשר|צריך|צריכה|צריכים|אשמח|מבקש|מבקשת|"
    r"חסרה|חסר לי|לא קיבלתי|מתי|issue|send|need|can you|please|\?)", re.I)
OWNER_PROMISE = re.compile(r"(אוציא|אפיק|אשלח|אעביר|נוציא|נשלח)\s+(?:לך\s+|לכם\s+)?(?:את\s+ה?)?(?:חשבונית|קבלה)", re.I)
OWNER_DONE = re.compile(r"(הוצאתי|שלחתי|הפקתי|העברתי|מצורפת|מצורף|הנה)\b.{0,30}(?:חשבונית|קבלה)|(?:חשבונית|קבלה).{0,20}(?:מצורפת|נשלחה|יצאה)", re.I)
INVOICE_FILE = re.compile(r"(חשבונית|קבלה|invoice|receipt|חשבון)", re.I)

_AMOUNT = re.compile(
    r"(?:₪\s?(\d{1,3}(?:[,.]\d{3})+|\d+)(?:\.\d{1,2})?)"
    r"|(?:(\d{1,3}(?:[,.]\d{3})+|\d+)(?:\.\d{1,2})?\s?(?:₪|ש\"ח|ש״ח|שח|שקלים|שקל|nis|ils)(?![֐-׿a-z]))",
    re.I)
_VAT = re.compile(r"(לא כולל מע\"?מ|לא כולל מע״מ|\+\s?מע\"?מ|\+\s?מע״מ|פלוס מע\"?מ|כולל מע\"?מ|כולל מע״מ)", re.I)
_COMPANY = re.compile(
    r"(ח\.?\s?פ\.?|ע\.?\s?מ\.?|ע\.?\s?פ\.?|ת\.?\s?ז\.?|עוסק מורשה|עוסק פטור|מספר עוסק|מס['׳]? עוסק|company id|vat(?: id)?)"
    r"\s*[:\-]?\s*(\d{8,9})\b", re.I)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_BILL_TO = re.compile(r"על\s+שם\s*[:\-]?\s*([^\n,.;!?]{2,40})")
_FOR_WHAT = re.compile(r"(?:עבור|בגין|על)\s+(?!שם\b)(?:ה)?([^\n,.;!?]{3,50})")

FIELDS_HE = {"bill_to": "על שם", "company_id": "ח.פ / ע.מ", "amount": "סכום", "vat": "מע\"מ", "for_what": "עבור",
             "email": "מייל"}
REQUIRED = ("bill_to", "company_id", "amount", "for_what")


def _fmt_amount(raw: str) -> str:
    digits = re.sub(r"[,.](?=\d{3}\b)", "", raw)
    try:
        return f"{int(float(digits)):,} ₪"
    except ValueError:
        return raw + " ₪"


def parse_details(text: str, request: bool = False) -> dict:
    """Fields explicitly present in `text`. `request` enables for_what (only
    taken from the request message itself, where "על/עבור" refers to the work)."""
    t = text or ""
    out: dict = {}
    m = _AMOUNT.search(t)
    if m:
        out["amount"] = _fmt_amount(m.group(1) or m.group(2))
    m = _VAT.search(t)
    if m:
        out["vat"] = "לא כולל מע\"מ" if re.search(r"לא כולל|\+|פלוס", m.group(1)) else "כולל מע\"מ"
    m = _COMPANY.search(t)
    if m:
        out["company_id"] = m.group(2)
    m = _EMAIL.search(t)
    if m:
        out["email"] = m.group(0)
    m = _BILL_TO.search(t)
    if m:
        bill = re.split(r"\s+(?:ח\.?\s?פ|ע\.?\s?מ|ע\.?\s?פ|ת\.?\s?ז|עוסק|מס['׳]?\s|למייל|\d)", m.group(1))[0]
        bill = re.sub(r"\s+\S$", "", bill.strip())  # a cut-off label such as "ח" of "ח.פ"
        out["bill_to"] = bill.strip(" -:")
    if request:
        m = _FOR_WHAT.search(INVOICE_WORDS.sub(" ", t))
        if m:
            what = _AMOUNT.sub(" ", m.group(1))
            what = re.sub(r"\s+(?:של|על סך|בסך|סך)?\s*$", "", re.sub(r"\s+", " ", what)).strip(" -:")
            if len(what) >= 3 and not re.match(r"^(?:ה)?(?:סכום|שם)\b", what):
                out["for_what"] = what
    return out


# "pass me the invoices" (an accountant collecting expense invoices) is not a request to issue one
PASS_ON_WORDS = re.compile(r"(להעביר|תעביר|תעבירי|תעבירו|העברת|לשלוח|תשלח|תשלחי)\s+(?:לי\s+|לנו\s+)?(?:את\s+)?(?:כל\s+)?ה?(?:חשבוניות|קבלות)", re.I)


def is_issue_request(text: str) -> bool:
    t = text or ""
    return (bool(INVOICE_WORDS.search(t)) and not RECEIVED_WORDS.search(t) and not PASS_ON_WORDS.search(t)
            and bool(ISSUE_REQUEST.search(t)))


def merge_details(old: dict, new: dict) -> dict:
    out = dict(old or {})
    for k, v in (new or {}).items():
        if v and not out.get(k):
            out[k] = v
    return out


def load(details: str | dict | None) -> dict:
    if isinstance(details, dict):
        return details
    try:
        return json.loads(details or "{}") or {}
    except (TypeError, ValueError):
        return {}


def missing(details: dict) -> list[str]:
    return [FIELDS_HE[k] for k in REQUIRED if not details.get(k)]


def details_lines(details: dict) -> list[str]:
    lines = []
    for k in ("bill_to", "company_id", "amount", "vat", "for_what", "email"):
        if details.get(k):
            lines.append(f"• {FIELDS_HE[k]}: *{details[k]}*")
    miss = missing(details)
    if miss:
        lines.append(f"• ❓ לא נכתב בצ'אט: {', '.join(miss)} - כדאי לוודא לפני ההוצאה")
    return lines
