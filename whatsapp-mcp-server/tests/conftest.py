"""Shared fixtures. Everything runs on the mock provider with synthetic data:
no WhatsApp account, no network, no AI provider."""

from __future__ import annotations

import base64
import itertools
import time

import pytest

from chief import timeutil
from chief.channels.base import Inbound
from chief.channels.memory import MemoryChannel
from chief.config import load_config
from chief.llm import FakeProvider
from chief.service import AgentService
from chief.synthetic import seed

KEY = bytes([7]) * 32
KEY_B64 = base64.b64encode(KEY).decode()
_ids = itertools.count(1)


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("DATA_PROVIDER", "mock")
    monkeypatch.setenv("ASSISTANT_CHANNEL", "none")
    monkeypatch.setenv("APPROVAL_SIGNING_KEY", KEY_B64)
    monkeypatch.setenv("TRANSCRIPTION", "off")
    for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_USE_PROFILE", "BRIDGE_API_TOKEN", "LLM_PRICES"):
        monkeypatch.delenv(k, raising=False)
    timeutil.set_clock_offset(0)
    yield
    timeutil.set_clock_offset(0)


class Harness:
    def __init__(self, svc: AgentService, channel: MemoryChannel, llm: FakeProvider):
        self.svc, self.channel, self.llm = svc, channel, llm

    def say(self, text: str, ts: int | None = None, msg_id: str | None = None, **kw) -> str:
        before = len(self.channel.sent)
        self.svc.handle(Inbound(id=msg_id or f"in-{next(_ids)}", text=text, ts=ts or timeutil.now_ts(),
                                channel="memory", **kw))
        return "\n---\n".join(o.text for _, o in self.channel.sent[before:])

    def outbox(self) -> list:
        return [dict(r) for r in self.svc.db.query("SELECT * FROM mock_outbox ORDER BY rowid")]

    def all_text(self) -> str:
        return "\n".join(o.text for _, o in self.channel.sent)


@pytest.fixture
def make_svc():
    def _make(seeded: bool = True, llm_script: list | None = None, armed_days: int = 3) -> Harness:
        cfg = load_config()
        ch = MemoryChannel()
        llm = FakeProvider(llm_script or [])
        svc = AgentService(cfg, channel=ch, llm_provider=llm)
        if seeded:
            seed(svc.db, cfg.media_dir)
            svc.db.kv_set("notify_since", int(time.time()) - armed_days * 86400)
        return Harness(svc, ch, llm)
    return _make


@pytest.fixture
def h(make_svc) -> Harness:
    hh = make_svc()
    hh.svc.tick()
    return hh
