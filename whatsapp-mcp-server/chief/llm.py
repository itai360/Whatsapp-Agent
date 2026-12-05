"""Swappable model-provider layer.

Default provider: Anthropic Claude API (model set by CHIEF_MODEL) through the official
SDK. Nothing is sent to any provider unless ALL of these hold:
  1. the owner enabled it ("הפעל AI" in WhatsApp + PIN, or `chief consent ai on`)
  2. credentials exist (ANTHROPIC_API_KEY / _FILE, or ANTHROPIC_USE_PROFILE=true
     after `ant auth login`) - a Claude Code subscription is NOT an API key
  3. the daily / monthly budget is not exhausted
Otherwise callers get None and fall back to the offline features.

The gate is checked on every call, so revoking consent takes effect at once.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from typing import Any

from .db import Database
from .settings import Settings
from .timeutil import now_ts, start_of_local_day

log = logging.getLogger("chief.llm")

# USD per million tokens (input, output, cache read, cache write 5m). Override with LLM_PRICES='{"model": [..]}'.
PRICES = {
    "claude-opus-5-5": (4.0, 20.0, 0.20, 5.0),
    "claude-sonnet-5-5": (3.0, 15.0, 0.30, 3.75),
    "claude-haiku-5-5": (1.0, 5.0, 0.10, 1.25),
}


@dataclass
class ToolCall:
    id: str
    name: str
    input: dict


@dataclass
class LLMResponse:
    text: str
    tool_calls: list[ToolCall]
    stop_reason: str
    content: Any  # provider-native content, echoed back in a tool loop
    usage: dict = field(default_factory=dict)


class LLMProvider:
    name = "base"
    model = ""

    def create(self, *, system: str, messages: list[dict], tools: list[dict] | None = None, max_tokens: int = 2000,
               effort: str = "medium", json_schema: dict | None = None) -> LLMResponse:
        raise NotImplementedError

    @staticmethod
    def tool_result_message(results: list[tuple[str, str, bool]]) -> dict:
        return {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": tid, "content": content, **({"is_error": True} if err else {})}
            for tid, content, err in results
        ]}


class AnthropicProvider(LLMProvider):
    name = "anthropic"

    def __init__(self, model: str):
        import anthropic  # imported lazily: the offline agent never needs it

        self.model = model
        self.client = anthropic.Anthropic(max_retries=2, timeout=90)

    def create(self, *, system, messages, tools=None, max_tokens=2000, effort="medium", json_schema=None) -> LLMResponse:
        output_config: dict[str, Any] = {"effort": effort}
        if json_schema:
            output_config["format"] = {"type": "json_schema", "schema": json_schema}
        params: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            # stable system prompt first, cached across calls
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "messages": messages,
            "output_config": output_config,
            # on a safety decline, re-run server-side on Anthropic's recommended fallback model
            "betas": ["server-side-fallback-2026-07-01"],
            "fallbacks": "default",
        }
        if tools:
            params["tools"] = tools
        resp = self.client.beta.messages.create(**params)
        text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
        calls = [ToolCall(b.id, b.name, dict(b.input or {})) for b in resp.content if getattr(b, "type", "") == "tool_use"]
        u = resp.usage
        usage = {
            "input_tokens": getattr(u, "input_tokens", 0) or 0,
            "output_tokens": getattr(u, "output_tokens", 0) or 0,
            "cache_read_tokens": getattr(u, "cache_read_input_tokens", 0) or 0,
            "cache_write_tokens": getattr(u, "cache_creation_input_tokens", 0) or 0,
        }
        return LLMResponse(text, calls, resp.stop_reason or "", resp.content, usage)


class FakeProvider(LLMProvider):
    """Scripted provider for tests: a list of LLMResponse or callables(messages)->LLMResponse."""

    name = "fake"
    model = "fake-model"

    def __init__(self, script: list | None = None):
        self.script = list(script or [])
        self.calls: list[dict] = []

    def create(self, *, system, messages, tools=None, max_tokens=2000, effort="medium", json_schema=None) -> LLMResponse:
        self.calls.append({"system": system, "messages": json.loads(json.dumps(messages, default=str)),
                           "tools": tools, "json_schema": json_schema})
        if not self.script:
            return LLMResponse("(no scripted reply)", [], "end_turn", [{"type": "text", "text": "(no scripted reply)"}])
        nxt = self.script.pop(0)
        r = nxt(messages) if callable(nxt) else nxt
        if r.content is None:
            content = ([{"type": "text", "text": r.text}] if r.text else []) + [
                {"type": "tool_use", "id": c.id, "name": c.name, "input": c.input} for c in r.tool_calls]
            r.content = content
        return r


class LLMGate:
    def __init__(self, db: Database, settings: Settings, cfg, tz, provider: LLMProvider | None = None):
        self.db = db
        self.settings = settings
        self.cfg = cfg
        self.tz = tz
        self._provider = provider
        self._prices = dict(PRICES)
        if os.environ.get("LLM_PRICES"):
            try:
                self._prices.update({k: tuple(v) for k, v in json.loads(os.environ["LLM_PRICES"]).items()})
            except ValueError:
                log.warning("ignoring invalid LLM_PRICES")

    def credentials_present(self) -> bool:
        if self._provider is not None:
            return True
        return self.cfg.anthropic_api_key_present or os.environ.get("ANTHROPIC_USE_PROFILE", "").lower() == "true"

    def status(self) -> tuple[bool, str]:
        if not self.settings.get("ai_consent"):
            return False, "consent"
        if not self.credentials_present():
            return False, "no_credentials"
        spent_today, spent_month = self.spend()
        if spent_today >= self.cfg.llm_daily_budget_usd:
            return False, "daily_budget"
        if spent_month >= self.cfg.llm_monthly_budget_usd:
            return False, "monthly_budget"
        return True, "ok"

    def provider(self) -> LLMProvider | None:
        ok, _ = self.status()
        if not ok:
            return None
        if self._provider is None:
            try:
                self._provider = AnthropicProvider(self.cfg.model)
            except Exception as e:
                log.warning("cannot create Anthropic client: %s", e)
                return None
        return self._provider

    def spend(self) -> tuple[float, float]:
        day0 = start_of_local_day(self.tz)
        month0 = now_ts() - 30 * 86400
        today = self.db.scalar("SELECT SUM(cost_usd) FROM llm_usage WHERE ts >= ?", (day0,), 0.0)
        month = self.db.scalar("SELECT SUM(cost_usd) FROM llm_usage WHERE ts >= ?", (month0,), 0.0)
        return float(today or 0), float(month or 0)

    def record(self, purpose: str, model: str, usage: dict) -> float:
        p = self._prices.get(model, PRICES["claude-opus-5-5"])
        cost = (usage.get("input_tokens", 0) * p[0] + usage.get("output_tokens", 0) * p[1]
                + usage.get("cache_read_tokens", 0) * p[2] + usage.get("cache_write_tokens", 0) * p[3]) / 1e6
        self.db.execute(
            "INSERT INTO llm_usage(ts, purpose, model, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, cost_usd) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (now_ts(), purpose, model, usage.get("input_tokens", 0), usage.get("output_tokens", 0),
             usage.get("cache_read_tokens", 0), usage.get("cache_write_tokens", 0), cost),
        )
        return cost
