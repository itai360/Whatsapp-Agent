from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Inbound:
    id: str
    text: str
    ts: int
    channel: str
    media_type: str = ""
    mime_type: str = ""
    filename: str = ""
    quoted_id: str = ""
    chat_jid: str = ""  # where the media lives (for download)
    local_path: str = ""  # already-downloaded media (meta / tests)
    interactive_id: str = ""  # button / list reply id ("m:<menu>:<n>")


@dataclass
class Outbound:
    text: str
    menu_id: str = ""
    options: list[tuple[str, str]] = field(default_factory=list)  # (reply id, title) for interactive UIs
    media: dict | None = None  # {"chat_jid", "message_id"} - forward media the owner may see
    file_path: str = ""  # local file (meta channel uploads it)
    attachment: dict | None = None  # small generated file {"filename", "mime", "data": bytes} (calendar .ics)
    is_notification: bool = False


@dataclass
class SendResult:
    ok: bool
    message_id: str = ""
    status: str = ""
    error: str = ""


class AssistantChannel:
    name = "base"
    supports_interactive = False

    def poll(self) -> list[Inbound]:
        return []

    def send(self, out: Outbound) -> SendResult:
        raise NotImplementedError

    def download(self, msg: Inbound) -> str:
        """Return a local path for the media of an inbound message, or ''."""
        return msg.local_path

    def other_events(self) -> list[dict]:
        return []

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass
