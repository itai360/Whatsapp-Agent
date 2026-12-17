"""The owner's automatic replies (a WhatsApp Business away message, a saved reply sent to many people) never open
"you promised" items, never count as her answer and never close a promise; what earlier copies did is undone.
Synthetic chats only (fictional 9725000000xx numbers)."""

from test_projects import _chat, _msg

from chief.autoreply import says_automatic
from chief.hebrew import frm, to
from chief.timeutil import now_ts

AWAY = "היי, תודה שכתבתם לי 🤍 ההודעה התקבלה מחוץ לשעות הפעילות של הסטודיו. אחזור אליכם מחר בבוקר"
SAVED = "היי! שמחה שפנית, אני בפגישה כרגע ואחזור אלייך עד סוף היום עם כל הפרטים"
CLIENTS = [f"97250000081{i}@s.whatsapp.net" for i in range(4)]


def _setup(h):
    for i, jid in enumerate(CLIENTS):
        _chat(h, jid, f"לקוחה {i}")


def test_away_message_is_not_a_promise_and_not_an_answer(make_svc):
    h = make_svc(seeded=False)
    _setup(h)
    _msg(h, CLIENTS[0], "היי, אשמח להצעת מחיר לעיצוב סלון", name="מיקה", ts=now_ts() - 600)
    [t] = h.svc.tasks.list(kinds=("quote",), chat_jid=CLIENTS[0])
    _msg(h, CLIENTS[0], AWAY, me=1)
    t = h.svc.tasks.get(t.id)
    assert t.kind == "quote" and t.is_open  # still waiting for her real answer
    assert not h.svc.tasks.list(kinds=("commitment",))
    _msg(h, CLIENTS[1], AWAY, me=1)  # an away message alone opens nothing
    assert not h.svc.tasks.list(kinds=("commitment", "client_wait"))


def test_saved_reply_sent_to_many_is_undone_once_recognised(make_svc):
    h = make_svc(seeded=False)
    _setup(h)
    _msg(h, CLIENTS[0], "שלום, אפשר לקבל פרטים על ליווי שיפוץ?", name="נועה", ts=now_ts() - 600)
    [req] = h.svc.tasks.list(kinds=("followup",), chat_jid=CLIENTS[0])
    _msg(h, CLIENTS[0], SAVED, me=1)  # first copy: looks like a promise, the request becomes one
    assert h.svc.tasks.get(req.id).kind == "commitment"
    _msg(h, CLIENTS[1], SAVED, me=1)
    assert len(h.svc.tasks.list(kinds=("commitment",))) == 2
    _msg(h, CLIENTS[2], SAVED, me=1)  # third chat: a template - undo what the copies did
    assert not h.svc.tasks.list(kinds=("commitment",))
    t = h.svc.tasks.get(req.id)
    assert t.kind == "followup" and t.status == "waiting_on_me" and "פרטים על ליווי" in t.title
    _msg(h, CLIENTS[3], SAVED, me=1)
    assert not h.svc.tasks.list(kinds=("commitment",))
    # a real promise from her is still a promise
    _msg(h, CLIENTS[3], "אשלח לך מחר את ההצעה המעודכנת", me=1)
    assert len(h.svc.tasks.list(kinds=("commitment",), chat_jid=CLIENTS[3])) == 1


def test_existing_items_from_away_messages_are_cleaned_after_upgrade(make_svc):
    h = make_svc(seeded=False)
    _setup(h)
    tid, _ = h.svc.tasks.create(f"הבטחת ללקוחה 0: {AWAY[:40]}", "commitment", chat_jid=CLIENTS[0],
                                chat_name="לקוחה 0", source_message_ids=["X1"], merge=False)
    _msg(h, CLIENTS[0], AWAY, me=1, tick=False)
    h.svc.db.execute("UPDATE messages SET id = 'X1' WHERE content = ?", (AWAY,))
    h.svc.db.execute("DELETE FROM kv WHERE key = 'autoreply_sweep_v1'")
    h.svc.tick()
    t = h.svc.tasks.get(tid)
    assert t.status == "dismissed" and not t.is_open


def test_manual_items_are_never_touched(make_svc):
    h = make_svc(seeded=False)
    _setup(h)
    tid, _ = h.svc.tasks.create("הבטחת ללקוחה 0: להתקשר", "commitment", chat_jid=CLIENTS[0], chat_name="לקוחה 0",
                                source_message_ids=["X2"], merge=False, origin="manual")
    _msg(h, CLIENTS[0], AWAY, me=1, tick=False)
    h.svc.db.execute("UPDATE messages SET id = 'X2' WHERE content = ?", (AWAY,))
    h.svc.tick()
    assert h.svc.tasks.get(tid).is_open


def test_phrases_and_name_prefix():
    assert says_automatic("ההודעה התקבלה, נחזור אליך בשעות הפעילות")
    assert says_automatic("Thanks for contacting us! We are out of office")
    assert not says_automatic("אשלח לך מחר את ההצעה")
    assert to("דנה") == "לדנה" and to("Omer Erlichman") == "ל-Omer Erlichman" and to("+97250") == "ל-+97250"
    assert frm("Muhammd") == "מ-Muhammd"
