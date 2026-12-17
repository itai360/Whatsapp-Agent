"""The agent's own WhatsApp number (ASSISTANT_CHANNEL=number): commands come from the assistant bridge's event
outbox with a persisted cursor (no replay, nothing older than the first start), replies and files go to the owner
only, and the chat with the agent's number is never analysed. The assistant bridge is faked here - its guards
(only the owner, nobody else) are tested in Go (bridge_test.go). Fictional numbers only."""

import base64
import json

import httpx
import pytest

from chief.channels import make_channel
from chief.channels.base import Outbound
from chief.channels.number import NumberChannel
from chief.config import load_config
from chief.db import Database
from chief.providers.mock import MockProvider
from chief.service import AgentService
from chief.timeutil import now_ts

OWNER = "972500000009"
AGENT = "972500000008"


class FakeAssistantBridge:
    def __init__(self):
        self.events: list[dict] = []
        self.sent: list[dict] = []

    def add(self, text: str, kind: str = "assistant_message", **payload) -> None:
        seq = len(self.events) + 1
        self.events.append({"seq": seq, "kind": kind, "chat_jid": f"{OWNER}@s.whatsapp.net", "ref_id": f"E{seq}",
                            "ts": now_ts(), "payload": {"text": text, **payload}})

    def handler(self, req: httpx.Request) -> httpx.Response:
        if req.headers.get("authorization") != "Bearer test-assistant-token":
            return httpx.Response(401, json={"success": False})
        if req.url.path == "/api/events":
            after = int(req.url.params.get("after", 0))
            evs = [e for e in self.events if e["seq"] > after]
            return httpx.Response(200, json={"success": True, "events": evs, "last_seq": len(self.events)})
        if req.url.path == "/api/send":
            body = json.loads(req.content)
            self.sent.append(body)
            return httpx.Response(200, json={"success": True, "status": "sent", "message_id": f"S{len(self.sent)}"})
        return httpx.Response(404, json={"success": False})


@pytest.fixture
def number(monkeypatch):
    monkeypatch.setenv("ASSISTANT_CHANNEL", "number")
    monkeypatch.setenv("ASSISTANT_BRIDGE_TOKEN", "test-assistant-token")
    monkeypatch.setenv("WA_ASSISTANT_PHONE", AGENT)
    cfg = load_config()
    fake = FakeAssistantBridge()

    def channel(db):
        http = httpx.Client(base_url="http://assistant", transport=httpx.MockTransport(fake.handler),
                            headers={"Authorization": f"Bearer {cfg.assistant_bridge_token}"})
        return NumberChannel(cfg, db, MockProvider(db, cfg), http=http)

    return cfg, fake, channel


def test_cursor_no_replay_and_nothing_from_before(number):
    cfg, fake, channel = number
    db = Database(cfg.db_path)
    db.migrate()
    fake.add("מחקי הכל")  # written before the agent ever ran: never executed
    ch = channel(db)
    assert ch.poll() == []
    fake.add("תפריט")
    fake.add("", kind="connection")
    fake.add("מה המצב", media_type="")
    got = ch.poll()
    assert [m.text for m in got] == ["תפריט", "מה המצב"] and got[0].channel == "number"
    assert channel(db).poll() == []  # a restart does not replay


def test_replies_go_to_the_owner_only_with_files_inline(number, tmp_path):
    cfg, fake, channel = number
    db = Database(cfg.db_path)
    db.migrate()
    ch = channel(db)
    assert ch.send(Outbound("🌙 חשוב לדעת מהגן", options=[("m:1:1", "פרטים")])).ok
    body = fake.sent[-1]
    assert body["kind"] == "assistant" and body["recipient"] == "assistant" and "1. פרטים" in body["message"]
    assert not body["message"].startswith("🤖")  # a contact of its own needs no marker
    f = tmp_path / "תוכנית סלון.pdf"
    f.write_bytes(b"%PDF-1.4 test")
    assert ch.send(Outbound("📎 הקובץ", file_path=str(f))).ok
    att = fake.sent[-1]["attachment"]
    assert att["filename"] == "תוכנית סלון.pdf" and base64.b64decode(att["data"]) == b"%PDF-1.4 test"


def test_service_on_the_agents_number(number):
    cfg, fake, channel = number
    svc = AgentService(cfg, channel=None)
    svc.channel = channel(svc.db)
    assert svc.perms.get(f"{AGENT}@s.whatsapp.net") == "never_store"  # the agent's own chat is never analysed
    svc.poll_once()  # first start: sets the cursor
    fake.add("תפריט")
    svc.poll_once()
    assert fake.sent and "מרכז השליטה שלך" in fake.sent[-1]["message"]


def test_make_channel_number(number):
    cfg, _, _ = number
    db = Database(cfg.db_path)
    db.migrate()
    assert make_channel(cfg, db, MockProvider(db, cfg)).name == "number"
