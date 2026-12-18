"""The agent answers what she wrote: a greeting, one day, one person, one question - not the whole menu."""

from test_projects import _chat, _msg

from chief.nlu import parse

NOA = "972500000091@s.whatsapp.net"
SECRET = "120363000000000091@g.us"


def test_phrases_reach_the_right_answer():
    cases = {"היי": "greet", "בוקר טוב!": "greet", "מה נשמע": "greet", "תפריט": "menu",
             "מה יש לי היום?": "today", "מה יש מחר": "today", "מה הלו\"ז היום": "today",
             "מה צריך לעשות היום": "today", "מה עם דניאל?": "about", "מה חדש אצל נועה": "about",
             "כל הפקודות": "help_full", "עזרה": "help", "מה נועה אמרה על הלוגו?": "ask", "מחר": "snooze"}
    for text, name in cases.items():
        assert parse(text).name == name, text
    assert parse("מה יש לי מחר?").args["day"] == "מחר"


def test_greeting_is_short_and_points_at_what_matters(h):
    out = h.say("היי")
    assert out.startswith("👋") and "מרכז השליטה" not in out
    assert "⚠️ המועד עבר" in out and "*תפריט*" in out
    assert len(out.splitlines()) < 12


def test_today_is_about_today(h):
    out = h.say("מה יש לי היום?")
    assert out.startswith("📅 *היום") and "🔎" not in out  # not a search for the word "יום"
    assert "עבר המועד" in out
    tomorrow = h.say("מה יש לי מחר?")
    assert tomorrow.startswith("📅 *מחר") and "עבר המועד" not in tomorrow


def test_about_a_person(h):
    out = h.say("מה עם דניאל?")
    assert "👤 *דניאל לוי*" in out and "📌 מה פתוח" in out and "ההודעות האחרונות" in out
    assert "את: \"" in out  # her own messages say "את", not "אני"
    assert "✍️ נסחי תשובה לדניאל לוי" in out


def test_question_answers_in_full_sentences(h):
    out = h.say("מה נועה אמרה על הלוגו?")
    assert "בשיחה עם נועה כהן" in out and "ואפשר גם גרסה בשחור לבן של הלוגו?" in out
    assert "…" not in out.split("\n")[1]  # the message itself, not a cut fragment


def test_reminder_keeps_her_words_and_understands_when(make_svc):
    h = make_svc(seeded=False)
    rows = "SELECT text FROM reminders ORDER BY id"
    assert "להתקשר לחשמלאי" in h.say("תזכירי לי מחר להתקשר לחשמלאי")
    assert "לקנות חלב" in h.say("תזכירי לי לקנות חלב")
    assert "אזכיר לך" in h.say("בעוד שעה")  # the answer to "מתי להזכיר?"
    h.say("תזכירי לי לשלם ארנונה")
    h.say("מחר ב-10")
    assert [r[0] for r in h.svc.db.query(rows)] == ["להתקשר לחשמלאי", "לקנות חלב", "לשלם ארנונה"]


def test_short_help_and_full_list(make_svc):
    h = make_svc(seeded=False)
    short = h.say("עזרה")
    assert "מה יש לי היום" in short and "*כל הפקודות*" in short and len(short.splitlines()) <= 12
    assert "SND" in h.say("כל הפקודות")


def test_answers_never_show_hidden_chats(make_svc):
    h = make_svc(seeded=False)
    _chat(h, NOA, "נועה")
    _chat(h, SECRET, "משפחת סוד")
    _msg(h, SECRET, "הקוד לכספת SECRET-4471", sender=NOA, name="נועה")
    h.svc.perms.set(SECRET, "hidden")
    for q in ("מה עם משפחת סוד?", "מה כתבו על הכספת?", "מה יש לי היום?", "היי"):
        assert "SECRET-4471" not in h.say(q), q
