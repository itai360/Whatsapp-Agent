"""Projects and design work: suggestion and confirmation, the project file, change requests,
contradictions (the cabinet-height case), revision rounds and approvals, scope, decisions, the AutoCAD
list, a supplier on two projects, purge. Synthetic chats only (fictional 9725000000xx numbers)."""

from chief import timeutil
from chief.design import conflict, item_of, space_of
from chief.timeutil import now_ts

VILLA = "120363000000000071@g.us"
DANA = "972500000071@s.whatsapp.net"
CARPENTER = "972500000072@s.whatsapp.net"
OFFICE = "120363000000000072@g.us"
_n = iter(range(1, 10_000))


def _daytime(h):
    """Alerts wait out the quiet hours: tests that read an alert right away run at 11:00, whatever the hour."""
    timeutil.set_clock_offset(0)
    day = timeutil.local_now(h.svc.tz).date()
    timeutil.set_clock_offset(int(timeutil.local_dt_at(h.svc.tz, day, 11, 0).timestamp()) - now_ts())


def _chat(h, jid, name, policy="read_send"):
    ts = now_ts()
    h.svc.db.execute("INSERT OR REPLACE INTO chats(jid, name, is_group, first_seen_at, last_ts, last_message_time) "
                     "VALUES (?,?,?,?,?, datetime(?, 'unixepoch'))", (jid, name, int(jid.endswith("@g.us")), ts, ts, ts))
    h.svc.db.execute("INSERT OR REPLACE INTO chat_policy(jid, policy, updated_at, updated_by) VALUES (?,?,?, 'test')",
                     (jid, policy, ts))


def _msg(h, chat, text, me=0, sender=None, name="", media=None, filename=None, ts=None, tick=True):
    mid = f"D{next(_n)}"
    ts = ts or now_ts()
    sender = sender or chat
    h.svc.db.execute(
        "INSERT INTO messages(id, chat_jid, sender, sender_jid, sender_name, content, timestamp, ts, is_from_me, source, "
        "media_type, filename) VALUES (?,?,?,?,?,?, datetime(?, 'unixepoch'), ?, ?, 'live', ?, ?)",
        (mid, chat, sender.split("@")[0], sender, "" if me else name, text, ts, ts, me, media, filename))
    if tick:
        h.svc.tick()
    return mid


def _notes(h, kind):
    return [dict(r) for r in h.svc.db.query("SELECT * FROM notifications WHERE kind = ? ORDER BY id", (kind,))]


def _pick(h, pred):
    menu = h.svc.conv.latest_menu()
    n = next(i + 1 for i, it in enumerate(menu.items) if pred(it))
    return h.say(str(n))


def _villa(h):
    _chat(h, VILLA, "פרויקט וילה הרצליה 🏡")
    h.svc.tick()
    [p] = h.svc.projects.find("וילה הרצליה")
    h.svc.projects.set_status(p["id"], "active")
    return p["id"]


def test_vocabulary():
    assert item_of("אפשר להגביה את הארונות במטבח?") == "ארון"
    assert space_of("אפשר להגביה את הארונות במטבח?") == "מטבח"
    assert item_of("לשים ספוטים בסלון") == "ספוט"
    assert item_of("אילו צבעים") == ""  # no false item inside another word
    assert conflict("להגביה את הארון", "להנמיך את הארון") == "גובה"
    assert conflict("גובה הארון 220 ס\"מ", "גובה הארון 240") == "גובה"
    assert conflict("להגביה את הארון", "להוסיף מדף") == ""


