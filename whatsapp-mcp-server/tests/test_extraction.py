"""Follow-up / commitment detection and automatic resolution rules."""

import itertools

import pytest

from chief import timeutil
from chief.synthetic import OWNER

C = "972500000099@s.whatsapp.net"
G = "120363000000000099@g.us"
_n = itertools.count(1)


@pytest.fixture
def x(make_svc):
    h = make_svc(seeded=False)
    db = h.svc.db
    now = timeutil.now_ts()
    for jid, name, grp in ((C, "רון לקוח", 0), (G, "קבוצת פרויקט", 1)):
        db.execute("INSERT INTO chats(jid, name, is_group, last_ts) VALUES (?,?,?,?)", (jid, name, grp, now))
        db.execute("INSERT INTO chat_policy(jid, policy, updated_at, updated_by) VALUES (?, 'read_send', ?, 't')",
                   (jid, now))
    h.msg = lambda *a, **k: _msg(h, *a, **k)
    return h


def _msg(h, chat, text, me=False, ago=0, mention=False, quoted="", media="", filename=""):
    mid = f"X{next(_n)}"
    ts = timeutil.now_ts() - ago
    sender = OWNER if me else ("972500000077@s.whatsapp.net" if chat == G else chat)
    h.svc.db.execute(
        "INSERT INTO messages(id, chat_jid, sender, sender_jid, sender_name, content, timestamp, ts, is_from_me, "
        "mentions_me, quoted_id, media_type, filename, source) VALUES (?,?,?,?,?,?, datetime(?, 'unixepoch'), ?,?,?,?,?,?, 'live')",
        (mid, chat, sender.split("@")[0], sender, "" if me else "רון", text, ts, ts, int(me), int(mention), quoted,
         media, filename))
    h.svc.extractor.run()
    return mid


def open_items(h, kind=None):
    return h.svc.tasks.list(kinds=(kind,) if kind else None, include_snoozed=True)


def test_question_creates_followup_and_reply_resolves_it(x):
    x.msg(C, "מתי אפשר לקבל את ההצעה?", ago=3600)
    assert [t.kind for t in open_items(x)] == ["quote"]
    x.msg(C, "שלחתי לך עכשיו את ההצעה", me=True)
    assert open_items(x) == []
    closed = x.svc.tasks.list(statuses=("done",))
    assert closed and closed[0].closed_at and not closed[0].manual_lock


def test_thanks_is_not_a_task(x):
    x.msg(C, "תודה רבה! 🙏")
    x.msg(C, "סבבה")
    assert open_items(x) == []


def test_group_message_only_counts_when_owner_is_mentioned(x):
    x.msg(G, "מישהו יודע מתי הפגישה?")
    assert open_items(x) == []
    x.msg(G, "@972500000001 תוכל לבדוק את זה עד מחר?", mention=True)
    items = open_items(x)
    assert len(items) == 1 and items[0].kind == "followup"


def test_owner_ack_does_not_resolve(x):
    x.msg(C, "אפשר לקבל את הקבצים?", ago=600)
    x.msg(C, "👍", me=True)
    assert len(open_items(x)) == 1


def test_deferral_turns_request_into_commitment(x):
    x.msg(C, "אפשר לקבל את הקבצים?", ago=600)
    x.msg(C, "אבדוק ואחזור אליך", me=True)
    items = open_items(x)
    assert len(items) == 1 and items[0].kind == "commitment"


def test_promise_keeps_client_deadline_and_quote(x):
    x.msg(C, "צריך את המצגת עד ה-20/12 בבקשה", ago=600)
    x.msg(C, "אשלח לך השבוע", me=True)
    (t,) = open_items(x)
    assert t.kind == "commitment"
    assert timeutil.to_local(t.due_at, x.svc.tz).day == 20
    assert "המצגת" in t.quote and "אשלח לך השבוע" in t.title


def test_promise_with_own_date(x):
    x.msg(C, "אשלח לך את הסקיצות מחר", me=True)
    (t,) = open_items(x)
    assert t.kind == "commitment" and t.due_at


def test_fulfilment_closes_commitment(x):
    x.msg(C, "אשלח לך את החוזה מחר", me=True, ago=3600)
    x.msg(C, "", me=True, media="document", filename="חוזה.pdf")
    assert open_items(x, "commitment") == []


def test_no_due_date_is_invented(x):
    x.msg(C, "נפגשים ביום שלישי?", ago=60)
    (t,) = open_items(x)
    assert t.due_at is None


def test_manual_decision_is_not_overridden(x):
    x.msg(C, "אפשר הצעת מחיר?", ago=600)
    (t,) = open_items(x)
    x.svc.tasks.set_status(t.id, "waiting_on_client", actor="owner")
    x.msg(C, "שלחתי את ההצעה", me=True)
    t2 = x.svc.tasks.get(t.id)
    assert t2.status == "waiting_on_client"  # untouched
    assert t2.resolution_hint  # but the owner gets a hint


def test_duplicate_requests_merge(x):
    x.msg(C, "מתי הקבצים מגיעים?", ago=600)
    x.msg(C, "???", ago=300)
    x.msg(C, "תעדכן בבקשה מתי זה מגיע?", ago=60)
    assert len(open_items(x)) == 1


def test_old_history_does_not_create_tasks(x):
    x.msg(C, "אפשר הצעת מחיר?", ago=10 * 86400)
    assert open_items(x) == []


def test_client_wait_closes_when_client_answers(x):
    x.msg(C, "איזה צבע את מעדיפה לרקע?", me=True, ago=3600)
    assert [t.kind for t in open_items(x)] == ["client_wait"]
    x.msg(C, "כחול כהה")
    assert open_items(x, "client_wait") == []


def test_urgent_priority(x):
    x.msg(C, "דחוף! האתר נפל, אפשר לבדוק?")
    (t,) = open_items(x)
    assert t.priority == "urgent"
