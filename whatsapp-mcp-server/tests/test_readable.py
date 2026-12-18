"""Every item reads as a sentence: who and what in bold, by when in words, and whose words the quote is."""

from datetime import timedelta

from test_projects import _chat, _daytime

from chief.readable import clean, fmt_due
from chief.timeutil import local_dt_at, local_now, now_ts
from chief.views import task_line

CLIENT = "972500000081@s.whatsapp.net"
STUDIO = "120363000000000081@g.us"


def _line(h, title, kind, **kw):
    tid, _ = h.svc.tasks.create(title, kind, merge=False, **kw)
    return task_line(h.svc.tasks.get(tid), h.svc, 1)


def test_items_say_who_and_what(make_svc):
    h = make_svc(seeded=False)
    _chat(h, CLIENT, "נועה")
    _chat(h, STUDIO, "צוות סטודיו")
    ago = now_ts() - 2 * 86400
    line = _line(h, "לענות לנועה: אפשר לקבל את הלוגו?", "followup", person_name="נועה", chat_jid=CLIENT,
                 chat_name="נועה", quote="אפשר לקבל את הלוגו?", waiting_since=ago)
    assert line.startswith("1. *נועה מחכה לתשובה ממך*") and "כבר יומיים" in line
    assert 'ההודעה: "אפשר לקבל את הלוגו?"' in line

    line = _line(h, "לענות לאורי (צוות סטודיו): @אתה תוכל לאשר?", "followup", person_name="אורי",
                 chat_jid=STUDIO, chat_name="צוות סטודיו", quote="@אתה תוכל לאשר את הסקיצות?")
    assert "*אורי מחכה לתשובה ממך (בקבוצה צוות סטודיו)*" in line
    assert "@" not in line  # no mention codes

    line = _line(h, "הבטחת לדניאל: אשלח לך הצעת מחיר עד חמישי", "commitment", person_name="דניאל",
                 chat_jid=CLIENT, chat_name="דניאל", quote="אשמח להצעת מחיר", due_at=now_ts() - 3600)
    assert "*הבטחת לדניאל*" in line and 'כתבת: "אשלח לך הצעת מחיר עד חמישי"' in line
    assert "⚠️ המועד עבר" in line and "הבטחת לדניאל:" not in line  # her words are labelled, not glued on

    line = _line(h, "הצעת מחיר מנגרות משה", "client_wait", person_name="נגרות משה", chat_jid=CLIENT,
                 chat_name="נגרות משה", quote="תשלחו הצעת מחיר למטבח", waiting_since=now_ts() - 3 * 86400)
    assert "*את מחכה להצעת מחיר מנגרות משה*" in line and 'כתבת: "תשלחו הצעת מחיר למטבח"' in line

    line = _line(h, "לעבור על קובץ ממירב: דוח.xlsx", "followup", person_name="מירב", chat_jid=CLIENT,
                 chat_name="מירב", quote="📎 דוח.xlsx")
    assert "*קובץ חדש ממירב*" in line and "📎 דוח.xlsx" in line

    line = _line(h, "להתקשר לחשמלאי", "task", origin="manual")
    assert line == "1. *להתקשר לחשמלאי*"  # what she wrote herself stays as she wrote it


def test_dates_in_words_without_an_invented_hour(make_svc):
    h = make_svc(seeded=False)
    tz = h.svc.tz
    tomorrow = local_now(tz).date() + timedelta(days=1)
    assert fmt_due(int(local_dt_at(tz, tomorrow, 18, 0).timestamp()), tz) == "מחר"  # "עד מחר" - no hour was said
    assert fmt_due(int(local_dt_at(tz, tomorrow, 12, 0).timestamp()), tz) == "מחר ב-12:00"
    assert clean("@972500000001 תוכל לבדוק?") == "תוכל לבדוק?"


def test_alert_says_what_to_do(make_svc):
    h = make_svc(seeded=False)
    _daytime(h)
    _chat(h, CLIENT, "נועה")
    tid, _ = h.svc.tasks.create("לענות לנועה: דחוף!", "followup", person_name="נועה", chat_jid=CLIENT,
                                chat_name="נועה", quote="דחוף! צריך את התוכנית היום", priority="urgent", merge=False)
    h.svc.notifier.add("urgent", "🔥 *הודעה דחופה מנועה*", f"urgent:{tid}", task_id=tid, chat_jid=CLIENT, urgent=True)
    h.svc.scheduler.tick()
    out = h.all_text()
    assert "מה לעשות? השיבי מספר:" in out and "✍️ נסחי תשובה" in out and "🔕 אל תזכירי שוב" in out
    assert "תזכיר מחר" not in out  # the same feminine commands as everywhere else


def test_stale_what_to_write_question_does_not_capture_later_questions(make_svc):
    h = make_svc(seeded=False)
    _chat(h, CLIENT, "נועה")
    drafts = "SELECT COUNT(1) FROM approvals WHERE recipient_jid = ?"
    assert "מה לכתוב לנועה" in h.say("נסחי תשובה לנועה")
    h.say("משימות")  # she moved on
    h.say("מה נועה אמרה על הלוגו?")
    assert h.svc.db.scalar(drafts, (CLIENT,), 0) == 0  # a question is not a reply to Noa
    h.say("נסחי תשובה לנועה")
    h.say("היי נועה, מצרפת את הקובץ")  # answered right away: this is the draft
    assert h.svc.db.scalar(drafts, (CLIENT,), 0) == 1


def test_lists_and_alerts_use_plain_words(make_svc):
    from types import SimpleNamespace

    from chief.readable import label, media_name

    h = make_svc(seeded=False)
    _chat(h, CLIENT, "נועה")
    tid, _ = h.svc.tasks.create("לענות לנועה: @אתה מה עם הלוגו?", "followup", person_name="נועה", chat_jid=CLIENT,
                                chat_name="נועה", quote="@אתה מה עם הלוגו?", merge=False)
    t = h.svc.tasks.get(tid)
    assert label(t) == 'נועה מחכה לתשובה ממך: "מה עם הלוגו?"'
    assert media_name(SimpleNamespace(media_type="audio", filename="voice.ogg")) == "🎙️ הקלטה"
    assert media_name(SimpleNamespace(media_type="document", filename="תוכנית.pdf")) == "📎 תוכנית.pdf"


def test_weekly_digest_lists_each_item_once(h):
    from chief import digest

    text, items = digest.weekly(h.svc)
    ids = [i.args["task_id"] for i in items if "task_id" in i.args]
    assert ids and len(ids) == len(set(ids))  # the week plan part skips what the digest already listed
    assert "השבוע" in text and "1 מהם" not in text
