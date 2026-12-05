"""Offline provider for development, demos and tests. Uses the same database
schema as the bridge; nothing leaves the machine. Approved "sends" are
written to mock_outbox and appear as outgoing messages in the chat."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from pathlib import Path

from ..approvals import approval_payload, decode_key
from ..timeutil import now_ts
from .base import WhatsAppDataProvider

OWNER_JID = "972500000001@s.whatsapp.net"


class MockProvider(WhatsAppDataProvider):
    name = "mock"

    def __init__(self, db, cfg):
        self.db = db
        self.cfg = cfg
        self.key = decode_key(cfg.approval_key) if cfg.approval_key else None
        self.connected = True
        self.killed = False

    def status(self) -> dict:
        return {"connected": self.connected and not self.killed, "logged_in": True, "own_jid": OWNER_JID,
                "connection_state": "killed" if self.killed else ("connected" if self.connected else "disconnected"),
                "kill_switch": self.killed, "account_role": "test", "mock": True,
                "history_sync_last_at": self.db.bridge_kv("history_sync_last_at")}

    def _new_id(self) -> str:
        return "MOCK" + secrets.token_hex(8).upper()

    def send_assistant(self, text: str, media: dict | None = None, attachment: dict | None = None) -> dict:
        if self.killed:
            return {"success": False, "status": "rejected", "message": "kill switch engaged"}
        mid = self._new_id()
        ts = now_ts()
        self.db.execute("INSERT INTO mock_outbox(id, chat_jid, kind, text, media, ts) VALUES (?,?,?,?,?,?)",
                        (mid, OWNER_JID, "assistant", text, str(media or (attachment or {}).get("filename", "")), ts))
        self.db.execute(
            "INSERT OR IGNORE INTO assistant_messages(id, chat_jid, sender_jid, content, ts, is_from_me, from_agent, source) "
            "VALUES (?,?,?,?,?,1,1,'live')", (mid, OWNER_JID, OWNER_JID, f"{self.cfg.agent_prefix} {text}", ts))
        return {"success": True, "status": "sent", "message_id": mid, "timestamp": ts}

    def send_approved(self, recipient: str, text: str, approval: dict, media: dict | None = None) -> dict:
        # Same checks the bridge performs (approval.go / api.go), so tests exercise them.
        if self.killed:
            return {"success": False, "status": "rejected", "message": "kill switch engaged"}
        if self.key is None:
            return {"success": False, "status": "rejected", "message": "no approval key"}
        exp = int(approval.get("expires_at", 0))
        if exp <= now_ts() or exp - now_ts() > 3600:
            return {"success": False, "status": "rejected", "message": "approval expired"}
        mc, mm = (media or {}).get("chat_jid", ""), (media or {}).get("message_id", "")
        payload = approval_payload(approval.get("id", ""), recipient, text, mc, mm, exp)
        expect = hmac.new(self.key, payload.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expect, approval.get("signature", "")):
            return {"success": False, "status": "rejected", "message": "bad approval signature"}
        pol = self.db.scalar("SELECT policy FROM chat_policy WHERE jid = ?", (recipient,), "hidden")
        if pol != "read_send":
            return {"success": False, "status": "rejected", "message": "chat policy does not allow sending"}
        if self.db.scalar("SELECT 1 FROM outbound_messages WHERE approval_id = ?", (approval["id"],)):
            return {"success": False, "status": "rejected", "message": "approval already used"}
        mid = self._new_id()
        ts = now_ts()
        self.db.execute("INSERT INTO outbound_messages(id, chat_jid, kind, approval_id, content_sha256, status, server_ts, "
                        "created_at, updated_at) VALUES (?,?,?,?,?, 'sent', ?, ?, ?)",
                        (mid, recipient, "approved", approval["id"], hashlib.sha256(text.encode()).hexdigest(), ts, ts, ts))
        self.db.execute("INSERT INTO mock_outbox(id, chat_jid, kind, text, media, ts) VALUES (?,?,?,?,?,?)",
                        (mid, recipient, "approved", text, str(media or ""), ts))
        self.db.execute(
            "INSERT INTO messages(id, chat_jid, sender, sender_jid, content, timestamp, ts, is_from_me, source) "
            "VALUES (?,?,?,?,?,datetime(?, 'unixepoch'),?,1,'live')",
            (mid, recipient, OWNER_JID.split("@")[0], OWNER_JID, text, ts, ts))
        self.db.execute("UPDATE chats SET last_ts = ? WHERE jid = ?", (ts, recipient))
        return {"success": True, "status": "sent", "message_id": mid, "timestamp": ts}

    def download_media(self, message_id: str, chat_jid: str, assistant: bool = False) -> dict:
        table = "assistant_messages" if assistant else "messages"
        if not assistant:
            pol = self.db.scalar("SELECT policy FROM chat_policy WHERE jid = ?", (chat_jid,), self.cfg.default_chat_policy)
            if pol not in ("read_only", "read_send"):
                return {"success": False, "message": "chat is not readable under the current policy"}
        r = self.db.one(f"SELECT local_path, filename, media_type, mime_type FROM {table} WHERE id = ? AND chat_jid = ?",
                        (message_id, chat_jid))
        if not r or not r["local_path"]:
            return {"success": False, "message": "media not available in mock data"}
        p = (Path(self.cfg.media_dir) / r["local_path"]).resolve()
        if not p.is_file():
            return {"success": False, "message": "mock media file missing"}
        return {"success": True, "path": str(p), "relative_path": r["local_path"], "filename": r["filename"],
                "media_type": r["media_type"], "mime_type": r["mime_type"], "size": p.stat().st_size}

    def group_members(self, jid: str) -> dict:
        rows = self.db.query("SELECT DISTINCT sender_jid, sender_name FROM messages WHERE chat_jid = ? AND is_from_me = 0", (jid,))
        return {"success": True, "members": [{"jid": r[0], "name": r[1] or ""} for r in rows]}

    def reload_policies(self) -> None:
        pass

    def kill(self, logout: bool = False, reason: str = "owner") -> dict:
        self.killed = True
        self.db.execute("INSERT INTO bridge_kv(key, value, updated_at) VALUES ('kill_switch','engaged',?) "
                        "ON CONFLICT(key) DO UPDATE SET value='engaged'", (now_ts(),))
        return {"success": True, "logged_out": logout}

    def resume(self) -> dict:
        self.killed = False
        self.db.execute("UPDATE bridge_kv SET value = '' WHERE key = 'kill_switch'")
        return {"success": True}

    def revoke(self, message_id: str) -> dict:
        return {"success": True}

    def sync_directory(self) -> dict:
        self.directory_syncs = getattr(self, "directory_syncs", 0) + 1
        return {"success": True, "groups": 0, "contacts": 0}

    def relink(self) -> dict:
        self.relinked = True
        return {"success": True}
