"""Dedicated assistant number on the official WhatsApp Business Cloud API.

Use this when the self chat is not good enough (no push notifications). The
agent gets its own business number; the owner chats with it like with any
contact. Only the owner's number (OWNER_PHONE) is served - messages from
anyone else get no reply at all, so nobody learns an agent exists.

Security:
  * every webhook POST must carry a valid X-Hub-Signature-256 (HMAC-SHA256 of
    the raw body with META_APP_SECRET), otherwise 401
  * the GET verification handshake needs META_VERIFY_TOKEN
  * the webhook listens on localhost by default - put it behind your own
    HTTPS reverse proxy / tunnel; it is not an MCP endpoint

Cloud API rules handled here:
  * interactive lists (<=10 rows, row title <=24 chars) and reply buttons
    (<=3, <=20 chars); body <=1024 chars - longer text is sent first and the
    menu follows as a short message
  * the 24-hour customer-service window: outside it free-form messages are
    not delivered, so proactive messages need an approved template
    (META_WINDOW_TEMPLATE). Without one, proactive messages wait until the
    owner writes again.
NOT tested against the live Meta API in this repository (no credentials) -
only with recorded payload shapes in the test suite.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import queue
import threading
from pathlib import Path

import httpx

from ..timeutil import now_ts
from .base import AssistantChannel, Inbound, Outbound, SendResult

log = logging.getLogger("chief.meta")
WINDOW = 24 * 3600


def verify_signature(app_secret: str, body: bytes, header: str) -> bool:
    if not app_secret or not header or not header.startswith("sha256="):
        return False
    expect = hmac.new(app_secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expect, header[7:])


def parse_webhook(payload: dict, owner_phone: str) -> list[Inbound]:
    """Extract owner messages from a Cloud API webhook payload."""
    out: list[Inbound] = []
    for entry in payload.get("entry", []) or []:
        for change in entry.get("changes", []) or []:
            value = change.get("value", {}) or {}
            for m in value.get("messages", []) or []:
                sender = "".join(ch for ch in str(m.get("from", "")) if ch.isdigit())
                if not owner_phone or sender != owner_phone:
                    log.info("ignoring message from a non-owner number")
                    continue
                typ = m.get("type", "")
                ib = Inbound(id=m.get("id", ""), text="", ts=int(m.get("timestamp", now_ts())), channel="meta")
                ctx = m.get("context") or {}
                ib.quoted_id = ctx.get("id", "")
                if typ == "text":
                    ib.text = (m.get("text") or {}).get("body", "")
                elif typ == "interactive":
                    it = m.get("interactive") or {}
                    reply = it.get("list_reply") or it.get("button_reply") or {}
                    ib.interactive_id = reply.get("id", "")
                    ib.text = reply.get("title", "")
                elif typ == "button":
                    ib.text = (m.get("button") or {}).get("text", "")
                elif typ in ("audio", "voice", "document", "image", "video"):
                    media = m.get(typ) or {}
                    ib.media_type = "audio" if typ == "voice" else typ
                    ib.mime_type = media.get("mime_type", "")
                    ib.filename = media.get("filename", "")
                    ib.text = media.get("caption", "")
                    ib.chat_jid = "meta:" + media.get("id", "")
                else:
                    continue
                out.append(ib)
    return out


def build_payloads(to: str, out: Outbound) -> list[dict]:
    """Translate an Outbound into one or more Cloud API message bodies."""
    base = {"messaging_product": "whatsapp", "recipient_type": "individual", "to": to}
    msgs: list[dict] = []
    text = out.text
    opts = out.options[:10]
    if not opts:
        for chunk in _chunks(text, 4000):
            msgs.append({**base, "type": "text", "text": {"body": chunk, "preview_url": False}})
        return msgs
    body = text
    if len(text) > 1024:
        for chunk in _chunks(text, 4000):
            msgs.append({**base, "type": "text", "text": {"body": chunk, "preview_url": False}})
        body = "בחרי פעולה:"
    if len(opts) <= 3 and all(len(t) <= 20 for _, t in opts):
        inter = {"type": "button", "body": {"text": body},
                 "action": {"buttons": [{"type": "reply", "reply": {"id": i[:256], "title": t[:20]}} for i, t in opts]}}
    else:
        inter = {"type": "list", "body": {"text": body}, "action": {
            "button": "בחר",
            "sections": [{"title": "אפשרויות", "rows": [{"id": i[:200], "title": t[:24]} for i, t in opts]}]}}
    msgs.append({**base, "type": "interactive", "interactive": inter})
    return msgs


def _chunks(s: str, n: int) -> list[str]:
    return [s[i:i + n] for i in range(0, len(s), n)] or [""]


class MetaChannel(AssistantChannel):
    name = "meta"
    supports_interactive = True

    def __init__(self, cfg, db, http: httpx.Client | None = None):
        if not (cfg.meta_token and cfg.meta_phone_number_id and cfg.meta_app_secret and cfg.meta_verify_token
                and cfg.owner_phone):
            raise ValueError("meta channel needs META_ACCESS_TOKEN, META_PHONE_NUMBER_ID, META_APP_SECRET, "
                             "META_VERIFY_TOKEN and OWNER_PHONE")
        self.cfg = cfg
        self.db = db
        self.q: queue.Queue[Inbound] = queue.Queue()
        self.http = http or httpx.Client(timeout=30, headers={"Authorization": f"Bearer {cfg.meta_token}"})
        self.graph = f"https://graph.facebook.com/{cfg.meta_graph_version}"
        self._server = None

    # -- webhook -------------------------------------------------------------------------
    def app(self):
        from starlette.applications import Starlette
        from starlette.requests import Request
        from starlette.responses import PlainTextResponse, Response
        from starlette.routing import Route

        async def verify(request: Request):
            p = request.query_params
            if p.get("hub.mode") == "subscribe" and hmac.compare_digest(p.get("hub.verify_token", ""), self.cfg.meta_verify_token):
                return PlainTextResponse(p.get("hub.challenge", ""))
            return Response(status_code=403)

        async def receive(request: Request):
            body = await request.body()
            if len(body) > 1_000_000 or not verify_signature(self.cfg.meta_app_secret, body,
                                                             request.headers.get("x-hub-signature-256", "")):
                return Response(status_code=401)
            try:
                payload = json.loads(body)
            except ValueError:
                return Response(status_code=400)
            for ib in parse_webhook(payload, self.cfg.owner_phone):
                self.db.kv_set("meta_last_inbound", ib.ts)
                self.q.put(ib)
            return Response(status_code=200)

        return Starlette(routes=[Route("/webhook", verify, methods=["GET"]), Route("/webhook", receive, methods=["POST"])])

    def start(self) -> None:
        import uvicorn

        host, port = self.cfg.meta_listen.rsplit(":", 1)
        config = uvicorn.Config(self.app(), host=host, port=int(port), log_level="warning", access_log=False)
        self._server = uvicorn.Server(config)
        threading.Thread(target=self._server.run, name="meta-webhook", daemon=True).start()
        log.info("meta webhook listening on %s/webhook", self.cfg.meta_listen)

    def stop(self) -> None:
        if self._server:
            self._server.should_exit = True

    def poll(self) -> list[Inbound]:
        out = []
        while not self.q.empty():
            out.append(self.q.get_nowait())
        return out

    # -- sending ---------------------------------------------------------------------------
    def in_window(self) -> bool:
        last = int(self.db.kv_get("meta_last_inbound", 0) or 0)
        return now_ts() - last < WINDOW

    def send(self, out: Outbound) -> SendResult:
        if not self.in_window():
            deferred = self.db.kv_get("meta_deferred", []) or []
            deferred.append(out.text[:4000])
            self.db.kv_set("meta_deferred", deferred[-10:])
            if self.cfg.meta_window_template:
                return self._post({"messaging_product": "whatsapp", "to": self.cfg.owner_phone, "type": "template",
                                   "template": {"name": self.cfg.meta_window_template, "language": {"code": "he"}}})
            return SendResult(False, "", "deferred", "outside the 24h window and no template configured")
        last = SendResult(False)
        for body in build_payloads(self.cfg.owner_phone, out):
            last = self._post(body)
            if not last.ok:
                break
        if last.ok and out.file_path:
            last = self._send_file(out.file_path)
        if last.ok and out.attachment:
            import tempfile

            with tempfile.TemporaryDirectory() as d:
                fp = Path(d) / Path(out.attachment["filename"]).name
                fp.write_bytes(out.attachment["data"])
                last = self._send_file(str(fp))
        return last

    def deliver_deferred(self) -> list[str]:
        items = self.db.kv_get("meta_deferred", []) or []
        self.db.kv_set("meta_deferred", [])
        return items

    def _post(self, body: dict) -> SendResult:
        try:
            r = self.http.post(f"{self.graph}/{self.cfg.meta_phone_number_id}/messages", json=body)
            data = r.json()
        except (httpx.HTTPError, ValueError) as e:
            return SendResult(False, "", "unknown", str(e))
        if r.status_code >= 300:
            return SendResult(False, "", "failed", json.dumps(data.get("error", {}))[:300])
        mid = ((data.get("messages") or [{}])[0]).get("id", "")
        return SendResult(True, mid, "sent")

    def _send_file(self, path: str) -> SendResult:
        p = Path(path)
        try:
            with p.open("rb") as fh:
                r = self.http.post(f"{self.graph}/{self.cfg.meta_phone_number_id}/media",
                                   data={"messaging_product": "whatsapp"}, files={"file": (p.name, fh)})
            media_id = r.json().get("id")
        except (httpx.HTTPError, ValueError, OSError) as e:
            return SendResult(False, "", "failed", str(e))
        if not media_id:
            return SendResult(False, "", "failed", "upload failed")
        return self._post({"messaging_product": "whatsapp", "to": self.cfg.owner_phone, "type": "document",
                           "document": {"id": media_id, "filename": p.name}})

    def download(self, msg: Inbound) -> str:
        if msg.local_path:
            return msg.local_path
        if not msg.chat_jid.startswith("meta:"):
            return ""
        media_id = msg.chat_jid[5:]
        try:
            meta = self.http.get(f"{self.graph}/{media_id}").json()
            r = self.http.get(meta["url"])
            r.raise_for_status()
        except (httpx.HTTPError, ValueError, KeyError) as e:
            log.warning("meta media download failed: %s", e)
            return ""
        d = Path(self.cfg.media_dir) / "assistant"
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
        ext = {"audio/ogg": ".ogg", "audio/mpeg": ".mp3", "application/pdf": ".pdf"}.get(msg.mime_type.split(";")[0], "")
        p = d / f"{media_id}{ext}"
        p.write_bytes(r.content)
        p.chmod(0o600)
        return str(p)
