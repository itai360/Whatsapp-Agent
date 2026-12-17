"""Money, leads, the Thursday review and the week plan: amounts and VAT, quote versions and deviations,
exclusions, comparison, a payment reported by someone else that is never marked paid by itself, delivery
reminders from an explicit date only, missing quotes, a first contact that gets a draft (never an automatic
answer), and nothing from a hidden chat. Synthetic chats only (fictional 9725000000xx numbers)."""

from datetime import timedelta

from test_projects import VILLA, _chat, _daytime, _msg, _notes, _pick, _villa

from chief import timeutil
from chief.finance import amounts, exclusions, gross, money_vat, vat_of
from chief.timeutil import heb_weekday_index, local_dt_at, local_now, now_ts

KITCHEN_A = "972500000081@s.whatsapp.net"
KITCHEN_B = "972500000082@s.whatsapp.net"
LEAD = "972500000083@s.whatsapp.net"


def _supplier(h, jid, name, pid):
    _chat(h, jid, name)
    h.svc.domains.set(jid, domain="business", role="supplier")
    h.svc.projects.link(pid, jid, "confirmed", "test")


def test_amounts_vat_and_exclusions():
    assert amounts("ההצעה: 12,500 ₪ + מע\"מ") == [12500.0]
    assert amounts("₪4,800 כולל מע\"מ") == [4800.0]
    assert amounts("זה יעלה בערך 18 אלף") == [18000.0]
    assert amounts("נפגש ב-10.12 בשעה 14:30, ארון 240 ס\"מ") == []  # dates and sizes are not money
    assert vat_of("12,500 + מע\"מ") == "plus" and vat_of("כולל מע\"מ") == "incl" and vat_of("12,500") == ""
    assert vat_of("המחיר לא כולל מע\"מ") == "plus"
    assert gross(10000, "plus") == 11800
    assert "11,800" in money_vat(10000, "plus")
    assert exclusions("המחיר לא כולל הובלה והתקנה. ללא מע\"מ") == "הובלה והתקנה"


def test_quotes_versions_deviation_and_comparison(make_svc):
    h = make_svc(seeded=False)
    pid = _villa(h)
    h.svc.settings.set("max_notifications_per_day", 30)
    _supplier(h, KITCHEN_A, "מטבחי אלון", pid)
    _supplier(h, KITCHEN_B, "מטבחי ברוש", pid)
    _msg(h, KITCHEN_A, "", me=1)  # placeholder so the chats exist in order
    _msg(h, KITCHEN_A, "הצעת מחיר למטבח: 40,000 ₪ + מע\"מ. לא כולל התקנה והובלה", name="אלון")
    _msg(h, KITCHEN_B, "הצעת מחיר למטבח 45,000 ש\"ח כולל מע\"מ", name="ברוש")
    _msg(h, KITCHEN_A, "עדכון הצעת מחיר למטבח: 48,000 ₪ + מע\"מ", name="אלון")
    [changed] = _notes(h, "quote_changed")
    assert "גרסה 2" in changed["text"] and "+20%" in changed["text"]
    rows = h.svc.finance.items(pid, kinds=("quote_in",))
    assert {r["counterparty"] for r in rows} == {"אלון", "ברוש"}  # version 1 of אלון was superseded
    out = h.say("השווי הצעות למטבח בוילה הרצליה")
    assert out.index("ברוש") < out.index("אלון")  # 45,000 with VAT < 48,000 + VAT
    assert "הזולה" in out and "לא כולל" in out

    # a payment request above the quote is flagged; it is never paid by itself
    _msg(h, KITCHEN_B, "מצרף חשבונית לתשלום: 52,000 ₪ כולל מע\"מ", name="ברוש")
    [dev] = _notes(h, "finance_deviation")
    assert "חריגה" in dev["text"] and "16%" in dev["text"]
    out = h.say("כספים של וילה הרצליה")
    assert "לשלם" in out and "ברוש" in out and "הצעות שהתקבלו" in out
    pay = h.svc.finance.items(pid, kinds=("payment_due",))[0]
    assert pay["direction"] == "out" and pay["status"] == "open"


def test_payment_reported_asks_and_own_payment_closes(make_svc):
    h = make_svc(seeded=False)
    _daytime(h)
    pid = _villa(h)
    _supplier(h, KITCHEN_A, "מטבחי אלון", pid)
    _msg(h, KITCHEN_A, "", me=1)
    _msg(h, VILLA, "דנה, נא להעביר את התשלום השני: 15,000 ₪ + מע\"מ", me=1)
    collect = h.svc.finance.items(pid, kinds=("payment_due",))
    assert len(collect) == 1 and collect[0]["direction"] == "in"
    _msg(h, VILLA, "העברתי את התשלום 🙏", sender="972500000071@s.whatsapp.net", name="דנה")
    [rep] = _notes(h, "payment_reported")
    assert "לסמן כשולם" in rep["text"]
    assert h.svc.finance.get(collect[0]["id"])["status"] == "open"  # never by itself
    h.svc.scheduler.tick()
    out = _pick(h, lambda it: it.action == "fin_set")
    assert "עודכן" in out and h.svc.finance.get(collect[0]["id"])["status"] == "done"

    _msg(h, KITCHEN_A, "יש לשלם מקדמה 5,000 ₪", name="אלון")
    [due] = h.svc.finance.items(pid, kinds=("payment_due",))
    _msg(h, KITCHEN_A, "שילמתי את המקדמה", me=1)  # her own word closes her own payment
    assert h.svc.finance.get(due["id"])["status"] == "done"


