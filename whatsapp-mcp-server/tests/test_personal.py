"""Personal life, apart from the studio: what to bring to the kindergarten (a reminder the evening before, only
from an explicit day), pickup changes, packages, birthdays and appointments, the shopping list, the morning
digest's own section, strict separation from business screens, a hidden chat and the purge.
Synthetic chats only (fictional 9725000000xx numbers)."""

import json
from datetime import timedelta

from test_projects import VILLA, _chat, _msg, _notes, _pick, _villa

from chief import digest, timeutil
from chief.timeutil import heb_weekday_index, local_dt_at, local_now, now_ts

GAN = "120363000000000091@g.us"
GAN_HIDDEN = "120363000000000092@g.us"
MOM = "972500000093@s.whatsapp.net"
CLINIC = "972500000094@s.whatsapp.net"
COURIER = "972500000095@s.whatsapp.net"
SUPPLIER = "972500000096@s.whatsapp.net"
TEACHER = "972500000097@s.whatsapp.net"


def _at(h, days: int, hh: int, mm: int = 0) -> None:
    """Move the clock to a local time, counted from a fixed Sunday."""
    target = local_dt_at(h.svc.tz, h.sunday + timedelta(days=days), hh, mm).timestamp()
    timeutil.set_clock_offset(0)
    timeutil.set_clock_offset(int(target) - now_ts())


def _svc(make_svc):
    h = make_svc(seeded=False)
    h.svc.settings.set("max_notifications_per_day", 40)
    base = local_now(h.svc.tz)
    h.sunday = base + timedelta(days=(7 - heb_weekday_index(base)) % 7 or 7)
    _at(h, 0, 9)
    return h


def _items(h, kind):
    return [dict(r) for r in h.svc.db.query("SELECT * FROM personal_items WHERE kind = ? ORDER BY id", (kind,))]


def test_kindergarten_bring_and_pickup_reminders(make_svc):
    h = _svc(make_svc)
    _chat(h, GAN, "גן שקד - הורים")
    _msg(h, GAN, "הורים יקרים, מחר יום פיג'מות - נא להביא פיג'מה ובובה", sender=TEACHER, name="הגננת")
    _msg(h, GAN, "בבקשה להביא כובע לטיולים", sender=TEACHER, name="הגננת")  # no day - never invented
    [bring, undated] = _items(h, "bring")
    assert bring["text"] == "להביא פיג'מה ובובה" and bring["due_at"]
    assert undated["due_at"] is None
    assert not _notes(h, "gan_summary") and not _notes(h, "personal_due")  # Sunday morning: nothing yet
    out = h.say("מה להביא לגן")
    assert "פיג'מה" in out and "כובע" in out

    _at(h, 0, 20, 5)  # the evening: one summary with both
    h.svc.tick()
    [summary] = _notes(h, "gan_summary")
    assert "גן שקד" in summary["text"]
    labels = [it[0] for it in json.loads(summary["data"])["items"]]
    assert any("מחר" in lb and "פיג'מה" in lb for lb in labels) and any("כובע" in lb for lb in labels)
    h.svc.tick()
    assert len(_notes(h, "gan_summary")) == 1 and not _notes(h, "personal_due")  # once, no extra reminders

    # a pickup change for tomorrow, posted in the morning: no alert of its own, it waits for the evening summary
    _at(h, 1, 10)
    _msg(h, GAN, "שימו לב: מחר יום קצר, האיסוף ב-12:30", sender=TEACHER, name="הגננת")
    assert not _notes(h, "pickup_change") and len(_notes(h, "gan_summary")) == 1
    _at(h, 1, 20, 5)
    h.svc.tick()
    assert "12:30" in _notes(h, "gan_summary")[-1]["data"]
    _at(h, 2, 7, 35)  # the morning itself
    h.svc.tick()
    assert any("היום: שינוי באיסוף" in n["text"] for n in _notes(h, "personal_due"))


