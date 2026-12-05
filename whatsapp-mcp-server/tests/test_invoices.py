"""Invoice reminders: detection, details only from the chat, auto-close, manual add, menu."""

from chief.invoices import parse_details
from chief.synthetic import DANIEL, NOA, OWNER
from chief.timeutil import now_ts


def _msg(h, mid, chat, text, me=0, ts=None, media="", filename=""):
    ts = ts or now_ts()
    h.svc.db.execute(
        "INSERT INTO messages(id, chat_jid, sender, sender_jid, sender_name, content, timestamp, ts, is_from_me, media_type, "
        "filename, source) VALUES (?,?,?,?,?,?, datetime(?, 'unixepoch'), ?, ?, ?, ?, 'live')",
        (mid, chat, (OWNER if me else chat).split("@")[0], OWNER if me else chat, "" if me else "דניאל לוי", text, ts, ts,
         me, media, filename))
    h.svc.tick()


def _invoices(h):
    return h.svc.tasks.list(kinds=("invoice",))


def test_parse_details_never_invents():
    d = parse_details("תוציא לי בבקשה חשבונית על שם אלפא שיווק בע\"מ ח.פ 512345678, 1,200 ₪ כולל מע\"מ", request=True)
    assert d == {"company_id": "512345678", "bill_to": "אלפא שיווק בע\"מ", "amount": "1,200 ₪", "vat": "כולל מע\"מ"}
    assert parse_details("אפשר חשבונית?", request=True) == {}
    # a number without a currency marker is not an amount
    assert "amount" not in parse_details("חשבונית על 3 עמודים", request=True)


def test_invoice_request_creates_item_with_missing_fields(h):
    _msg(h, "I1", DANIEL, "היי, אפשר חשבונית על עיצוב האתר? 4,500 ₪ + מע\"מ")
    inv = _invoices(h)
    assert len(inv) == 1
    t = inv[0]
    assert t.details["amount"] == "4,500 ₪" and t.details["vat"] == "לא כולל מע\"מ"
    assert t.details["for_what"] == "עיצוב האתר"
    out = h.say("חשבוניות")
    assert "דניאל" in out and "4,500 ₪" in out and "חסרים פרטים" in out
    out = h.say("1")
    assert "על שם" in out and "לא נכתב בצ'אט" in out and "הוצאתי את החשבונית" in out
    # no duplicate follow-up for the same message
    assert not [x for x in h.svc.tasks.list(kinds=("followup",), chat_jid=DANIEL) if "I1" in x.source_message_ids]


def test_details_sent_later_fill_but_never_overwrite(h):
    _msg(h, "I1", DANIEL, "צריך חשבונית על הליווי החודשי, 2000 ש\"ח", ts=now_ts() - 600)
    _msg(h, "I2", DANIEL, "על שם דניאל לוי עיצובים ע.מ 034567891, למייל daniel@example.com. בעצם 2500 ש\"ח")
    t = _invoices(h)[0]
    assert t.details["bill_to"] == "דניאל לוי עיצובים"
    assert t.details["company_id"] == "034567891"
    assert t.details["email"] == "daniel@example.com"
    assert t.details["amount"] == "2,000 ₪"  # first value kept; the owner sees the chat quote


def test_received_invoice_is_not_a_request(h):
    _msg(h, "I1", DANIEL, "מצורפת החשבונית שלי לחודש נובמבר")
    assert _invoices(h) == []


def test_sending_the_invoice_closes_the_item(h):
    _msg(h, "I1", DANIEL, "אפשר חשבונית על הפגישה?", ts=now_ts() - 600)
    assert len(_invoices(h)) == 1
    _msg(h, "O1", DANIEL, "", me=1, media="document", filename="חשבונית_1043.pdf")
    assert _invoices(h) == []


def test_owner_promise_creates_invoice_item(h):
    _msg(h, "O1", NOA, "אוציא לך חשבונית מחר בבוקר", me=1)
    inv = _invoices(h)
    assert len(inv) == 1 and inv[0].chat_jid == NOA
    _msg(h, "O2", NOA, "הוצאתי את החשבונית, תבדקי במייל", me=1)
    assert _invoices(h) == []


def test_manual_invoice_and_menu_item(h):
    out = h.say("חשבונית לדניאל 1200 ₪ על עיצוב אתר")
    assert "נוספה" in out and "1,200 ₪" in out
    t = _invoices(h)[0]
    assert t.chat_jid == DANIEL and t.details["for_what"] == "עיצוב אתר"
    out = h.say("דשבורד")
    assert "חשבוניות להוצאה" in out
    menu = h.svc.conv.latest_menu()
    n = next(i + 1 for i, it in enumerate(menu.items) if it.args.get("view") == "invoices")
    assert "דניאל" in h.say(str(n))
    assert "חשבוניות להוצאה" in h.say("סיכום")
    h.say("חשבוניות")
    h.say("סמן כבוצע 1")
    assert _invoices(h) == []
