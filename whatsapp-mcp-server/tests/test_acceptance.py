"""Acceptance scenarios 1-33 of the upgrade spec. Most are covered by focused tests in the other files; the map
below names them, and the test that follows checks that every named test still exists. Scenarios that had no
test of their own are written here. Synthetic data only (fictional 9725000000xx numbers), mock provider, no AI."""

import importlib

from test_projects import CARPENTER, DANA, VILLA, _chat, _msg, _notes, _pick, _villa

from chief.channels.memory import MemoryChannel
from chief.config import load_config
from chief.llm import FakeProvider
from chief.mcp_tools import ChiefTools
from chief.service import AgentService
from chief.timeutil import now_ts

SCENARIOS = {
    1: ("commitment to a client becomes a task", ["test_extraction.test_promise_with_own_date",
                                                  "test_extraction.test_promise_keeps_client_deadline_and_quote"]),
    2: ("a later message closes the task", ["test_extraction.test_fulfilment_closes_commitment",
                                            "test_extraction.test_question_creates_followup_and_reply_resolves_it"]),
    3: ("a client waiting for an answer", ["test_extraction.test_question_creates_followup_and_reply_resolves_it",
                                           "test_conversation.test_dashboard_has_real_counts_and_12_items"]),
    4: ("a supplier the owner waits for", ["test_proactive.test_owner_request_to_supplier_and_their_answer",
                                           "test_proactive.test_contractor_promise_is_tracked_until_delivered"]),
    5: ("an overdue date alerts without new messages", ["test_proactive.test_overdue_promise_alerts_once_without_new_messages",
                                                        "test_proactive.test_owner_commitment_overdue_alert"]),
    6: ("a blocked task flags a project delay risk", ["test_acceptance.test_06_blocked_task_flags_project_risk"]),
    7: ("contradicting requests on the same item", ["test_projects.test_cabinet_height_contradiction_and_clarifying_draft"]),
    8: ("revision rounds are not one per message", ["test_projects.test_rounds_approval_scope_and_change_after_final"]),
    9: ("a change after final approval", ["test_projects.test_rounds_approval_scope_and_change_after_final"]),
    10: ("the AutoCAD change list", ["test_projects.test_autocad_list_groups_by_state"]),
    11: ("a meeting preparation page", ["test_meetings.test_prep_page_the_evening_before_and_a_nudge_after"]),
    12: ("a voice note becomes a meeting summary", ["test_meetings.test_voice_note_summary_and_discard",
                                                    "test_meetings.test_meeting_summary_is_a_draft_until_applied_then_feeds_the_project"]),
    13: ("a price from an old quote", ["test_acceptance.test_13_price_from_an_old_quote"]),
    14: ("a product model the client chose", ["test_acceptance.test_14_selected_model",
                                              "test_projects.test_decisions_supersede_and_search"]),
    15: ("files by project and supplier", ["test_acceptance.test_15_files_by_project_and_supplier",
                                           "test_meetings.test_document_types_versions_and_the_latest_plan"]),
    16: ("a new business inquiry", ["test_finance.test_lead_gets_an_alert_and_a_draft_never_an_answer"]),
    17: ("a payment or delivery to follow", ["test_finance.test_delivery_reminder_only_from_an_explicit_date_and_missing_quotes",
                                             "test_finance.test_payment_reported_asks_and_own_payment_closes"]),
    18: ("the morning digest at 08:00", ["test_scheduler.test_daily_digest_exactly_once_across_ticks_and_restart",
                                         "test_digest.test_morning_snapshot_layout"]),
    19: ("the Thursday business review", ["test_finance.test_review_and_week_plan"]),
    20: ("the Sunday week plan", ["test_finance.test_review_and_week_plan",
                                  "test_scheduler.test_weekly_digest_on_sunday_only"]),
    21: ("a reminder from the kindergarten group", ["test_personal.test_kindergarten_bring_and_pickup_reminders"]),
    22: ("the shopping list", ["test_personal.test_shopping_list"]),
    23: ("business and personal kept apart", ["test_personal.test_strict_separation_from_business",
                                              "test_proactive.test_personal_chat_is_separated_from_business"]),
    24: ("a follow-up in the owner's style", ["test_acceptance.test_24_followup_in_the_owners_style",
                                              "test_proactive.test_long_wait_without_date_nudges_once_and_offers_followup_draft"]),
    25: ("nothing is sent without approval", ["test_approvals.test_draft_then_approve_sends_exactly_once",
                                              "test_agent.test_model_text_cannot_approve_anything",
                                              "test_finance.test_lead_gets_an_alert_and_a_draft_never_an_answer"]),
    26: ("nothing from a hidden chat", ["test_privacy.test_canary_never_in_owner_replies",
                                        "test_privacy.test_canary_never_in_mcp_tools",
                                        "test_acceptance.test_studio_mcp_tools_are_read_only_and_filtered"]),
    27: ("no duplicate tasks or alerts", ["test_extraction.test_duplicate_requests_merge",
                                          "test_calendar.test_new_meeting_is_notified_once"]),
    28: ("keeps working after a restart", ["test_acceptance.test_28_restart_keeps_state_and_menus",
                                           "test_scheduler.test_daily_digest_exactly_once_across_ticks_and_restart"]),
    29: ("menus and short replies", ["test_conversation.test_number_selects_the_item_that_was_shown",
                                     "test_conversation.test_short_replies_back_and_more",
                                     "test_conversation.test_expired_menu_is_not_executed",
                                     "test_acceptance.test_29_feminine_commands_and_short_replies"]),
    30: ("what worked before the upgrade still works", ["test_upgrade.test_migration_004_keeps_tasks_and_backs_up",
                                                        "test_e2e_cli_mcp.test_mcp_over_stdio"]),
    31: ("no unfounded facts under uncertainty", ["test_projects.test_card_without_information_says_so",
                                                  "test_extraction.test_no_due_date_is_invented"]),
    32: ("a partial sync is reported", ["test_acceptance.test_32_partial_sync_is_reported"]),
    33: ("no alert flood from history", ["test_proactive.test_history_items_do_not_flood_alerts",
                                         "test_extraction.test_old_history_does_not_create_tasks"]),
}

