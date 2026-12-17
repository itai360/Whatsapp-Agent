"""The owner's own WhatsApp chat ("Message Yourself") as the assistant channel.

Inbound: the bridge writes only *live* messages *typed by the owner* in the
self chat to the events table (kind=assistant_message). Agent echoes (IDs the
bridge reserved before sending, or the agent prefix) and history-sync copies
never become events - that is the loop-prevention boundary. The cursor is
persisted, so a restart neither replays nor skips commands.

Outbound: /api/send kind=assistant - the bridge only allows the owner's own
number for this kind.

Known limitation: WhatsApp normally does not push-notify you about messages
in your own chat that come from another of your linked devices, so proactive
digests may arrive silently. Use the dedicated-number (meta) channel if you
need real notifications.
"""

from __future__ import annotations

import json
import logging

from ..timeutil import now_ts
from .base import AssistantChannel, Inbound, Outbound, SendResult

log = logging.getLogger("chief.selfchat")


class SelfChatChannel(AssistantChannel):
    name = "self_chat"

    def __init__(self, db, provider):
        self.db = db
        self.provider = provider
        self._other: list[dict] = []

    def poll(self) -> list[Inbound]:
        cursor = int(self.db.kv_get("assistant_events_cursor", -1))  # 0 is a valid cursor
        if cursor < 0:
            # first start: do not execute anything that happened before the agent existed
            cursor = int(self.db.scalar("SELECT MAX(seq) FROM events", (), 0) or 0)
            self.db.kv_set("assistant_events_cursor", cursor)
            return []
        rows = self.db.query("SELECT seq, kind, chat_jid, ref_id, ts, payload FROM events WHERE seq > ? ORDER BY seq LIMIT 100",
                             (cursor,))
        out: list[Inbound] = []
        for r in rows:
            cursor = r["seq"]
            try:
                payload = json.loads(r["payload"] or "{}")
            except ValueError:
                payload = {}
            if r["kind"] == "assistant_message":
                out.append(Inbound(
                    id=r["ref_id"], text=payload.get("text") or "", ts=r["ts"] or now_ts(), channel=self.name,
                    media_type=payload.get("media_type") or "", mime_type=payload.get("mime_type") or "",
                    filename=payload.get("filename") or "", quoted_id=payload.get("quoted_id") or "",
                    chat_jid=r["chat_jid"] or "",
                ))
            else:
                self._other.append({"kind": r["kind"], "chat_jid": r["chat_jid"], "ref_id": r["ref_id"],
                                    "ts": r["ts"], "payload": payload})
        if rows:
            self.db.kv_set("assistant_events_cursor", cursor)
        return out

    def other_events(self) -> list[dict]:
        ev, self._other = self._other, []
        return ev

    def send(self, out: Outbound) -> SendResult:
        text = out.text
        if out.options and not out.menu_id:
            text += "\n" + "\n".join(f"{i}. {t}" for i, (_, t) in enumerate(out.options, 1))
        if out.attachment:
            res = self.provider.send_assistant(text, attachment=out.attachment)
        else:
            res = self.provider.send_assistant(text, media=out.media)
        st = res.get("status") or ("sent" if res.get("success") else "failed")
        return SendResult(st == "sent", res.get("message_id", ""), st, "" if st == "sent" else res.get("message", ""))

    def download(self, msg: Inbound) -> str:
        if msg.local_path:
            return msg.local_path
        if not msg.media_type or not msg.chat_jid:
            return ""
        res = self.provider.download_media(msg.id, msg.chat_jid, assistant=True)
        return res.get("path", "") if res.get("success") else ""