def test_kindergarten_chatter_sends_nothing(make_svc):
    h = _svc(make_svc)
    _chat(h, GAN, "גן שקד - הורים")
    for text in ("בוקר טוב לכולם ☀️", "מה צריך להביא מחר?", "מישהי יודעת מתי הטיול?", "תודה רבה לגננות! 🙏",
                 "איזה כיף היה היום בטיול", "@972500000001 תודה!"):
        _msg(h, GAN, text, sender=MOM, name="הורה")
    _at(h, 0, 20, 5)
    h.svc.tick()
    assert not h.svc.db.query("SELECT 1 FROM personal_items")
    assert not _notes(h, "gan_summary")  # nothing important - no message at all
    assert not h.svc.tasks.list()  # and no follow-ups from the group either


def test_kindergarten_today_goes_out_soon_and_once(make_svc):
    h = _svc(make_svc)
    _chat(h, GAN, "גן שקד - הורים")
    _at(h, 0, 7, 0)
    _msg(h, GAN, "הורים, היום יום לבן - נא להגיע בבגדי לבן", sender=TEACHER, name="הגננת")
    _msg(h, GAN, "הורים, היום יום לבן - נא להגיע בבגדי לבן!!", sender=TEACHER, name="הגננת")  # posted twice
    _msg(h, GAN, "וגם תשלום לוועד 50 ש\"ח בביט עד היום", sender=MOM, name="נציגת ועד")
    assert not _notes(h, "gan_summary")  # the group is still busy
    _at(h, 0, 7, 20)
    h.svc.tick()
    [summary] = _notes(h, "gan_summary")
    labels = [it[0] for it in json.loads(summary["data"])["items"]]
    assert len(labels) == 2 and any("לבן" in lb and "היום" in lb for lb in labels)
    assert any("💳" in lb and "50" in lb for lb in labels)
    _at(h, 0, 20, 5)  # nothing new in the evening: no evening message
    h.svc.tick()
    assert len(_notes(h, "gan_summary")) == 1
    # the summary's items can be opened and closed by number
    h.svc.send_notification(_notes(h, "gan_summary")[0])
    _pick(h, lambda it: it.action == "pitem")
    _pick(h, lambda it: it.action == "pitem_done")
    assert h.svc.db.scalar("SELECT COUNT(1) FROM personal_items WHERE status = 'done'", (), 0) == 1


def test_birthday_appointment_and_package(make_svc):
    h = _svc(make_svc)
    _chat(h, MOM, "אמא ❤️")
    _chat(h, CLINIC, "מרפאת שיניים")
    _chat(h, COURIER, "שליחויות")
    _msg(h, MOM, "אל תשכחי שביום חמישי יום הולדת לסבתא", name="אמא")
    _msg(h, CLINIC, "תזכורת: נקבע לך תור לרופא שיניים ביום שלישי בשעה 16:00", name="מרפאה")
    _msg(h, COURIER, "החבילה שלך ממתינה לאיסוף בלוקר ברחוב הרצל", name="שליח")
    assert len(_items(h, "birthday")) == 1 and len(_items(h, "appointment")) == 1
    [pkg] = _notes(h, "package")
    assert "לוקר" in pkg["text"]

    _at(h, 1, 20, 5)  # Monday evening: tomorrow's appointment
    h.svc.tick()
    texts = [n["text"] for n in _notes(h, "personal_due")]
    assert any("מחר תור" in t and "16:00" in t for t in texts)
    _at(h, 3, 20, 5)  # Wednesday evening: tomorrow's birthday
    h.svc.tick()
    assert any("יום הולדת" in n["text"] for n in _notes(h, "personal_due"))

    # closing an item from the screen
    out = h.say("חבילות")
    assert "לוקר" in out
    _pick(h, lambda it: it.action == "pitem")
    _pick(h, lambda it: it.action == "pitem_done")
    assert _items(h, "package")[0]["status"] == "done"


