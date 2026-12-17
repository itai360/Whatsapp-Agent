"""Interactive UX: numbered menus bound to the items that were shown, stale
menus and stale commands, short replies, continuation and the kill switch."""

import re

from chief import timeutil
from chief.synthetic import NOA


def test_dashboard_has_real_counts_and_12_items(h):
    out = h.say("דשבורד")
    assert "3 אנשים מחכים לך" in out
    # her wording ("🔴 3 דברים שדורשים טיפול דחוף"); a counter with nothing in it is left out
    assert "דברים שדורשים טיפול דחוף" in out and "פרויקטים פעילים" not in out and ": *0*" not in out
    for i in range(1, 13):
        assert f"\n{i}. " in out
    assert "מרכז השליטה" in h.say("מה המצב?")
    for n, word in ((4, "מחכים לך"), (7, "פגישות ודדליינים"), (10, "אישי"), (12, "הגדרות")):
        h.say("תפריט")
        assert word in h.say(str(n))


def test_number_selects_the_item_that_was_shown(h):
    out = h.say("מי מחכה לי")
    first = re.search(r"\n1\. \*(.+?)\*", out).group(1)
    # a new, more urgent request arrives after the list was shown
    h.svc.db.execute("INSERT INTO messages(id, chat_jid, sender, sender_jid, sender_name, content, timestamp, ts, "
                     "is_from_me, source) VALUES ('N9', ?, '972500000002', ?, 'נועה כהן', 'דחוף!! מתי זה מגיע?', "
                     "datetime('now'), ?, 0, 'live')", (NOA, NOA, timeutil.now_ts()))
    h.svc.tick()
    detail = h.say("1")
    assert first.split(" (")[0] in detail


def test_done_on_item_already_closed_elsewhere_does_not_flip_it(h):
    h.say("מי מחכה לי")
    task = h.say("1")
    st = h.svc.conv.load()
    task_id = st.focus_id
    # closed in the meantime (e.g. automatically, or via MCP)
    h.svc.tasks.set_status(task_id, "dismissed", actor="owner")
    out = h.say("1")  # "✅ טופל" in the stale task menu
    assert "כבר סומן" in out
    assert h.svc.tasks.get(task_id).status == "dismissed"
    assert task


def test_mark_done_from_task_menu(h):
    h.say("מי מחכה לי")
    h.say("1")
    task_id = h.svc.conv.load().focus_id
    out = h.say("טופל")
    assert "הושלמה" in out
    t = h.svc.tasks.get(task_id)
    assert t.status == "done" and t.manual_lock


def test_expired_menu_is_not_executed(h):
    h.say("מי מחכה לי")
    timeutil.set_clock_offset(7 * 3600)
    out = h.say("1")
    assert "כבר לא עדכני" in out


def test_old_command_delivered_late_is_not_executed(h):
    out = h.say("שלח לנועה: היי", ts=timeutil.now_ts() - 3600)
    assert "לא ביצעתי" in out
    assert "אשר שליחה" not in out


def test_old_kill_command_is_still_executed(h):
    out = h.say("עצור הכל", ts=timeutil.now_ts() - 3600)
    assert "🛑" in out
    assert h.svc.killed()


def test_kill_switch_blocks_everything_until_resume(h):
    h.say("עצור הכל")
    assert h.svc.killed()
    out = h.say("שלח לנועה: היי")
    assert "אשר שליחה" not in out
    h.svc.provider.resume()
    assert not h.svc.killed()


def test_short_replies_back_and_more(h):
    h.say("משימות")
    assert "מרכז השליטה" in h.say("חזור") or "תפריט" in h.say("תפריט")
    out = h.say("עוד")
    assert out  # always answers something sensible


def test_unknown_number_is_explained(h):
    h.say("דשבורד")
    assert "אין אפשרות 42" in h.say("42")


def test_long_reply_is_chunked_with_continuation(h):
    from chief.router import CHUNK, Reply
    long_text = "\n".join(f"שורה {i} " + "x" * 80 for i in range(120))
    h.svc.deliver([Reply(long_text)])
    first = h.channel.sent[-1][1].text
    assert len(first) <= CHUNK + 50 and "תמשיך" in first
    rest = h.say("תמשיך")
    assert "שורה" in rest


def test_menu_reply_via_interactive_id(h):
    h.say("דשבורד")
    menu = h.svc.conv.latest_menu()
    out = h.say("", interactive_id=f"m:{menu.id}:4")  # 4. מי מחכה לי?
    assert "מחכים לך" in out