def test_delivery_reminder_only_from_an_explicit_date_and_missing_quotes(make_svc):
    h = make_svc(seeded=False)
    pid = _villa(h)
    h.svc.settings.set("max_notifications_per_day", 30)
    _supplier(h, KITCHEN_A, "מטבחי אלון", pid)
    _msg(h, KITCHEN_A, "", me=1)
    _msg(h, KITCHEN_A, "המטבח יגיע בקרוב", name="אלון")
    assert not h.svc.finance.items(pid, kinds=("delivery",))  # no date - nothing to remind
    _msg(h, KITCHEN_A, "אספקה של המטבח מחרתיים בבוקר", name="אלון")
    [d] = h.svc.finance.items(pid, kinds=("delivery",))
    assert d["due_at"]
    tz = timeutil.tz_of("Asia/Jerusalem")
    eve = int(local_dt_at(tz, timeutil.to_local(d["due_at"], tz) - timedelta(days=1), 18, 5).timestamp())
    timeutil.set_clock_offset(0)
    timeutil.set_clock_offset(eve - now_ts())
    h.svc.tick()
    [r] = _notes(h, "finance_due")
    assert "מחר: אספקה" in r["text"]

    # a quote she asked for that did not come shows as missing, and closes when it arrives
    other = "972500000084@s.whatsapp.net"
    _supplier(h, other, "תאורת אור", pid)
    _msg(h, other, "היי, אפשר הצעת מחיר לגופי התאורה לסלון?", me=1)
    assert [t.title for t in h.svc.finance.missing_quotes(pid)] == ["הצעת מחיר מתאורת אור"]
    assert "עוד לא הגיעו" in h.say("כספים של וילה הרצליה")
    _msg(h, other, "הצעת מחיר לתאורה: 9,200 ₪ + מע\"מ", name="אור")
    assert h.svc.finance.missing_quotes(pid) == []


def test_lead_gets_an_alert_and_a_draft_never_an_answer(make_svc):
    h = make_svc(seeded=False)
    _daytime(h)
    _villa(h)
    _chat(h, LEAD, "מיכל כהן")
    _msg(h, LEAD, "היי, ראיתי את העבודות שלך באינסטגרם ואשמח לשמוע פרטים על עיצוב לדירה בתל אביב", name="מיכל")
    [note] = _notes(h, "new_lead")
    assert "פנייה חדשה" in note["text"]
    h.svc.scheduler.tick()
    out = _pick(h, lambda it: it.action == "lead_draft")
    assert "תודה שפנית" in out and "אשר" in out
    assert h.outbox() == []  # nobody gets an automatic answer
    out = h.say("לידים")
    assert "מיכל" in out and "חדשה" in out
    # her reply moves it on; a won lead becomes a project
    _msg(h, LEAD, "היי מיכל, שמחה לשמוע!", me=1)
    [lead] = h.svc.leads.list()
    assert lead["status"] == "contacted"
    pid = h.svc.leads.won(lead["id"])
    assert h.svc.projects.get(pid)["status"] == "active" and LEAD in h.svc.projects.chats(pid)
    # a known client is never a lead
    client = "972500000085@s.whatsapp.net"
    _chat(h, client, "רונית")
    h.svc.domains.set(client, domain="business", role="client")
    _msg(h, client, "ראיתי את העבודות שלך ואשמח לשמוע על עיצוב למשרד", name="רונית")
    assert len(_notes(h, "new_lead")) == 1


def test_review_and_week_plan(make_svc):
    h = make_svc(seeded=False)
    pid = _villa(h)
    _supplier(h, KITCHEN_A, "מטבחי אלון", pid)
    _msg(h, KITCHEN_A, "", me=1)
    _msg(h, KITCHEN_A, "יש לשלם 3,000 ₪ עד יום חמישי", name="אלון")
    out = h.say("סקירה שבועית")
    assert "סקירה עסקית" in out and "וילה הרצליה" in out and "לשלם" in out
    out = h.say("תכנון השבוע")
    assert "תכנון השבוע" in out
    # the Thursday review goes out once, on Thursday at 16:00
    tz = timeutil.tz_of("Asia/Jerusalem")
    now = local_now(tz)
    days = (4 - heb_weekday_index(now)) % 7 or 7
    thu = int(local_dt_at(tz, now + timedelta(days=days), 16, 1).timestamp())
    timeutil.set_clock_offset(0)
    timeutil.set_clock_offset(thu - now_ts())
    before = h.all_text().count("סקירה עסקית שבועית")
    h.svc.scheduler.tick()
    h.svc.scheduler.tick()
    assert h.all_text().count("סקירה עסקית שבועית") == before + 1
    assert h.say("בטל סקירה שבועית").startswith("📊")
    assert h.svc.settings.get("review_enabled") is False


def test_hidden_chat_money_never_shows(make_svc):
    h = make_svc(seeded=False)
    pid = _villa(h)
    _supplier(h, KITCHEN_A, "מטבחי אלון", pid)
    _msg(h, KITCHEN_A, "", me=1)
    _msg(h, KITCHEN_A, "הצעת מחיר SECRET-4471 למטבח: 40,000 ₪", name="אלון")
    assert h.svc.finance.items(pid)
    h.svc.perms.set(KITCHEN_A, "hidden")
    assert not h.svc.finance.items(pid)
    out = h.say("כספים של וילה הרצליה") + h.say("סקירה שבועית") + h.say("מה ידוע על מטבח")
    assert "SECRET-4471" not in out and "40,000" not in out
    h.svc.perms.purge_chat(KITCHEN_A, delete_raw=True)
    assert not h.svc.db.scalar("SELECT COUNT(1) FROM finance_items WHERE chat_jid = ?", (KITCHEN_A,), 0)
