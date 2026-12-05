"""'יישור קו': importing all chats, bulk approval and history re-import (mock provider)."""

from chief.synthetic import FAMILY, MEIRAV, NOA, YOSSI
from chief.timeutil import now_ts

NEW1 = "972500000011@s.whatsapp.net"
NEW2 = "972500000012@s.whatsapp.net"


def _add_meta_chats(h):
    # what the bridge's directory sync stores: names only, no messages, no last_ts
    for jid, name in ((NEW1, "רו\"ח שמעון"), (NEW2, "ספק הדפסות")):
        h.svc.db.execute("INSERT INTO chats(jid, name, is_group, first_seen_at) VALUES (?,?,0,?)", (jid, name, now_ts()))


def test_catchup_syncs_directory_and_explains_steps(h):
    out = h.say("יישור קו")
    assert h.svc.provider.directory_syncs == 1
    assert "שלב 1" in out and "שלב 2" in out and "ייבוא היסטוריה" in out


def test_contacts_without_messages_appear_hidden_and_can_be_bulk_approved(h):
    _add_meta_chats(h)
    h.svc.settings.set_pin("4821")
    out = h.say("יישור קו")
    out = h.say("1")  # -> new chats list
    assert "ספק הדפסות" in out and "1 3 5" in out
    menu = h.svc.conv.latest_menu()
    picks = [i + 1 for i, it in enumerate(menu.items) if it.args.get("jid") in (NEW1, NEW2)]
    assert len(picks) == 2
    out = h.say(" ".join(map(str, picks)))
    assert "קריאה בלבד" in out and "קריאה ושליחה" in out
    out = h.say("1")  # read only
    assert "PIN" in out
    assert h.svc.perms.get(NEW1) == "hidden"
    out = h.say("4821")
    assert h.svc.perms.get(NEW1) == "read_only" and h.svc.perms.get(NEW2) == "read_only", out
    assert "אושרו" in out


def test_bulk_approval_never_narrows_read_send(h):
    h.svc.settings.set_pin("4821")
    h.say("הרשאות")
    menu = h.svc.conv.latest_menu()
    picks = [i + 1 for i, it in enumerate(menu.items) if it.args.get("jid") in (NOA, YOSSI)]
    h.say(" ".join(map(str, picks)) + " קריאה")
    h.say("4821")
    assert h.svc.perms.get(NOA) == "read_send"
    assert h.svc.perms.get(YOSSI) == "read_only"


def test_multi_select_outside_permissions_is_refused(h):
    h.say("דשבורד")
    out = h.say("1 2")
    assert "מספר אחד" in out


def test_relink_requires_pin_and_runs_after_reply(h):
    h.svc.settings.set_pin("4821")
    h.say("יישור קו")
    out = h.say("2")
    assert "PIN" in out and not getattr(h.svc.provider, "relinked", False)
    out = h.say("4821")
    assert h.svc.provider.relinked is True
    assert "QR" in out


def test_hidden_chat_stays_hidden_after_catchup(h):
    h.say("יישור קו")
    assert h.svc.perms.get(FAMILY) == "hidden"
    assert "SECRET-4471" not in h.all_text()
    assert h.svc.perms.get(MEIRAV) == "read_only"


def test_bulk_approval_for_read_and_send(h):
    _add_meta_chats(h)
    h.svc.settings.set_pin("4821")
    h.say("יישור קו")
    h.say("1")
    menu = h.svc.conv.latest_menu()
    picks = [i + 1 for i, it in enumerate(menu.items) if it.args.get("jid") in (NEW1, NEW2)]
    out = h.say(" ".join(map(str, picks)))
    out = h.say("2")  # read and send
    assert "PIN" in out and "קוד" in out
    out = h.say("4821")
    assert h.svc.perms.get(NEW1) == "read_send" and h.svc.perms.get(NEW2) == "read_send", out
    # still nothing is sent without an approval code
    assert not [r for r in h.outbox() if r["kind"] == "approved"]


def test_bulk_shortcut_with_policy_word(h):
    _add_meta_chats(h)
    h.svc.settings.set_pin("4821")
    h.say("יישור קו")
    h.say("1")
    menu = h.svc.conv.latest_menu()
    picks = [i + 1 for i, it in enumerate(menu.items) if it.args.get("jid") in (NEW1, NEW2)]
    out = h.say(" ".join(map(str, picks)) + " שליחה")
    assert "PIN" in out
    h.say("4821")
    assert h.svc.perms.get(NEW2) == "read_send"
