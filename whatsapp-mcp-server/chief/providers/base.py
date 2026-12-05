from __future__ import annotations


class ProviderError(RuntimeError):
    pass


class WhatsAppDataProvider:
    """Interface. Everything returns plain dicts (the bridge's JSON shape)."""

    name = "base"

    def status(self) -> dict:
        raise NotImplementedError

    def send_assistant(self, text: str, media: dict | None = None, attachment: dict | None = None) -> dict:
        """Send to the owner's own chat (self-chat channel only)."""
        raise NotImplementedError

    def send_approved(self, recipient: str, text: str, approval: dict, media: dict | None = None) -> dict:
        """Send to a third party. The bridge verifies the approval signature."""
        raise NotImplementedError

    def download_media(self, message_id: str, chat_jid: str, assistant: bool = False) -> dict:
        raise NotImplementedError

    def group_members(self, jid: str) -> dict:
        raise NotImplementedError

    def reload_policies(self) -> None:
        raise NotImplementedError

    def kill(self, logout: bool = False, reason: str = "owner") -> dict:
        raise NotImplementedError

    def resume(self) -> dict:
        raise NotImplementedError

    def revoke(self, message_id: str) -> dict:
        raise NotImplementedError

    def sync_directory(self) -> dict:
        """Import joined groups and saved contacts as chat metadata (no messages)."""
        raise NotImplementedError

    def relink(self) -> dict:
        """Unlink the device so a new QR pairing brings a fresh history sync."""
        raise NotImplementedError
