"""Calendar suggestions: detection, Google link, Apple .ics, manual add, permissions."""

from datetime import timedelta
from urllib.parse import parse_qs, urlparse

from chief.calendar_events import detect
from chief.synthetic import DANIEL, FAMILY, NOA
from chief.timeutil import local_now, now_ts, to_local


def _msg(h, mid, chat, text, me=0, ts=None):
    ts = ts or now_ts()
    h.svc.db.execute(
        "INSERT INTO messages(id, chat_jid, sender, sender_jid, sender_name, content, timestamp, ts, is_from_me, source) "
        "VALUES (?,?,?,?,?,?, datetime(?, 'unixepoch'), ?, ?, 'live')",
        (mid, chat, chat.split("@")[0], chat, "" if me else "דניאל לוי", text, ts, ts, me))
    h.svc.tick()


def _events(h, chat=None, msg=None):
    return [e for e in h.svc.calendar.list(("suggested", "added"), limit=200)
            if (chat is None or e["chat_jid"] == chat) and (msg is None or e["source_message_id"] == msg)]


def test_detect_needs_event_word_and_explicit_time(h):
    now = local_now(h.svc.tz)
    assert detect("נפגש מחר ב-10 במשרד", now)["start"].hour == 10
    assert detect("מחר ב-10", now) is None  # no event word
    assert detect("הפגישה הייתה מעולה", now) is None  # past
    assert detect("הפגישה של מחר בוטלה", now) is None  # cancelled
    assert detect("יש לנו פגישה", now) is None  # no time -> never invented
    z = detect("זום ביום שלישי ב-14:00 https://zoom.us/j/123456", now)
    assert z["kind"] == "זום" and z["location"].startswith("https://zoom.us/j/")


def test_meeting_in_chat_becomes_suggestion_with_google_and_apple(h):
    before = len(_events(h, DANIEL))
    _msg(h, "E1", DANIEL, "מעולה, נפגש מחר ב-10:30 במשרד")
    evs = _events(h, DANIEL, "E1")
    assert len(evs) == 1
    ev = evs[0]
    start = to_local(ev["start_ts"], h.svc.tz)
    assert (start.hour, start.minute) == (10, 30)
    assert start.date() == (local_now(h.svc.tz) + timedelta(days=1)).date()
    # a second message about the same meeting is not a duplicate
    _msg(h, "E2", DANIEL, "מאשר, הפגישה מחר ב-10:30", me=1)
    assert len(_events(h, DANIEL)) == before + 1

    out = h.say("אירועים")
    assert "דניאל" in out and "10:30" in out
    menu = h.svc.conv.latest_menu()
    n = next(i + 1 for i, it in enumerate(menu.items) if it.args.get("event_id") == ev["id"])
    out = h.say(str(n))
    assert "יומן גוגל" in out and "יומן אפל" in out
    out = h.say("1")  # Google link
    url = next(w for w in out.split() if w.startswith("https://calendar.google.com/"))
    q = parse_qs(urlparse(url).query)
    assert q["action"] == ["TEMPLATE"] and "דניאל" in q["text"][0] and q["ctz"] == ["Asia/Jerusalem"]
    assert "authuser" not in q  # no account configured in tests

    h.say(str(n))
    h.say("2")  # Apple .ics
    _, ob = h.channel.sent[-1]
    assert ob.attachment and ob.attachment["mime"] == "text/calendar"
    ics = ob.attachment["data"].decode()
    assert ics.startswith("BEGIN:VCALENDAR") and "BEGIN:VEVENT" in ics and "DTSTART:" in ics
    assert all(len(line.encode()) <= 75 for line in ics.split("\r\n"))

    h.say(str(n))
    out = h.say("3")  # added
    assert "בלו\"ז" in out
    assert h.svc.calendar.get(ev["id"])["status"] == "added"
    assert h.svc.calendar.count_suggested() == len([e for e in _events(h) if e["status"] == "suggested"])


def test_google_account_from_local_config(h):
    h.svc.calendar.google_account = "owner@example.com"
    eid, _ = h.svc.calendar.suggest("פגישה", now_ts() + 86400)
    q = parse_qs(urlparse(h.svc.calendar.google_link(h.svc.calendar.get(eid))).query)
    assert q["authuser"] == ["owner@example.com"]


def test_old_history_message_uses_its_own_date(h):
    # "מחר ב-10" written 3 days ago meant 2 days ago -> already past, no suggestion
    _msg(h, "E1", NOA, "נפגש מחר ב-10", ts=now_ts() - 3 * 86400)
    assert _events(h, NOA) == []


def test_manual_add_and_menu_item(h):
    out = h.say("תכניס ללו\"ז פגישה עם דניאל מחר ב-9")
    assert "נוסף" in out and "יומן גוגל" in out
    ev = next(e for e in h.svc.calendar.list(limit=200) if e["origin"] == "manual")
    assert ev["chat_jid"] == DANIEL and to_local(ev["start_ts"], h.svc.tz).hour == 9
    out = h.say("תכניס ללו\"ז פגישה עם דניאל")
    assert "מתי" in out
    out = h.say("תכניס ללו\"ז אירועים")
    assert "אירועים ללו\"ז" in out
    h.say("תפריט")
    menu = h.svc.conv.latest_menu()
    n = next(i + 1 for i, it in enumerate(menu.items) if it.args.get("view") == "agenda")  # meetings and deadlines
    h.say(str(n))
    menu = h.svc.conv.latest_menu()
    n = next(i + 1 for i, it in enumerate(menu.items) if it.args.get("view") == "events")
    assert "אירועים ללו\"ז" in h.say(str(n))


def test_hidden_chat_events_are_not_detected_or_shown(h):
    _msg(h, "E1", FAMILY, "פגישה מחר ב-12 SECRET-4471")
    assert _events(h, FAMILY) == []
    # an event stored earlier disappears once the chat is purged
    _msg(h, "E2", DANIEL, "זום מחר ב-11")
    assert _events(h, DANIEL, "E2")
    h.svc.perms.purge_chat(DANIEL, delete_raw=False)
    assert h.svc.db.scalar("SELECT COUNT(1) FROM calendar_events WHERE chat_jid = ?", (DANIEL,), 0) == 0
    assert "SECRET-4471" not in h.all_text()


def test_new_meeting_is_notified_once(h):
    _msg(h, "E1", NOA, "נפגשים ביום חמישי ב-16:00 בבית קפה")
    h.svc.tick()
    h.svc.tick()
    texts = [r["text"] for r in h.svc.db.query("SELECT text FROM notifications WHERE kind = 'event'")]
    assert len([t for t in texts if "נועה" in t or "16:00" in t]) == 1