SUPPLIER = "972500000086@s.whatsapp.net"


def test_every_scenario_has_a_test_that_exists():
    assert sorted(SCENARIOS) == list(range(1, 34))
    for n, (_, refs) in SCENARIOS.items():
        assert refs, n
        for ref in refs:
            mod, fn = ref.split(".")
            assert callable(getattr(importlib.import_module(mod), fn, None)), f"scenario {n}: {ref} is missing"


def test_06_blocked_task_flags_project_risk(make_svc):
    h = make_svc(seeded=False)
    pid = _villa(h)
    a, _ = h.svc.tasks.create("להזמין את חיפוי הקיר", "task", origin="manual", confidence=1.0)
    b, _ = h.svc.tasks.create("להתקין את הארונות", "task", origin="manual", confidence=1.0,
                              due_at=now_ts() + 5 * 86400)
    for tid in (a, b):
        h.svc.tasks.update(tid, project_id=pid)
    h.svc.db.execute("UPDATE tasks SET depends_on = ? WHERE id = ?", (f"[{a}]", b))
    h.svc.tick()
    assert not _notes(h, "project_risk")
    h.svc.tasks.set_status(a, "blocked")
    h.svc.tick()
    [risk] = _notes(h, "project_risk")
    assert "עלול להתעכב" in risk["text"] and "וילה הרצליה" in risk["text"] and "עוד דבר אחד מחכה לזה" in risk["text"]
    h.svc.tick()
    assert len(_notes(h, "project_risk")) == 1  # once
    assert "פרויקט אחד בסיכון לעיכוב" in h.say("דשבורד")


def test_13_price_from_an_old_quote(make_svc):
    h = make_svc(seeded=False)
    pid = _villa(h)
    _chat(h, SUPPLIER, "מטבחי אלון")
    h.svc.domains.set(SUPPLIER, domain="business", role="supplier")
    h.svc.projects.link(pid, SUPPLIER, "confirmed", "test")
    _msg(h, SUPPLIER, "הצעת מחיר למטבח: 40,000 ₪ + מע\"מ", name="אלון", ts=now_ts() - 40 * 86400)
    _msg(h, SUPPLIER, "עדכון הצעת מחיר למטבח: 46,000 ₪ + מע\"מ", name="אלון")
    out = h.say("מה ידוע על הצעת המחיר למטבח")
    assert "40,000" in out and "46,000" in out


def test_14_selected_model(make_svc):
    h = make_svc(seeded=False)
    pid = _villa(h)
    _msg(h, VILLA, "בחרנו את הברז דגם Vela 200 של חמת", sender=DANA, name="דנה")
    rows = h.svc.design.decisions(pid)
    assert any("Vela 200" in r["text"] for r in rows)
    assert "Vela 200" in h.say("מה הוחלט על הברז")


def test_15_files_by_project_and_supplier(make_svc):
    h = make_svc(seeded=False)
    pid = _villa(h)
    _chat(h, SUPPLIER, "מטבחי אלון")
    h.svc.domains.set(SUPPLIER, domain="business", role="supplier")
    h.svc.projects.link(pid, SUPPLIER, "confirmed", "test")
    _msg(h, SUPPLIER, "מצרף", name="אלון", media="document", filename="הצעת מחיר מטבח אלון.pdf")
    docs = h.svc.knowledge.docs(pid)
    assert [d["doc_type"] for d in docs] == ["quote"] and docs[0]["chat_jid"] == SUPPLIER
    out = h.say("מסמכים של וילה הרצליה")
    assert "הצעת מחיר מטבח אלון.pdf" in out and "אלון" in out and "🧾" in out


