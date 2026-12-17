"""Proactive core: waiting for suppliers / contractors / clients, their promises,
overdue alerts without new messages, follow-up drafts, business / personal
separation. Synthetic chats only (fictional 97250000009x numbers)."""

import time
from datetime import timedelta

from chief import digest, timeutil
from chief.timeutil import local_now, now_ts

CARPENTER = "972500000091@s.whatsapp.net"
LIGHTING = "972500000092@s.whatsapp.net"
KINDER = "120363000000000091@g.us"
_n = iter(range(1, 10_000))


def _chat(h, jid, name, policy="read_send"):
    ts = now_ts()
    h.svc.db.execute("INSERT OR REPLACE INTO chats(jid, name, is_group, first_seen_at, last_ts, last_message_time) "
                     "VALUES (?,?,?,?,?, datetime(?, 'unixepoch'))", (jid, name, int(jid.endswith("@g.us")), ts, ts, ts))
    h.svc.db.execute("INSERT OR REPLACE INTO chat_policy(jid, policy, updated_at, updated_by) VALUES (?,?,?, 'test')",
                     (jid, policy, ts))


def _msg(h, chat, text, me=0, name="", media=None, filename=None, ts=None):
    mid = f"P{next(_n)}"
    ts = ts or now_ts()
    h.svc.db.execute(
        "INSERT INTO messages(id, chat_jid, sender, sender_jid, sender_name, content, timestamp, ts, is_from_me, source, "
        "media_type, filename) VALUES (?,?,?,?,?,?, datetime(?, 'unixepoch'), ?, ?, 'live', ?, ?)",
        (mid, chat, chat.split("@")[0], chat, "" if me else name, text, ts, ts, me, media, filename))
    h.svc.tick()
    return mid


def _waits(h, chat):
    return h.svc.tasks.list(kinds=("client_wait",), chat_jid=chat, include_snoozed=True)


def _notes(h, kind):
    return [dict(r) for r in h.svc.db.query("SELECT * FROM notifications WHERE kind = ?", (kind,))]


def test_contractor_promise_is_tracked_until_delivered(h):
    _chat(h, CARPENTER, "נגרות משה")
    _msg(h, CARPENTER, "אשלח לך מחר את הצעת המחיר למטבח", name="משה")
    [t] = _waits(h, CARPENTER)
    assert t.status == "waiting_on_contractor" and t.domain == "business"
    assert t.due_at and timeutil.to_local(t.due_at, h.svc.tz).date() == (local_now(h.svc.tz) + timedelta(days=1)).date()
    assert not h.svc.tasks.list(kinds=("followup",), chat_jid=CARPENTER)  # a promise is not "answer Moshe"
    _msg(h, CARPENTER, "תודה")
    _msg(h, CARPENTER, "עוד לא סיימתי, אני על זה", name="משה")
    assert h.svc.tasks.get(t.id).is_open  # only delivery closes it
    _msg(h, CARPENTER, "", name="משה", media="document", filename="הצעת מחיר מטבח.pdf")
    assert h.svc.tasks.get(t.id).status == "done"
    assert [x["field"] for x in h.svc.tasks.history_of(t.id)][-1] == "status"


def test_owner_request_to_supplier_and_their_answer(h):
    _chat(h, LIGHTING, "תאורה דיזיין ספק")
    _msg(h, LIGHTING, "היי, תשלחו לי בבקשה הצעת מחיר לגופי התאורה לסלון עד יום חמישי", me=1)
    [t] = _waits(h, LIGHTING)
    assert t.status == "waiting_on_supplier" and t.title.startswith("הצעת מחיר מ")
    assert t.due_at and (t.details or {}).get("type") == "request"
    _msg(h, LIGHTING, "בטח, נשלח מחר בבוקר", name="רון")
    t2 = h.svc.tasks.get(t.id)
    assert t2.is_open and "נשלח מחר" in (t2.details or {}).get("promised", "")
    _msg(h, LIGHTING, "מצורפת ההצעה, תעדכני", name="רון", media="document", filename="quote.pdf")
    assert h.svc.tasks.get(t.id).status == "done"


def test_overdue_promise_alerts_once_without_new_messages(h):
    _chat(h, CARPENTER, "נגרות משה")
    _msg(h, CARPENTER, "אשלח לך מחר את המידות", name="משה")
    [t] = _waits(h, CARPENTER)
    assert not _notes(h, "overdue_promise")
    timeutil.set_clock_offset(t.due_at - int(time.time()) + 3600)  # an hour after the promised time
    h.svc.tick()
    h.svc.tick()
    notes = _notes(h, "overdue_promise")
    assert len(notes) == 1 and notes[0]["level"] == "high" and "משה" in notes[0]["text"]
    assert "עוד לא הגיע" in notes[0]["text"]


