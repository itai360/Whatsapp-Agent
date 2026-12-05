"""Assistant channels: the Meta Cloud API webhook (signature, owner-only,
interactive replies, payload limits, 24h window) and the self-chat event
cursor (no replay of history, only owner messages)."""

import hashlib
import hmac
import json

import httpx
import pytest

from chief import timeutil
from chief.channels.base import Outbound
from chief.channels.meta import MetaChannel, build_payloads, parse_webhook, verify_signature
from chief.channels.selfchat import SelfChatChannel
from chief.config import load_config
from chief.db import Database

OWNER = "972500000001"
SECRET = "app-secret"


def wh(sender: str, msg: dict) -> dict:
    return {"entry": [{"changes": [{"value": {"messages": [{"from": sender, "id": "wamid.1", "timestamp": "1700000000",
                                                             **msg}]}}]}]}


def sig(body: bytes) -> str:
    return "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()


def test_signature():
    body = b'{"a":1}'
    assert verify_signature(SECRET, body, sig(body))
    assert not verify_signature(SECRET, body + b" ", sig(body))
    assert not verify_signature(SECRET, body, "")
    assert not verify_signature("", body, sig(body))


def test_only_owner_messages_are_accepted():
    assert parse_webhook(wh("972599999999", {"type": "text", "text": {"body": "דשבורד"}}), OWNER) == []
    (m,) = parse_webhook(wh(OWNER, {"type": "text", "text": {"body": "דשבורד"}}), OWNER)
    assert m.text == "דשבורד"
    assert parse_webhook(wh(OWNER, {"type": "text", "text": {"body": "x"}}), "") == []  # unconfigured = nobody


def test_interactive_reply_is_parsed():
    (m,) = parse_webhook(wh(OWNER, {"type": "interactive", "interactive": {
        "type": "list_reply", "list_reply": {"id": "m:abc:3", "title": "מי מחכה לי"}}}), OWNER)
    assert m.interactive_id == "m:abc:3"


def test_payloads_respect_whatsapp_limits():
    few = build_payloads(OWNER, Outbound("בחר", options=[("m:1:1", "כן"), ("m:1:2", "לא")]))
    assert few[-1]["interactive"]["type"] == "button"
    many = build_payloads(OWNER, Outbound("בחר", options=[(f"m:1:{i}", f"אפשרות ארוכה מספר {i} " * 3)
                                                         for i in range(1, 15)]))
    rows = many[-1]["interactive"]["action"]["sections"][0]["rows"]
    assert len(rows) == 10 and all(len(r["title"]) <= 24 for r in rows)
    long = build_payloads(OWNER, Outbound("א" * 9000))
    assert len(long) == 3 and all(len(p["text"]["body"]) <= 4096 for p in long)
    big_menu = build_payloads(OWNER, Outbound("ב" * 2000, options=[("m:1:1", "אחד")]))
    assert big_menu[-1]["interactive"]["body"]["text"] and len(big_menu[-1]["interactive"]["body"]["text"]) <= 1024


@pytest.fixture
def meta(monkeypatch, tmp_path):
    monkeypatch.setenv("ASSISTANT_CHANNEL", "meta")
    monkeypatch.setenv("OWNER_PHONE", OWNER)
    monkeypatch.setenv("META_ACCESS_TOKEN", "test-token")
    monkeypatch.setenv("META_PHONE_NUMBER_ID", "12345")
    monkeypatch.setenv("META_APP_SECRET", SECRET)
    monkeypatch.setenv("META_VERIFY_TOKEN", "verify-me")
    cfg = load_config()
    db = Database(cfg.db_path)
    db.migrate()
    posted = []

    def handler(req: httpx.Request) -> httpx.Response:
        posted.append(json.loads(req.content))
        return httpx.Response(200, json={"messages": [{"id": f"wamid.out{len(posted)}"}]})

    ch = MetaChannel(cfg, db, http=httpx.Client(transport=httpx.MockTransport(handler)))
    ch.posted = posted
    return ch


def test_webhook_verify_and_receive(meta):
    from starlette.testclient import TestClient

    c = TestClient(meta.app())
    assert c.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "verify-me",
                                     "hub.challenge": "42"}).text == "42"
    assert c.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "nope",
                                     "hub.challenge": "42"}).status_code == 403
    body = json.dumps(wh(OWNER, {"type": "text", "text": {"body": "סיכום"}})).encode()
    assert c.post("/webhook", content=body, headers={"x-hub-signature-256": "sha256=00"}).status_code == 401
    assert c.post("/webhook", content=body, headers={"x-hub-signature-256": sig(body)}).status_code == 200
    stranger = json.dumps(wh("972588888888", {"type": "text", "text": {"body": "תפריט"}})).encode()
    assert c.post("/webhook", content=stranger, headers={"x-hub-signature-256": sig(stranger)}).status_code == 200
    got = meta.poll()
    assert [m.text for m in got] == ["סיכום"]  # the stranger got nothing and triggered nothing


def test_outside_24h_window_is_deferred(meta):
    res = meta.send(Outbound("סיכום יומי"))
    assert not res.ok and res.status == "deferred" and meta.posted == []
    meta.db.kv_set("meta_last_inbound", timeutil.now_ts())
    assert meta.send(Outbound("שלום")).ok
    assert meta.posted[-1]["text"]["body"] == "שלום"
    assert meta.deliver_deferred() == ["סיכום יומי"]


def test_selfchat_cursor_skips_history_and_takes_only_owner_events(make_svc):
    h = make_svc(seeded=False)
    db = h.svc.db
    now = timeutil.now_ts()

    def ev(kind, text):
        db.execute("INSERT INTO events(kind, chat_jid, ref_id, ts, payload, created_at) VALUES (?,?,?,?,?,?)",
                   (kind, "972500000001@s.whatsapp.net", f"r{text}", now, json.dumps({"text": text}), now))

    ev("assistant_message", "old command before the agent existed")
    ch = SelfChatChannel(db, h.svc.provider)
    assert ch.poll() == []  # first start: history is not executed
    ev("assistant_message", "דשבורד")
    ev("message_edited", "x")
    got = ch.poll()
    assert [m.text for m in got] == ["דשבורד"]
    assert ch.poll() == []  # cursor persisted
    assert SelfChatChannel(db, h.svc.provider).poll() == []  # also across restarts