def test_24_followup_in_the_owners_style(make_svc):
    h = make_svc(seeded=False)
    for i, jid in enumerate(("972500000061@s.whatsapp.net", "972500000062@s.whatsapp.net",
                             "972500000063@s.whatsapp.net")):
        _chat(h, jid, f"לקוחה {i}")
        _msg(h, jid, f"אהלן מה שלומך? שולחת עכשיו את קובץ {i} 😊", me=1, tick=False)
        _msg(h, jid, f"אהלן, מעולה תודה על {i} 😊", me=1, tick=False)
    _chat(h, CARPENTER, "נגרות משה")
    _msg(h, CARPENTER, "משה, תשלח לי בבקשה את הקטלוג המעודכן", me=1)
    [t] = h.svc.tasks.list(kinds=("client_wait",), chat_jid=CARPENTER)
    h.say("ממתינה לאחרים")
    _pick(h, lambda it: it.args.get("task_id") == t.id)
    out = _pick(h, lambda it: it.action == "task_followup")
    assert "אהלן" in out and "😊" in out and "🙏" not in out
    assert h.outbox() == []  # a draft, never sent by itself


def test_28_restart_keeps_state_and_menus(make_svc):
    h = make_svc()
    h.svc.tick()
    before = h.say("מי מחכה לי")
    open_before = h.svc.tasks.counts()["all_open"]
    # a new process on the same database (the old one is gone)
    ch = MemoryChannel()
    svc2 = AgentService(load_config(), channel=ch, llm_provider=FakeProvider([]))
    svc2.tick()
    assert svc2.tasks.counts()["all_open"] == open_before
    h.svc, h.channel = svc2, ch
    detail = h.say("1")  # the menu shown before the restart still points at the same item
    first = before.split("\n1. ")[1].split("*")[1].split(" (")[0]
    assert first in detail
    sent_before = svc2.db.scalar("SELECT COUNT(1) FROM notifications WHERE status = 'sent'", (), 0)
    svc2.tick()
    assert svc2.db.scalar("SELECT COUNT(1) FROM notifications WHERE status = 'sent'", (), 0) == sent_before


def test_32_partial_sync_is_reported(h):
    from chief import digest

    h.svc.provider.connected = False
    h.svc._status_cache = (0, {})
    text, _ = digest.daily(h.svc)
    assert "לא מחובר" in text and "ייתכן שחסרות הודעות" in text
    assert "לא מחובר" in h.say("דשבורד")
    h.svc.provider.connected = True
    h.svc.db.execute("INSERT OR REPLACE INTO bridge_kv(key, value, updated_at) VALUES ('history_sync_last_at', ?, ?)",
                     (str(now_ts()), now_ts()))
    h.svc._status_cache = (0, {})
    text, _ = digest.daily(h.svc)
    assert "סנכרון היסטוריה בתהליך" in text and "חלקיים" in text


def test_studio_mcp_tools_are_read_only_and_filtered(make_svc):
    from chief.core import Core

    h = make_svc(seeded=False)
    pid = _villa(h)
    _msg(h, VILLA, "אפשר להגביה את הארון במטבח?", sender=DANA, name="דנה")
    _msg(h, VILLA, "הולכים על פרקט אגוז", sender=DANA, name="דנה")
    secret = "120363000000000099@g.us"
    _chat(h, secret, "פרויקט דירת סוד")
    h.svc.tick()
    _msg(h, secret, "בחרנו אריחים SECRET-4471 לאמבטיה", sender=DANA, name="דנה")
    h.svc.perms.set(secret, "hidden")
    t = ChiefTools(Core(h.svc.cfg))
    names = [p["name"] for p in t.call("list_projects")["projects"]]
    assert any("וילה הרצליה" in n for n in names) and not any("סוד" in n for n in names)
    card = t.call("get_project", project="וילה הרצליה")
    assert card["project"]["id"] == pid and card["design_changes"] and card["decisions"]
    assert "error" in t.call("get_project", project="דירת סוד")
    blob = str([t.call(n) for n in ("list_design_changes", "list_decisions", "list_money", "list_leads")])
    blob += str(t.call("search_knowledge", query="אריחים"))
    assert "SECRET-4471" not in blob and "פרקט" in str(t.call("list_decisions"))
    assert not any(hasattr(t, f"t_{n}") for n in ("send_message", "approve", "set_permission", "set_chat_policy"))


def test_29_feminine_commands_and_short_replies(h):
    from chief.nlu import parse

    cases = {"סמני את השני כבוצע": ("task_done", 2), "תפרטי": ("details", None), "חזרי": ("back", None),
             "תמשיכי": ("continue", None), "עצרי הכל": ("kill", None), "אשרי שליחה 123456": ("approve", None),
             "תזכירי לי מחר ב-10 לחזור לדניאל": ("remind", None), "הציגי שיחה עם נועה": ("show_chat", None),
             "שלחי לנועה: תזכירי לה על הלוגו": ("send_to", None)}
    for text, (name, n) in cases.items():
        it = parse(text)
        assert it.name == name, text
        if n:
            assert it.args["n"] == n
    assert parse("שלחי לנועה: תזכירי לה על הלוגו").args["text"] == "תזכירי לה על הלוגו"  # her words stay as written
    out = h.say("מי מחכה לי")
    assert "השיבי מספר" in out
    h.say("סמני את הראשון כבוצע")
    assert h.svc.tasks.counts()["waiting_on_me"] == 2
