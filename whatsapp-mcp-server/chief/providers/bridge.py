"""HTTP client for the hardened Go bridge (whatsapp-bridge/api.go).

Replaces the upstream `requests` calls in whatsapp.py. The bridge listens on
localhost / the internal docker network only and needs a bearer token."""

from __future__ import annotations

import base64
import logging

import httpx

from .base import ProviderError, WhatsAppDataProvider

log = logging.getLogger("chief.bridge")


class BridgeProvider(WhatsAppDataProvider):
    name = "bridge"

    def __init__(self, cfg):
        if not cfg.bridge_token:
            raise ProviderError("BRIDGE_API_TOKEN is not set")
        self.base = cfg.bridge_url
        self.client = httpx.Client(
            base_url=self.base, timeout=httpx.Timeout(30.0, read=150.0),
            headers={"Authorization": f"Bearer {cfg.bridge_token}"},
        )

    def _post(self, path: str, body: dict, timeout: float | None = None) -> dict:
        try:
            r = self.client.post(path, json=body, timeout=timeout or httpx.USE_CLIENT_DEFAULT)
        except httpx.HTTPError as e:
            raise ProviderError(f"bridge unreachable: {e}") from e
        try:
            data = r.json()
        except ValueError:
            data = {"success": False, "message": r.text[:200]}
        data.setdefault("http_status", r.status_code)
        return data

    def status(self) -> dict:
        try:
            r = self.client.get("/api/status", timeout=5)
            return r.json()
        except (httpx.HTTPError, ValueError) as e:
            return {"connected": False, "connection_state": "bridge_unreachable", "error": str(e)}

    def send_assistant(self, text: str, media: dict | None = None, attachment: dict | None = None) -> dict:
        body = {"recipient": "assistant", "message": text, "kind": "assistant"}
        if media:
            body["media"] = media
        if attachment:
            # a small generated file (calendar .ics); the bridge accepts it only for kind=assistant
            body["attachment"] = {"filename": attachment["filename"], "mime_type": attachment["mime"],
                                  "data": base64.b64encode(attachment["data"]).decode()}
        try:
            return self._post("/api/send", body)
        except ProviderError as e:
            return {"success": False, "status": "unknown", "message": str(e)}

    def send_approved(self, recipient: str, text: str, approval: dict, media: dict | None = None) -> dict:
        body = {"recipient": recipient, "message": text, "kind": "approved", "approval": approval}
        if media:
            body["media"] = media
        try:
            return self._post("/api/send", body)
        except ProviderError as e:
            # the request may or may not have reached WhatsApp
            return {"success": False, "status": "unknown", "message": str(e)}

    def download_media(self, message_id: str, chat_jid: str, assistant: bool = False) -> dict:
        body = {"message_id": message_id, "chat_jid": chat_jid}
        if assistant:
            body["assistant"] = True
        return self._post("/api/download", body, timeout=150)

    def group_members(self, jid: str) -> dict:
        try:
            return self.client.get("/api/groups/members", params={"jid": jid}).json()
        except (httpx.HTTPError, ValueError) as e:
            return {"success": False, "message": str(e)}

    def reload_policies(self) -> None:
        try:
            self._post("/api/policy/reload", {})
        except ProviderError:
            log.warning("policy reload failed - the bridge re-reads policies every 5s anyway")

    def kill(self, logout: bool = False, reason: str = "owner") -> dict:
        return self._post("/api/kill", {"logout": logout, "reason": reason})

    def resume(self) -> dict:
        return self._post("/api/resume", {})

    def revoke(self, message_id: str) -> dict:
        return self._post("/api/revoke", {"message_id": message_id})

    def sync_directory(self) -> dict:
        try:
            return self._post("/api/directory/sync", {}, timeout=70)
        except ProviderError as e:
            return {"success": False, "message": str(e)}

    def relink(self) -> dict:
        return self._post("/api/relink", {"confirm": "RELINK"})
