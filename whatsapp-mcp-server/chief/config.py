"""Static configuration from the environment.

Secrets are read from VAR or VAR_FILE (docker secrets). Nothing here is ever
sent to the LLM. Runtime preferences that the owner changes from WhatsApp
(digest time, quiet hours, ...) live in the database - see settings.py.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _env(key: str, default: str = "") -> str:
    v = os.environ.get(key)
    return v.strip() if v and v.strip() else default


def _secret(key: str) -> str:
    path = _env(key + "_FILE")
    if path:
        try:
            return Path(path).read_text().strip()
        except OSError:
            return ""
    return _env(key)


def _bool(key: str, default: bool) -> bool:
    v = _env(key)
    if not v:
        return default
    return v.lower() in ("1", "true", "yes", "on")


@dataclass
class Config:
    data_dir: Path
    store_dir: Path
    db_path: Path
    media_dir: Path
    timezone: str = "Asia/Jerusalem"
    google_calendar_account: str = ""  # local only: which Google account calendar links open in

    data_provider: str = "bridge"  # bridge | mock
    bridge_url: str = "http://127.0.0.1:8080"
    bridge_token: str = ""
    approval_key: str = ""  # base64, shared with the bridge; NOT given to the MCP server
    default_chat_policy: str = "hidden"  # must match the bridge's DEFAULT_CHAT_POLICY

    assistant_channel: str = "self_chat"  # self_chat | number | meta | console | none
    owner_phone: str = ""  # digits, for the dedicated channels (number / meta)
    agent_prefix: str = "🤖"
    # ASSISTANT_CHANNEL=number: the agent's own WhatsApp number on a second bridge (BRIDGE_ROLE=assistant)
    assistant_bridge_url: str = "http://127.0.0.1:8081"
    assistant_bridge_token: str = ""
    assistant_phone: str = ""  # digits of the agent's own number - its chat is never analysed

    meta_token: str = ""
    meta_phone_number_id: str = ""
    meta_app_secret: str = ""
    meta_verify_token: str = ""
    meta_graph_version: str = "v23.0"
    meta_listen: str = "127.0.0.1:8090"
    meta_window_template: str = ""  # approved template used outside the 24h window

    anthropic_api_key_present: bool = False
    model: str = "claude-opus-5-5"
    extraction_model: str = "claude-opus-5-5"
    llm_daily_budget_usd: float = 1.0
    llm_monthly_budget_usd: float = 20.0
    llm_max_context_messages: int = 60

    transcription: str = "local"  # local | off
    whisper_model: str = "small"
    whisper_device: str = "cpu"
    whisper_compute_type: str = "int8"
    ocr: bool = True

    snd_url: str = ""  # the owner's SND app, e.g. https://snd.example.com (chief/snd.py); empty = off
    snd_token_file: str = ""  # default: <data_dir>/private/snd_agent_token

    command_max_age_min: int = 15
    poll_interval_sec: float = 1.0
    tick_interval_sec: float = 30.0
    extra: dict = field(default_factory=dict)

    @property
    def is_mock(self) -> bool:
        return self.data_provider == "mock"


def load_config(**overrides) -> Config:
    data_dir = Path(_env("DATA_DIR", "./data")).resolve()
    store_dir = Path(_env("STORE_DIR", str(data_dir / "store"))).resolve()
    cfg = Config(
        data_dir=data_dir,
        store_dir=store_dir,
        db_path=Path(_env("DB_PATH", str(store_dir / "messages.db"))).resolve(),
        media_dir=Path(_env("MEDIA_DIR", str(store_dir / "media"))).resolve(),
        timezone=_env("TIMEZONE", "Asia/Jerusalem"),
        google_calendar_account=_env("GOOGLE_CALENDAR_ACCOUNT").strip(),
        data_provider=_env("DATA_PROVIDER", "bridge"),
        bridge_url=_env("BRIDGE_URL", "http://127.0.0.1:8080").rstrip("/"),
        bridge_token=_secret("BRIDGE_API_TOKEN"),
        approval_key=_secret("APPROVAL_SIGNING_KEY"),
        default_chat_policy=_env("DEFAULT_CHAT_POLICY", "hidden"),
        assistant_channel=_env("ASSISTANT_CHANNEL", "self_chat"),
        owner_phone="".join(ch for ch in _env("OWNER_PHONE") if ch.isdigit()),
        agent_prefix=_env("AGENT_PREFIX", "🤖"),
        assistant_bridge_url=_env("ASSISTANT_BRIDGE_URL", "http://127.0.0.1:8081").rstrip("/"),
        assistant_bridge_token=_secret("ASSISTANT_BRIDGE_TOKEN") or _secret("BRIDGE_API_TOKEN"),
        assistant_phone="".join(ch for ch in _env("WA_ASSISTANT_PHONE") if ch.isdigit()),
        meta_token=_secret("META_ACCESS_TOKEN"),
        meta_phone_number_id=_env("META_PHONE_NUMBER_ID"),
        meta_app_secret=_secret("META_APP_SECRET"),
        meta_verify_token=_secret("META_VERIFY_TOKEN"),
        meta_graph_version=_env("META_GRAPH_VERSION", "v23.0"),
        meta_listen=_env("META_WEBHOOK_LISTEN", "127.0.0.1:8090"),
        meta_window_template=_env("META_WINDOW_TEMPLATE"),
        anthropic_api_key_present=bool(_secret("ANTHROPIC_API_KEY")),
        model=_env("CHIEF_MODEL", "claude-opus-5-5"),
        extraction_model=_env("CHIEF_EXTRACTION_MODEL", _env("CHIEF_MODEL", "claude-opus-5-5")),
        llm_daily_budget_usd=float(_env("LLM_DAILY_BUDGET_USD", "1.0")),
        llm_monthly_budget_usd=float(_env("LLM_MONTHLY_BUDGET_USD", "20.0")),
        transcription=_env("TRANSCRIPTION", "local"),
        whisper_model=_env("WHISPER_MODEL", "small"),
        whisper_device=_env("WHISPER_DEVICE", "cpu"),
        whisper_compute_type=_env("WHISPER_COMPUTE_TYPE", "int8"),
        ocr=_bool("OCR_ENABLED", True),
        command_max_age_min=int(_env("COMMAND_MAX_AGE_MIN", "15")),
        snd_url=_env("SND_URL").rstrip("/"),
        snd_token_file=_env("SND_TOKEN_FILE"),
    )
    # ANTHROPIC_API_KEY_FILE support: export for the SDK without logging it.
    key = _secret("ANTHROPIC_API_KEY")
    if key and not os.environ.get("ANTHROPIC_API_KEY"):
        os.environ["ANTHROPIC_API_KEY"] = key
    for k, v in overrides.items():
        setattr(cfg, k, v)
    if cfg.default_chat_policy not in ("hidden", "never_store", "read_only"):
        raise ValueError("DEFAULT_CHAT_POLICY must be hidden, never_store or read_only")
    if cfg.data_provider not in ("bridge", "mock"):
        raise ValueError("DATA_PROVIDER must be bridge or mock")
    return cfg
