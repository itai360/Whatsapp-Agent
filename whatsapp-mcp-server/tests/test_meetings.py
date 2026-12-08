"""Meetings, documents and the knowledge search: the prep page the evening before, the nudge after,
a meeting summary (typed or voice) applied only after the owner confirms, a client version that is a
draft with an approval code, document types and versions, and a search that never shows a hidden chat.
Synthetic chats only (fictional 9725000000xx numbers)."""

from datetime import timedelta

from test_projects import DANA, VILLA, _chat, _msg, _notes, _pick, _villa

from chief import timeutil
from chief.knowledge import classify
from chief.meetings import parse, split_header
from chief.permissions import OWNER_NOTES
from chief.timeutil import local_dt_at, local_now, now_ts

SUMMARY = ("סיכום פגישה עם דנה - וילה הרצליה:\n"
           "סגרנו אריחים אפורים לאמבטיה.\n"
           "הארון במטבח יהיה בגובה 240 ס\"מ.\n"
           "דנה תשלח תמונות של הידיות עד יום ראשון.\n"
           "אני צריכה לשלוח לנגר מידות מעודכנות.\n"
           "עוד לא החלטנו על התאורה בסלון.")


class FakeTranscriber:
    def __init__(self, text):
        self.text = text

    def available(self):
        return True

    def transcribe(self, path):
        return self.text, "he"


def test_summary_is_split_into_its_parts():
    header, body = split_header(SUMMARY)
    assert header == "עם דנה - וילה הרצליה"
    d = parse(body)
    assert [x["item"] for x in d["decisions"]] == ["אריח"]
    assert d["changes"][0]["item"] == "ארון" and d["changes"][0]["space"] == "מטבח"
    assert d["them"][0]["who"] == "דנה"
    assert d["me"][0]["text"].startswith("אני צריכה לשלוח לנגר")
    assert d["questions"][0]["text"].endswith("?")
    assert d["notes"] == []


def test_meeting_summary_is_a_draft_until_applied_then_feeds_the_project(make_svc):
    h = make_svc(seeded=False)
    pid = _villa(h)
    _msg(h, VILLA, "אפשר שגובה הארון במטבח יהיה 220 ס\"מ?", sender=DANA, name="דנה")
    [old] = h.svc.design.changes(pid)

    out = h.say(SUMMARY)
    assert "סיכום פגישה" in out and "וילה הרצליה" in out and "✅ *סוכם:*" in out and "❓ *נשאר פתוח:*" in out
    # nothing goes into the system before the owner confirms
    assert not h.svc.db.scalar("SELECT COUNT(1) FROM decisions WHERE chat_jid = ?", (OWNER_NOTES,), 0)
    assert not h.svc.tasks.list(project_id=pid, limit=50)

    out = _pick(h, lambda it: it.action == "meeting_apply")
    assert "הוכנס למערכת" in out and "1 החלטות" in out and "2 משימות" in out
    # the client version is a draft with an approval code - nothing is sent
    draft = _pick(h, lambda it: it.action == "meeting_client")
    assert "סגרנו" in draft and "היי דנה" in draft
    assert h.outbox() == []
    assert h.svc.db.scalar("SELECT COUNT(1) FROM approvals WHERE status = 'pending' AND recipient_jid = ?", (VILLA,), 0) == 1

    decisions = h.svc.design.decisions(pid)
    assert any(d["subject"] == "אריח באמבטיה" and d["status"] == "approved" for d in decisions)
    assert h.svc.db.scalar("SELECT COUNT(1) FROM decisions WHERE project_id = ? AND status = 'pending'", (pid,), 0) == 1
    changes = {c["id"]: c for c in h.svc.design.changes(pid, statuses=("requested", "approved", "needs_clarification", "superseded"))}
    assert changes[old["id"]]["status"] == "superseded"  # what was agreed replaces the earlier request
    new = [c for c in changes.values() if c["origin"] == "meeting"]
    assert len(new) == 1 and new[0]["status"] == "approved" and "240" in new[0]["request"]
    tasks = h.svc.tasks.list(project_id=pid, limit=50)
    mine = [t for t in tasks if t.kind == "task"]
    theirs = [t for t in tasks if t.kind == "client_wait"]
    assert len(mine) == 1 and mine[0].due_at is None  # no date in her words - none invented
    assert len(theirs) == 1 and theirs[0].due_at and theirs[0].chat_jid == VILLA
    assert "240" in h.say("רשימה לאוטוקאד של וילה הרצליה")

    # applying again changes nothing
    nid = h.svc.db.scalar("SELECT id FROM meeting_notes ORDER BY id DESC LIMIT 1")
    assert h.svc.meetings.apply(nid) == {}
    assert len(h.svc.tasks.list(project_id=pid, limit=50)) == 2
    assert "כדי שאסדר סיכום פגישה" in h.say("סיכום פגישה")