def test_group_is_suggested_and_confirmed_from_the_alert(make_svc):
    h = make_svc(seeded=False)
    _daytime(h)
    _chat(h, VILLA, "פרויקט וילה הרצליה 🏡")
    _chat(h, "120363000000000079@g.us", "הורים גן שקד")
    h.svc.tick()
    [p] = h.svc.projects.list()
    assert p["name"] == "פרויקט וילה הרצליה" and p["status"] == "suggested"
    [note] = _notes(h, "project_suggested")
    assert "פרויקט אפשרי" in note["text"]
    h.svc.scheduler.tick()
    out = h.all_text()
    assert "1. ✅ כן, זה פרויקט" in out
    out = h.say("1")
    assert "פעיל" in out and "מה נשאר לסגור" in out
    assert h.svc.projects.get(p["id"])["status"] == "active"
    assert h.svc.projects.project_for(VILLA) == p["id"]


def test_cabinet_height_contradiction_and_clarifying_draft(make_svc):
    h = make_svc(seeded=False)
    _daytime(h)
    pid = _villa(h)
    _msg(h, VILLA, "אפשר שגובה הארון במטבח יהיה 220 ס\"מ?", sender=DANA, name="דנה")
    _msg(h, VILLA, "בעצם תשני את גובה הארון במטבח ל-240", sender=DANA, name="דנה")
    changes = h.svc.design.changes(pid)
    assert len(changes) == 2 and changes[1]["contradicts_id"] == changes[0]["id"]
    [note] = _notes(h, "design_contradiction")
    assert "סתירה" in note["text"] and "220" in note["text"] and "240" in note["text"]
    h.svc.scheduler.tick()
    assert "✍️ נסחי שאלת הבהרה" in h.all_text()
    out = _pick(h, lambda it: it.action == "change_ask")
    assert "מה הכיוון הסופי" in out and "220" in out
    assert h.outbox() == []  # a draft only - sent only with the approval code
    # the owner decides: the new one is right
    h.say("שינויים וילה")
    out = _pick(h, lambda it: it.args.get("change_id") == changes[1]["id"])
    assert "סותר את" in out
    _pick(h, lambda it: it.action == "change_resolve" and it.args.get("keep") == "new")
    assert h.svc.design.get(changes[0]["id"])["status"] == "superseded"


def test_rounds_approval_scope_and_change_after_final(make_svc):
    h = make_svc(seeded=False)
    pid = _villa(h)
    h.say("סבבים וילה הרצליה 1")
    assert h.svc.projects.get(pid)["max_revision_rounds"] == 1
    t0 = now_ts()
    _msg(h, VILLA, "", me=1, media="document", filename="תוכנית תאורה v1.pdf", ts=t0)
    _msg(h, VILLA, "", me=1, media="document", filename="תוכנית תאורה v1 - חתכים.pdf", ts=t0 + 60)
    rounds = h.svc.db.query("SELECT * FROM plan_rounds WHERE project_id = ?", (pid,))
    assert len(rounds) == 1 and rounds[0]["plan_set"] == "תאורה"  # two files, one delivery
    _msg(h, VILLA, "מאשרת, נראה מעולה", sender=DANA, name="דנה", ts=t0 + 3600)
    assert h.svc.db.scalar("SELECT approved_at FROM plan_rounds WHERE project_id = ?", (pid,))
    timeutil.set_clock_offset(2 * 86400)
    _msg(h, VILLA, "", me=1, media="document", filename="תוכנית תאורה v2.pdf")
    [note] = _notes(h, "scope_rounds")
    assert "סבב 2" in note["text"] and "סוכמו 1" in note["text"] and "ייתכן" in note["text"]
    _msg(h, VILLA, "מאשרים סופית, אפשר לביצוע", sender=DANA, name="דנה")
    assert h.svc.db.scalar("SELECT final FROM plan_rounds WHERE round_no = 2 AND project_id = ?", (pid,)) == 1
    _msg(h, VILLA, "אפשר להוסיף עוד ספוטים בסלון?", sender=DANA, name="דנה")
    [c] = h.svc.design.changes(pid)
    assert c["after_approval"] == 1 and "תאורה" in c["scope_risk"]
    assert _notes(h, "change_after_approval")
    card = h.say("מה נשאר לי לסגור בוילה הרצליה")
    assert "סבבים: תאורה 2/1" in card and "⚠️" in card and "אחרי אישור סופי" in card
    decisions = h.svc.design.decisions(pid)
    assert any("אישור תאורה" in d["subject"] for d in decisions)


