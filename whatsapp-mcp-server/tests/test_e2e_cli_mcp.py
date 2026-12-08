"""End-to-end: the CLI (init / seed / backup / restore / panic) and the MCP
server spoken to over real stdio by an MCP client."""

import asyncio
import os
import stat
import sys
import tarfile
from pathlib import Path

from chief.cli import main as cli
from chief.config import load_config
from chief.db import Database
from chief.synthetic import CANARY

ROOT = Path(__file__).resolve().parent.parent


def test_init_writes_secrets_with_private_permissions(tmp_path):
    sec = tmp_path / "secrets"
    assert cli(["init", "--secrets-dir", str(sec)]) == 0
    for name in ("bridge_api_token", "approval_signing_key", "session_encryption_key"):
        p = sec / name
        assert p.exists() and stat.S_IMODE(p.stat().st_mode) == 0o600
    before = (sec / "approval_signing_key").read_text()
    cli(["init", "--secrets-dir", str(sec)])  # idempotent: never silently rotates keys
    assert (sec / "approval_signing_key").read_text() == before


def test_seed_refuses_real_provider(monkeypatch):
    monkeypatch.setenv("DATA_PROVIDER", "bridge")
    assert cli(["seed"]) != 0


def test_backup_restore_roundtrip(tmp_path):
    assert cli(["seed"]) == 0
    db = Database(load_config().db_path)
    n = db.scalar("SELECT COUNT(1) FROM messages")
    dest = tmp_path / "b.tar.gz"
    assert cli(["backup", str(dest)]) == 0
    with tarfile.open(dest) as tf:
        assert all(not m.name.startswith("/") and ".." not in m.name for m in tf.getmembers())
    db.execute("DELETE FROM messages")
    db.close()
    assert cli(["restore", str(dest), "--yes"]) == 0
    assert Database(load_config().db_path).scalar("SELECT COUNT(1) FROM messages") == n


def test_restore_rejects_path_traversal(tmp_path):
    evil = tmp_path / "evil.tar.gz"
    payload = tmp_path / "x"
    payload.write_text("pwned")
    with tarfile.open(evil, "w:gz") as tf:
        tf.add(payload, arcname="../../outside.txt")
    cli(["restore", str(evil), "--yes"])
    assert not (tmp_path.parent / "outside.txt").exists()


def test_panic_and_resume_with_mock(monkeypatch):
    cli(["seed"])
    assert cli(["panic"]) == 0
    db = Database(load_config().db_path)
    assert db.bridge_kv("kill_switch") == "engaged"
    assert cli(["resume"]) == 0
    assert db.bridge_kv("kill_switch") != "engaged"


def test_mcp_over_stdio():
    from mcp.client.session import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    from chief.channels.memory import MemoryChannel
    from chief.service import AgentService

    cli(["seed"])
    AgentService(load_config(), channel=MemoryChannel()).tick()  # the agent service builds the search index

    async def run():
        params = StdioServerParameters(command=sys.executable, args=[str(ROOT / "main.py")], cwd=str(ROOT),
                                       env=dict(os.environ))
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                names = {t.name for t in (await s.list_tools()).tools}
                required = {"allowed_chats", "activity", "catch_up", "search", "search_contacts", "group_members",
                            "documents", "get_media", "get_unanswered_messages", "get_pending_commitments",
                            "get_upcoming_deadlines", "get_daily_digest", "get_weekly_digest", "get_client_context",
                            "get_conversation_summary", "draft_reply", "request_send_approval", "list_tasks",
                            "update_task_status", "create_reminder", "update_reminder", "get_assistant_settings",
                            "list_projects", "get_project", "list_design_changes", "list_decisions", "list_money",
                            "search_knowledge", "list_leads"}
                assert required <= names
                assert not names & {"send_message", "send_file", "send_audio_message", "download_media"}
                res = await s.call_tool("search", {"query": "לוגו"})
                text = res.content[0].text
                assert "N1" in text or "N2" in text
                res = await s.call_tool("search", {"query": "כספת"})
                assert CANARY not in res.content[0].text

    asyncio.run(run())