def test_voice_note_summary_and_discard(make_svc):
    h = make_svc(seeded=False)
    _villa(h)
    h.svc.transcriber = FakeTranscriber("סיכום פגישה בוילה הרצליה. החלטנו על פרקט אלון בסלון. "
                                        "אני צריכה להכין הדמיה חדשה למטבח.")
    out = h.say("", media_type="audio", local_path="/tmp/none.ogg")
    assert "שמעתי" in out and "סיכום פגישה" in out and "פרויקט וילה הרצליה" in out
    out = _pick(h, lambda it: it.action == "meeting_discard")
    assert "נמחק" in out
    assert not h.svc.db.scalar("SELECT COUNT(1) FROM decisions", (), 0)
    assert not h.svc.tasks.list(limit=50)


def test_summary_without_a_known_project_asks_which(make_svc):
    h = make_svc(seeded=False)
    pid = _villa(h)
    out = h.say("סיכום פגישה: סגרנו ידיות שחורות לארונות. הם ישלחו הצעת מחיר")
    assert "לא זיהיתי לאיזה פרויקט" in out
    _pick(h, lambda it: it.action == "meeting_pick")
    out = _pick(h, lambda it: it.args.get("project_id") == pid)
    assert "פרויקט וילה הרצליה" in out
    _pick(h, lambda it: it.action == "meeting_apply")
    assert h.svc.design.decisions(pid)


def _at(ts):
    timeutil.set_clock_offset(0)
    timeutil.set_clock_offset(ts - now_ts())


def _tomorrow_plus(days, hh, mm=0):
    tz = timeutil.tz_of("Asia/Jerusalem")
    return int(local_dt_at(tz, local_now(tz) + timedelta(days=days), hh, mm).timestamp())


def test_prep_page_the_evening_before_and_a_nudge_after(make_svc):
    h = make_svc(seeded=False)
    _villa(h)
    h.svc.settings.set("max_notifications_per_day", 20)
    _msg(h, VILLA, "אפשר להגביה את הארון במטבח?", sender=DANA, name="דנה")
    _msg(h, VILLA, "בעצם להנמיך את הארון במטבח", sender=DANA, name="דנה")
    start = _tomorrow_plus(2, 10)
    h.svc.calendar.suggest("פגישה עם דנה", start, chat_jid=VILLA, chat_name="וילה", status="added")
    h.svc.tick()
    assert not _notes(h, "meeting_prep")  # not before the evening before

    _at(h.svc.meetings.prep_at(start) + 60)
    h.svc.tick()
    [note] = _notes(h, "meeting_prep")
    assert "הכנה לפגישה" in note["text"] and "מחר 10:00" in note["text"] and "לסגור בפגישה" in note["text"]
    assert "ארון" in note["text"]
    h.svc.scheduler.tick()
    assert "הכנה לפגישה" in h.all_text()
    out = _pick(h, lambda it: it.action == "project_open")
    assert "וילה הרצליה" in out
    h.svc.tick()
    assert len(_notes(h, "meeting_prep")) == 1  # once

    _at(start + 3600 + 30 * 60)
    h.svc.tick()
    [after] = _notes(h, "meeting_after")
    assert "סיכום פגישה" in after["text"]