def test_strict_separation_from_business(make_svc):
    h = _svc(make_svc)
    pid = _villa(h)
    _chat(h, SUPPLIER, "נגרות משה")
    h.svc.domains.set(SUPPLIER, domain="business", role="supplier")
    h.svc.projects.link(pid, SUPPLIER, "confirmed", "test")
    _msg(h, SUPPLIER, "החבילה יצאה למשלוח ותגיע מחר", name="משה")
    _msg(h, VILLA, "יש לי תור לרופא ביום שלישי, נדבר אחרי", name="דנה", sender="972500000071@s.whatsapp.net")
    assert not h.svc.db.query("SELECT 1 FROM personal_items")  # nothing personal from business chats

    _chat(h, GAN, "גן שקד - הורים")
    _msg(h, GAN, "מחר נא להביא בגדים להחלפה", sender=TEACHER, name="הגננת")
    for cmd in ("סקירה שבועית", "פרויקט וילה הרצליה", "כספים"):
        assert "בגדים להחלפה" not in h.say(cmd)
    text, _ = digest.daily(h.svc)
    assert "🏠 אישי" in text and "בגדים להחלפה" in text
    assert text.index("🏠 אישי") > text.index("משימות פתוחות")


def test_hidden_chat_canary_and_purge(make_svc):
    h = _svc(make_svc)
    _chat(h, GAN_HIDDEN, "גן חצב - הורים", policy="hidden")
    _msg(h, GAN_HIDDEN, "מחר נא להביא SECRET-4471", sender=TEACHER, name="הגננת")
    _at(h, 0, 20, 5)
    h.svc.tick()
    assert "SECRET-4471" not in h.say("בית ומשפחה")
    assert "SECRET-4471" not in digest.daily(h.svc)[0]
    assert not any("SECRET-4471" in n["text"] for n in h.svc.db.query("SELECT text FROM notifications"))

    _chat(h, GAN, "גן שקד - הורים")
    _msg(h, GAN, "מחר נא להביא תחפושת", sender=TEACHER, name="הגננת")
    assert _items(h, "bring")
    h.svc.perms.purge_chat(GAN, delete_raw=True)
    assert not h.svc.db.query("SELECT 1 FROM personal_items WHERE chat_jid = ?", (GAN,))


def test_shopping_list(make_svc):
    h = _svc(make_svc)
    out = h.say("תוסיפי לרשימת קניות חלב, ביצים ולחם")
    assert "חלב" in out and "לחם" in out and "3" in out
    out = h.say("רשימת קניות:\nעגבניות\nגבינה צהובה")
    assert "עגבניות" in out and "גבינה צהובה" in out
    assert "כבר ברשימה" in h.say("צריך לקנות חלב")
    out = h.say("רשימת קניות")
    assert "רשימת קניות" in out and "(5)" in out
    out = _pick(h, lambda it: it.label == "חלב")
    assert "~חלב~" in out
    assert "ביצים" in h.say("קניתי ביצים")
    assert {r["item"] for r in h.svc.personal.shop_list()} == {"לחם", "עגבניות", "גבינה צהובה"}
    out = _pick(h, lambda it: it.action == "shop_clear_done")  # the menu of the last list shown
    assert "~חלב~" not in out and "~ביצים~" not in out
    assert "נוקתה" in h.say("נקי את רשימת הקניות")
    assert not h.svc.personal.shop_list(include_done=True)
    assert "תזכורת" in h.say("תזכיר לי לקנות חלב מחר ב-10") or h.svc.db.query("SELECT 1 FROM reminders")


def test_evening_reminder_time_from_chat(make_svc):
    h = _svc(make_svc)
    assert "20:30" in h.say("תזכורות ערב ב-20:30")
    assert h.svc.settings.get("personal_evening_time") == "20:30"
    assert "לא תקינה" in h.say("תזכורות ערב ב-27")
