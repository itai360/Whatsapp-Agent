"""The agent's own WhatsApp number as the assistant channel (ASSISTANT_CHANNEL=number).

A second bridge runs with BRIDGE_ROLE=assistant on a separate number (a second SIM / eSIM with WhatsApp or
WhatsApp Business). On the owner's phone the agent is then a contact of its own: its messages arrive like
anyone else's and pop up as notifications - unlike the self chat, where everything looks as if she wrote it.

That bridge reads nobody but the owner (OWNER_PHONE) and sends to nobody else - enforced in Go, not here. It keeps
its own database; this channel polls its events over the API (GET /api/events) with a persisted cursor, so a
restart neither replays nor skips a command, and the first start never executes anything older.

Files: a file the owner sends to the agent is downloaded by that bridge into its store (the same data volume);
a file the agent shows her from a chat is fetched from the main bridge (the permission filter applies there)
and sent inline - the assistant bridge never reads another chat's media.

Not possible here: deleting her PIN message for her (WhatsApp only lets the sender delete) - the PIN prompt
asks her to delete it herself.
"""

from __future__ import annotations

import base64
import logging
import mimetypes
import re
from pathlib import Path

import httpx

from ..timeutil import now_ts
from .base import AssistantChannel, Inbound, Outbound, SendResult

log = logging.getLogger("chief.number")
CURSOR = "assistant_number_cursor"
MAX_FILE = 32 * 1024 * 1024


class NumberChannel(AssistantChannel):
    name = "number"

    def __init__(self, cfg, db, provider, http: httpx.Client | None = None):
        self.cfg = cfg
        self.db = db
        self.provider = provider  # the main bridge: media of chats the owner allowed
        self.http = http or httpx.Client(
            base_url=cfg.assistant_bridge_url, timeout=httpx.Timeout(30.0, read=150.0),
            headers={"Authorization": f"Bearer {cfg.assistant_bridge_token}"})

    # -- inbound ---------------------------------------------------------------------------------
    def _cursor(self) -> int:
        v = self.db.kv_get(CURSOR)
        return -1 if v is None else int(v)

    def poll(self) -> list[Inbound]:
        cursor = self._cursor()
        try:
            r = self.http.get("/api/events", params={"after": max(cursor, 0), "limit": 100}, timeout=10)
            data = r.json()
        except (httpx.HTTPError, ValueError) as e:
            log.debug("assistant bridge unreachable: %s", e)
            return []
        if r.status_code != 200 or not data.get("success"):
            log.warning("assistant bridge events: %s", r.status_code)
            return []
        if cursor < 0:
            # first start: nothing written before the agent existed is executed
            self.db.kv_set(CURSOR, int(data.get("last_seq") or 0))
            return []
        out: list[Inbound] = []
        for e in data.get("events") or []:
            cursor = max(cursor, int(e.get("seq") or 0))
            if e.get("kind") != "assistant_message":
                continue
            p = e.get("payload") or {}
            out.append(Inbound(
                id=e.get("ref_id") or "", text=p.get("text") or "", ts=int(e.get("ts") or now_ts()), channel=self.name,
                media_type=p.get("media_type") or "", mime_type=p.get("mime_type") or "",
                filename=p.get("filename") or "", quoted_id=p.get("quoted_id") or "", chat_jid=e.get("chat_jid") or ""))
        if cursor > self._cursor():
            self.db.kv_set(CURSOR, cursor)
        return out

    def download(self, msg: Inbound) -> str:
        if msg.local_path:
            return msg.local_path
        if not msg.media_type or not msg.chat_jid:
            return ""
        try:
            r = self.http.post("/api/download", json={"message_id": msg.id, "chat_jid": msg.chat_jid,
                                                      "assistant": True}, timeout=150)
            data = r.json()
        except (httpx.HTTPError, ValueError) as e:
            log.warning("assistant media download failed: %s", e)
            return ""
        return data.get("path", "") if data.get("success") else ""

    # -- outbound --------------------------------------------------------------------------------
    def send(self, out: Outbound) -> SendResult:
        text = out.text
        if out.options and not out.menu_id:
            text += "\n" + "\n".join(f"{i}. {t}" for i, (_, t) in enumerate(out.options, 1))
        body: dict = {"recipient": "assistant", "message": text, "kind": "assistant"}
        attachment = out.attachment
        if not attachment and (out.media or out.file_path):
            attachment = self._file_for_owner(out)
            if attachment is None:
                body["message"] = text + "\n_(את הקובץ עצמו לא הצלחתי לצרף)_"
        if attachment:
            body["attachment"] = {"filename": attachment["filename"], "mime_type": attachment["mime"],
                                  "data": base64.b64encode(attachment["data"]).decode()}
        try:
            r = self.http.post("/api/send", json=body)
            res = r.json()
        except (httpx.HTTPError, ValueError) as e:
            return SendResult(False, "", "unknown", str(e))
        st = res.get("status") or ("sent" if res.get("success") else "failed")
        return SendResult(st == "sent", res.get("message_id", ""), st, "" if st == "sent" else res.get("message", ""))

    def _file_for_owner(self, out: Outbound) -> dict | None:
        path = out.file_path
        if out.media:
            try:
                res = self.provider.download_media(out.media["message_id"], out.media["chat_jid"])
            except Exception as e:  # noqa: BLE001 - the main bridge refuses media of chats she did not allow
                log.warning("media for the owner unavailable: %s", e)
                return None
            path = res.get("path", "") if res.get("success") else ""
        p = Path(path) if path else None
        if not p or not p.is_file() or p.stat().st_size > MAX_FILE:
            return None
        mime = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        return {"filename": _plain_name(p), "mime": mime, "data": p.read_bytes()}

    def status(self) -> dict:
        try:
            return self.http.get("/api/status", timeout=5).json()
        except (httpx.HTTPError, ValueError) as e:
            return {"connected": False, "connection_state": "assistant_bridge_unreachable", "error": str(e)}


def _plain_name(p: Path) -> str:
    """A file name the assistant bridge accepts: no path parts, no '..', at most 120 chars."""
    name = re.sub(r"[\x00-\x1f/\\]", "_", p.name)
    while ".." in name:
        name = name.replace("..", ".")
    suffix = Path(name).suffix[:20]
    return (name[: 120 - len(suffix)] + suffix) if len(name) > 120 else (name or "file")