def test_no_prep_for_a_meeting_without_a_project(make_svc):
    h = make_svc(seeded=False)
    _villa(h)
    start = _tomorrow_plus(2, 9)
    h.svc.calendar.suggest("רופא שיניים", start, status="added")
    _at(h.svc.meetings.prep_at(start) + 60)
    h.svc.tick()
    assert not _notes(h, "meeting_prep")
    assert "לא מצאתי פגישה קרובה" in h.say("הכנה לפגישה")
    out = h.say("הכנה לפגישה וילה הרצליה")  # no meeting on the calendar: prepare for the project itself
    assert "הכנה לפגישה" in out and "פרויקט וילה הרצליה" in out


def test_document_types_versions_and_the_latest_plan(make_svc):
    assert classify("תוכנית חשמל v2.pdf") == {"doc_type": "plan", "plan_set": "חשמל", "version": "2"}
    assert classify("הצעת מחיר נגרות.pdf")["doc_type"] == "quote"
    assert classify("IMG_1234.jpg", "", "image") is None  # a plain photo is not a document
    assert classify("חוזה עיצוב - סופי.pdf")["version"] == "סופי"
    h = make_svc(seeded=False)
    pid = _villa(h)
    _msg(h, VILLA, "", me=1, media="document", filename="חשמל_v2.pdf", ts=now_ts() - 86400)
    _msg(h, VILLA, "", me=1, media="document", filename="חשמל_v3.pdf")
    _msg(h, VILLA, "מצרפת הצעה", sender=DANA, name="דנה", media="document", filename="הצעת מחיר מטבחים.pdf")
    out = h.say("הגרסה האחרונה של תוכנית החשמל בוילה")
    assert "חשמל_v3.pdf" in out and "גרסה 3" in out and "שלחי לי את הקובץ" in out
    out = h.say("תוכניות של וילה הרצליה")
    assert "חשמל_v3.pdf" in out and "⭐ אחרונה" in out and "חשמל_v2.pdf" in out and "מטבחים" not in out
    out = h.say("מסמכים של וילה הרצליה")
    assert "הצעת מחיר מטבחים.pdf" in out and "🧾" in out
    # hidden chat: its documents vanish; purge removes them
    h.svc.perms.set(VILLA, "hidden")
    assert "לא מצאתי קבצים" in h.say("תוכניות של וילה הרצליה")
    h.svc.perms.purge_chat(VILLA, delete_raw=True)
    assert not h.svc.db.scalar("SELECT COUNT(1) FROM doc_meta WHERE chat_jid = ?", (VILLA,), 0)
    assert pid


def test_knowledge_search_finds_organised_items_but_never_a_hidden_chat(make_svc):
    h = make_svc(seeded=False)
    pid = _villa(h)
    secret = "120363000000000077@g.us"
    _chat(h, secret, "קבוצה סודית", policy="hidden")
    _msg(h, secret, "בחרנו אריחים SECRET-4471 לאמבטיה", sender=DANA, name="דנה")
    _msg(h, VILLA, "בחרנו אריחים בגוון אפור לאמבטיה", sender=DANA, name="דנה")
    h.say("סיכום פגישה בוילה הרצליה: סגרנו שהאריחים במקלחת יהיו מט.")
    _pick(h, lambda it: it.action == "meeting_apply")
    out = h.say("מה ידוע על האריחים?")
    assert "מה ידוע על" in out and "אפור" in out and "מט" in out and "SECRET-4471" not in out
    h.svc.perms.set(VILLA, "hidden")
    out = h.say("מה ידוע על האריחים")
    assert "אפור" not in out and "מט" in out  # her own meeting notes stay hers
    assert "SECRET-4471" not in h.all_text()
    assert pid