def test_long_wait_without_date_nudges_once_and_offers_followup_draft(h):
    _chat(h, LIGHTING, "תאורה דיזיין ספק")
    _msg(h, LIGHTING, "אשמח לקבל את הקטלוג המעודכן", me=1)
    [t] = _waits(h, LIGHTING)
    timeutil.set_clock_offset(3 * 86400 + 600)
    h.svc.tick()
    h.svc.tick()
    notes = _notes(h, "waiting_others")
    assert len(notes) == 1 and notes[0]["level"] == "normal" and "3 ימים" in notes[0]["text"]
    # the task card offers a ready follow-up, sent only with the approval code
    out = h.say("ממתינה לאחרים")
    menu = h.svc.conv.latest_menu()
    n = next(i + 1 for i, it in enumerate(menu.items) if it.args.get("task_id") == t.id)
    out = h.say(str(n))
    assert "הכיני תזכורת" in out
    menu = h.svc.conv.latest_menu()
    n = next(i + 1 for i, it in enumerate(menu.items) if it.action == "task_followup")
    out = h.say(str(n))
    assert "קטלוג המעודכן" in out and "רק מזכירה" in out
    assert h.outbox() == []  # nothing was sent


def test_owner_commitment_overdue_alert(h):
    _chat(h, CARPENTER, "נגרות משה")
    _msg(h, CARPENTER, "אשלח לך את סט הנגרות המעודכן מחר", me=1)
    [c] = h.svc.tasks.list(kinds=("commitment",), chat_jid=CARPENTER)
    timeutil.set_clock_offset(c.due_at - int(time.time()) + 600)
    h.svc.tick()
    # only this chat: a seeded promise "עד יום חמישי" can be overdue too, depending on today's weekday
    notes = [n for n in _notes(h, "overdue_commitment") if n["chat_jid"] == CARPENTER]
    assert len(notes) == 1 and "עבר המועד" in notes[0]["text"]


def test_personal_chat_is_separated_from_business(h):
    _chat(h, KINDER, "גן שקד - הורים")
    tid, _ = h.svc.tasks.create("להביא תחפושת לפורים", chat_jid=KINDER, chat_name="גן שקד - הורים", merge=False)
    assert h.svc.tasks.get(tid).domain == "personal"  # guessed from the group name
    h.svc.tasks.create("שליחת תוכנית חשמל לקבלן", merge=False, origin="manual")
    text, _ = digest.daily(h.svc)
    personal_part = text[text.index("🏠 אישי"):]
    assert "תחפושת" in personal_part and "תוכנית חשמל" not in personal_part
    assert "תחפושת" not in text[:text.index("🏠 אישי")]
    assert "תחפושת" in h.say("אישי") and "תחפושת" not in h.say("עסקי")
    # the owner can override: a business chat that was guessed wrong
    _chat(h, CARPENTER, "משה")
    t2, _ = h.svc.tasks.create("לבדוק מידות", chat_jid=CARPENTER, chat_name="משה", merge=False)
    assert h.svc.tasks.get(t2).domain == "business"
    out = h.say("סמני את משה כאישי")
    assert "אישי" in out and h.svc.tasks.get(t2).domain == "personal"
    h.say("סמן את משה כקבלן")
    assert h.svc.tasks.get(t2).domain == "business"
    assert h.svc.domains.profile(CARPENTER) == {"domain": "business", "role": "contractor", "confirmed": True}


def test_purge_removes_profile_and_history(h):
    _chat(h, CARPENTER, "נגרות משה")
    _msg(h, CARPENTER, "אשלח לך מחר את הצעת המחיר", name="משה")
    [t] = _waits(h, CARPENTER)
    assert h.svc.db.scalar("SELECT COUNT(1) FROM chat_profile WHERE chat_jid = ?", (CARPENTER,), 0) == 1
    h.svc.perms.purge_chat(CARPENTER, delete_raw=False)
    assert h.svc.db.scalar("SELECT COUNT(1) FROM chat_profile WHERE chat_jid = ?", (CARPENTER,), 0) == 0
    assert h.svc.db.scalar("SELECT COUNT(1) FROM task_history WHERE task_id = ?", (t.id,), 0) == 0


def test_history_items_do_not_flood_alerts(h):
    _chat(h, CARPENTER, "נגרות משה")
    old = now_ts() - 5 * 86400
    h.svc.db.kv_set("notify_since", now_ts())  # assistant started now; the promise is from the history sync
    _msg(h, CARPENTER, "אשלח לך מחר את המידות", name="משה", ts=old)
    h.svc.tick()
    assert not _notes(h, "overdue_promise") and not _notes(h, "waiting_others")
