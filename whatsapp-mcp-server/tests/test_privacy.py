"""Hidden / never-store / new chats must not leak anywhere: assistant replies,
search, digests, AI model context or MCP tools. Includes purge and the
PIN-gated widening of permissions."""

import json

from chief.core import Core
from chief.llm import LLMResponse, ToolCall
from chief.mcp_tools import ChiefTools
from chief.synthetic import CANARY, FAMILY, NOA, YOSSI

ALL_COMMANDS = ["דשבורד", "סיכום", "סיכום שבועי", "מי מחכה לי", "משימות", "הבטחות", "דדליינים", "מסמכים",
                "קבוצות", "חפש כספת", "חפש SECRET", "מה הקוד של הכספת?", "סכם את השיחה עם משפחה", "הצג שיחה עם משפחה",
                "הרשאות", "מה קראת?", "פעילות", "חפש לוגו"]


def test_canary_never_in_owner_replies(h):
    for c in ALL_COMMANDS:
        out = h.say(c)
        assert CANARY not in out, c
    assert CANARY not in h.all_text()


def test_hidden_chat_not_indexed_and_not_in_tasks(h):
    db = h.svc.db
    assert not db.query("SELECT 1 FROM search_fts WHERE chat_jid = ?", (FAMILY,))
    assert not db.query("SELECT 1 FROM tasks WHERE chat_jid IN (?, ?)", (FAMILY, YOSSI))
    assert h.svc.search.search("כספת") == []


def test_new_chat_is_hidden_by_default(h):
    assert h.svc.perms.get(YOSSI) == "hidden"
    assert not h.svc.perms.is_readable(YOSSI)
    assert h.svc.perms.count_new_chats() >= 1


def test_canary_never_reaches_ai_model(make_svc):
    # the model tries hard to read the hidden family chat through every tool
    script = [
        LLMResponse("", [ToolCall("t1", "search_messages", {"query": "כספת"}),
                         ToolCall("t2", "get_chat_messages", {"chat": "משפחה"}),
                         ToolCall("t3", "list_chats", {}),
                         ToolCall("t4", "get_document_text", {"chat_jid": FAMILY, "message_id": "F1"}),
                         ToolCall("t5", "list_open_items", {})], "tool_use", None),
        LLMResponse("לא מצאתי.", [], "end_turn", None),
    ]
    h = make_svc(llm_script=script)
    h.svc.tick()
    h.svc.settings.set("ai_consent", True)
    out = h.say("מה הקוד של הכספת במשפחה?")
    assert CANARY not in out
    calls = json.dumps(h.llm.calls, ensure_ascii=False)
    assert h.llm.calls, "the fake model was not called"
    assert CANARY not in calls
    assert "משפחה 👨" not in calls  # the hidden chat's name is not listed either


def test_ai_off_by_default_nothing_sent_to_model(make_svc):
    h = make_svc(llm_script=[LLMResponse("x", [], "end_turn", None)])
    h.svc.tick()
    h.say("מה נועה אמרה על הלוגו?")
    assert h.llm.calls == []
    assert "ללא AI" in h.all_text()


def test_canary_never_in_mcp_tools(h):
    t = ChiefTools(Core(h.svc.cfg), job_timeout=0.2)
    calls = [("allowed_chats", {}), ("activity", {"hours": 999}), ("catch_up", {"hours": 999}),
             ("search", {"query": "כספת"}), ("search", {"query": "SECRET"}), ("list_chats", {}),
             ("list_messages", {}), ("list_messages", {"chat_jid": FAMILY}), ("get_chat", {"chat_jid": FAMILY}),
             ("search_contacts", {"query": "אמא"}), ("documents", {"days": 999}),
             ("get_media", {"message_id": "F1", "chat_jid": FAMILY}), ("get_unanswered_messages", {}),
             ("get_daily_digest", {}), ("get_weekly_digest", {}), ("get_client_context", {"client": "משפחה"}),
             ("get_conversation_summary", {"chat": FAMILY}), ("list_tasks", {"include_closed": True}),
             ("get_message_context", {"message_id": "F1"}), ("get_last_interaction", {"jid": FAMILY}),
             ("group_members", {"group_jid": FAMILY}), ("get_assistant_settings", {})]
    for name, kw in calls:
        out = json.dumps(t.call(name, **kw), ensure_ascii=False, default=str)
        assert CANARY not in out, name
        assert "משפחה 👨" not in out, name
    # hidden and nonexistent chats are indistinguishable
    assert t.call("get_chat", chat_jid=FAMILY) == t.call("get_chat", chat_jid="999999999@g.us")


def test_hiding_a_chat_purges_derived_data(h):
    db = h.svc.db
    assert db.query("SELECT 1 FROM search_fts WHERE chat_jid = ?", (NOA,))
    assert db.query("SELECT 1 FROM tasks WHERE chat_jid = ?", (NOA,))
    h.svc.perms.set(NOA, "hidden", actor="test")
    assert not db.query("SELECT 1 FROM search_fts WHERE chat_jid = ?", (NOA,))
    assert not db.query("SELECT 1 FROM tasks WHERE chat_jid = ?", (NOA,))
    assert not db.query("SELECT 1 FROM media_index WHERE chat_jid = ?", (NOA,))
    assert all(hit.chat_jid != NOA for hit in h.svc.search.search("לוגו"))
    # raw messages stay (hidden is reversible), but are invisible
    assert db.query("SELECT 1 FROM messages WHERE chat_jid = ?", (NOA,))
    assert h.svc.store.messages(chat_jid=NOA) == []


def test_never_store_deletes_raw_messages_and_files(h):
    db = h.svc.db
    media_dir = h.svc.cfg.media_dir
    from chief.permissions import chat_media_dir
    assert chat_media_dir(media_dir, NOA).exists()
    h.svc.perms.set(NOA, "never_store", actor="test")
    assert not db.query("SELECT 1 FROM messages WHERE chat_jid = ?", (NOA,))
    assert not chat_media_dir(media_dir, NOA).exists()
    assert not db.query("SELECT 1 FROM search_fts WHERE chat_jid = ?", (NOA,))


def test_widening_requires_pin(h):
    out = h.say("אפשר שליחה ליוסי")
    assert "PIN" in out
    assert h.svc.perms.get(YOSSI) == "hidden"
    h.svc.settings.set_pin("4821")
    out = h.say("אפשר שליחה ליוסי")
    assert "PIN" in out and h.svc.perms.get(YOSSI) == "hidden"
    assert "שגוי" in h.say("1111")
    assert h.svc.perms.get(YOSSI) == "hidden"
    h.say("4821")
    assert h.svc.perms.get(YOSSI) == "read_send"
    # the PIN never lands in the stored conversation history
    turns = " ".join(r["text"] for r in h.svc.db.query("SELECT text FROM assistant_turns"))
    assert "4821" not in turns and "1111" not in turns


def test_narrowing_needs_no_pin_and_is_immediate(h):
    out = h.say("הסתר את דניאל")
    assert h.svc.perms.get("972500000003@s.whatsapp.net") == "hidden", out


def test_retention_deletes_old_messages(h):
    db = h.svc.db
    n_before = db.scalar("SELECT COUNT(1) FROM messages", (), 0)
    removed = h.svc.perms.apply_retention(4)
    assert removed > 0
    assert db.scalar("SELECT COUNT(1) FROM messages", (), 0) < n_before
    assert not db.query("SELECT 1 FROM messages WHERE id = 'M1'")  # 5 days old