def test_decisions_supersede_and_search(make_svc):
    h = make_svc(seeded=False)
    pid = _villa(h)
    _msg(h, VILLA, "הולכים על הפרקט אלון טבעי", sender=DANA, name="דנה")
    _msg(h, VILLA, "בעצם החלטנו על פרקט אגוז", sender=DANA, name="דנה")
    rows = h.svc.design.decisions(pid)
    assert [r["text"] for r in rows if r["subject"] == "פרקט"] == ["בעצם החלטנו על פרקט אגוז"]
    out = h.say("מה הוחלט על הפרקט")
    assert "אגוז" in out and "אלון" not in out


def test_autocad_list_groups_by_state(make_svc):
    h = make_svc(seeded=False)
    pid = _villa(h)
    _msg(h, VILLA, "אפשר להזיז את המדפים בחדר עבודה שמאלה?", sender=DANA, name="דנה")
    _msg(h, VILLA, "נעדיף מראה גדולה יותר באמבטיה", sender=DANA, name="דנה")
    a, _b = h.svc.design.changes(pid)
    h.svc.design.set_status(a["id"], "approved")
    out = h.say("רשימה לאוטוקאד של וילה הרצליה")
    approved, pending = out.split("ממתין לאישורך")
    assert "מאושר - לתקן" in approved and "מדף" in approved and "מראה" in pending


def test_supplier_on_two_projects_is_matched_by_message_words(make_svc):
    h = make_svc(seeded=False)
    villa = _villa(h)
    _chat(h, CARPENTER, "נגרות משה")
    office = h.svc.projects.create("משרדי אלפא")
    h.say("שייכי את נגרות משה לפרויקט וילה הרצליה")
    h.say("שייכי את נגרות משה לפרויקט משרדי אלפא")
    assert CARPENTER in h.svc.projects.chats(villa) and h.svc.projects.chats(office) == [CARPENTER]
    a, _ = h.svc.tasks.create("לשלוח לנגר מידות לארון בוילה", chat_jid=CARPENTER, chat_name="נגרות משה",
                              origin="manual")
    b, _ = h.svc.tasks.create("לשלוח לנגר מידות", chat_jid=CARPENTER, chat_name="נגרות משה", origin="manual",
                              dedupe_key="b")
    h.svc.projects.assign_tasks()
    assert h.svc.tasks.get(a).project_id == villa
    assert h.svc.tasks.get(b).project_id is None  # not a guess


def test_card_without_information_says_so(make_svc):
    h = make_svc(seeded=False)
    out = h.say("פרויקט חדש דירה בגבעתיים")
    assert "אין עדיין מספיק מידע" in out
    assert "לא מצאתי פרויקט" in h.say("פרויקט וילה בקיסריה")


def test_hidden_and_purged_chats_leave_no_trace(make_svc):
    h = make_svc(seeded=False)
    pid = _villa(h)
    _msg(h, VILLA, "אפשר להגביה את הארון במטבח?", sender=DANA, name="דנה")
    _msg(h, VILLA, "הולכים על הפרקט אלון", sender=DANA, name="דנה")
    assert h.svc.design.changes(pid) and h.svc.design.decisions(pid)
    h.svc.perms.set(VILLA, "hidden")
    assert h.svc.design.changes(pid) == [] and h.svc.design.decisions(pid) == []
    assert "ארון" not in h.say("שינויים")
    h.svc.perms.purge_chat(VILLA, delete_raw=True)
    for t in ("design_changes", "decisions", "plan_rounds", "project_chats"):
        assert h.svc.db.scalar(f"SELECT COUNT(1) FROM {t}", (), 0) == 0, t
