"""Secure send approvals.

A message to anyone other than the owner is sent only after the owner typed
"אשר שליחה <code>" in the assistant chat:

  * the code is random (secrets), single-use, valid for 10 minutes, and only
    its hash is stored
  * it is bound to the exact recipient and the exact text (and optional media)
  * 3 wrong codes cancel the draft; editing a draft supersedes the old code
  * the approval is enforced by the Go bridge too: the agent signs
    (id, recipient, sha256(text), media, expiry) with APPROVAL_SIGNING_KEY and
    the bridge refuses /api/send kind=approved without a valid signature, so
    neither the AI model nor the MCP server (which has no key) can send
  * the AI model never sees the code - drafts it creates come back to it as
    "pending", and the approval card is rendered by code, not by the model
  * the result is reported faithfully: sent / failed / unknown
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import secrets
from dataclasses import dataclass

from .audit import Audit
from .db import Database
from .permissions import Permissions
from .timeutil import now_ts

log = logging.getLogger("chief.approvals")

CODE_DIGITS = 6
TTL_SECONDS = 600
MAX_WRONG = 3


def decode_key(raw: str) -> bytes | None:
    if not raw:
        return None
    for fn in (base64.b64decode, base64.urlsafe_b64decode):
        try:
            pad = raw + "=" * (-len(raw) % 4)
            k = fn(pad)
            if len(k) == 32:
                return k
        except Exception:
            continue
    raise ValueError("APPROVAL_SIGNING_KEY must be 32 random bytes, base64 encoded")


def approval_payload(approval_id: str, recipient: str, text: str, media_chat: str, media_msg: str, expires: int) -> str:
    media = f"{media_chat}/{media_msg}" if media_chat and media_msg else "-"
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return f"v1|{approval_id}|{recipient}|{digest}|{media}|{expires}"


def sign(key: bytes, approval_id: str, recipient: str, text: str, media_chat: str, media_msg: str, expires: int) -> str:
    """Must match signApproval() in whatsapp-bridge/approval.go."""
    payload = approval_payload(approval_id, recipient, text, media_chat, media_msg, expires)
    return hmac.new(key, payload.encode("utf-8"), hashlib.sha256).hexdigest()


def _hash_code(approval_id: str, code: str) -> str:
    return hashlib.sha256(f"{approval_id}:{code}".encode()).hexdigest()


@dataclass
class Draft:
    id: str
    recipient_jid: str
    recipient_name: str
    text: str
    media_chat_jid: str
    media_message_id: str
    task_id: int | None
    origin: str
    status: str
    created_at: int
    expires_at: int
    message_id: str
    error: str


@dataclass
class Outcome:
    ok: bool
    status: str  # sent | failed | unknown | wrong_code | expired | no_draft | locked | rejected
    draft: Draft | None = None
    message: str = ""


def _row(r) -> Draft:
    return Draft(r["id"], r["recipient_jid"], r["recipient_name"] or "", r["text"], r["media_chat_jid"] or "",
                 r["media_message_id"] or "", r["task_id"], r["origin"], r["status"], r["created_at"], r["expires_at"],
                 r["message_id"] or "", r["error"] or "")


class Approvals:
    def __init__(self, db: Database, perms: Permissions, audit: Audit, key_b64: str = "", provider=None):
        self.db = db
        self.perms = perms
        self.audit = audit
        self.key = decode_key(key_b64) if key_b64 else None
        self.provider = provider  # WhatsAppDataProvider; None in the MCP process

    # -- drafts --------------------------------------------------------------------
    def create(self, recipient_jid: str, text: str, recipient_name: str = "", *, origin: str = "owner",
               task_id: int | None = None, media_chat_jid: str = "", media_message_id: str = "",
               supersede: str | None = None) -> tuple[Draft, str]:
        """Create a pending draft. Returns (draft, code). The code must only
        ever be shown to the owner (never returned to the AI model)."""
        text = (text or "").strip()
        if not text and not media_message_id:
            raise ValueError("empty message")
        if len(text) > 4000:
            raise ValueError("message too long")
        if recipient_jid.endswith("@broadcast") or recipient_jid.endswith("@newsletter") or "@" not in recipient_jid:
            raise ValueError("invalid recipient")
        ts = now_ts()
        # one live draft at a time keeps "אשר" unambiguous
        self.db.execute(
            "UPDATE approvals SET status = 'superseded', decided_at = ?, superseded_by = ? WHERE status = 'pending'",
            (ts, "new"),
        )
        aid = secrets.token_hex(12)
        code = "".join(secrets.choice("0123456789") for _ in range(CODE_DIGITS))
        self.db.execute(
            """INSERT INTO approvals(id, code_hash, recipient_jid, recipient_name, text, media_chat_jid, media_message_id,
                   task_id, origin, status, created_at, expires_at) VALUES (?,?,?,?,?,?,?,?,?, 'pending', ?, ?)""",
            (aid, _hash_code(aid, code), recipient_jid, recipient_name, text, media_chat_jid, media_message_id,
             task_id, origin, ts, ts + TTL_SECONDS),
        )
        if supersede:
            self.db.execute("UPDATE approvals SET superseded_by = ? WHERE id = ?", (aid, supersede))
        self.audit.log(origin, "approval.create", recipient_jid, {"id": aid, "len": len(text)})
        return self.get(aid), code  # type: ignore[return-value]

    def get(self, aid: str) -> Draft | None:
        r = self.db.one("SELECT * FROM approvals WHERE id = ?", (aid,))
        return _row(r) if r else None

    def pending(self) -> Draft | None:
        self.expire()
        r = self.db.one("SELECT * FROM approvals WHERE status = 'pending' ORDER BY created_at DESC LIMIT 1")
        return _row(r) if r else None

    def expire(self) -> int:
        return self.db.execute(
            "UPDATE approvals SET status = 'expired', decided_at = ? WHERE status = 'pending' AND expires_at <= ?",
            (now_ts(), now_ts()),
        ).rowcount

    def cancel(self, aid: str | None = None, actor: str = "owner") -> Draft | None:
        d = self.get(aid) if aid else self.pending()
        if not d or d.status != "pending":
            return None
        self.db.execute("UPDATE approvals SET status = 'cancelled', decided_at = ? WHERE id = ?", (now_ts(), d.id))
        self.audit.log(actor, "approval.cancel", d.recipient_jid, {"id": d.id})
        return self.get(d.id)

    def edit(self, new_text: str, actor: str = "owner") -> tuple[Draft, str] | None:
        d = self.pending()
        if not d:
            return None
        return self.create(d.recipient_jid, new_text, d.recipient_name, origin=actor, task_id=d.task_id,
                           media_chat_jid=d.media_chat_jid, media_message_id=d.media_message_id, supersede=d.id)

    # -- approve & send --------------------------------------------------------------
    def approve(self, code: str, actor: str = "owner") -> Outcome:
        """Called only by the router for an owner message matching the approval
        pattern - never reachable from the AI model's tools."""
        self.expire()
        d = self.pending()
        if not d:
            last = self.db.one("SELECT * FROM approvals ORDER BY created_at DESC LIMIT 1")
            if last and last["status"] == "expired":
                return Outcome(False, "expired", _row(last))
            return Outcome(False, "no_draft")
        if not hmac.compare_digest(_hash_code(d.id, code.strip()), self.db.scalar(
                "SELECT code_hash FROM approvals WHERE id = ?", (d.id,), "")):
            n = self.db.execute("UPDATE approvals SET wrong_attempts = wrong_attempts + 1 WHERE id = ? RETURNING wrong_attempts",
                                (d.id,)).fetchone()[0]
            self.audit.log(actor, "approval.wrong_code", d.recipient_jid, {"id": d.id, "attempt": n}, ok=False)
            if n >= MAX_WRONG:
                self.db.execute("UPDATE approvals SET status = 'cancelled', decided_at = ?, error = 'too many wrong codes' "
                                "WHERE id = ?", (now_ts(), d.id))
                return Outcome(False, "locked", d)
            return Outcome(False, "wrong_code", d)
        # Atomically claim the draft so a duplicate "אשר" can never double-send.
        claimed = self.db.execute(
            "UPDATE approvals SET status = 'sending', decided_at = ? WHERE id = ? AND status = 'pending'",
            (now_ts(), d.id),
        ).rowcount
        if not claimed:
            return Outcome(False, "no_draft")
        if not self.perms.can_send(d.recipient_jid):
            self._finish(d.id, "failed", error="chat is not set to read_send")
            self.audit.log(actor, "approval.rejected_policy", d.recipient_jid, {"id": d.id}, ok=False)
            return Outcome(False, "rejected", self.get(d.id), "הצ'אט לא מוגדר ל'קריאה ושליחה'")
        if self.key is None or self.provider is None:
            self._finish(d.id, "failed", error="no signing key / provider")
            return Outcome(False, "failed", self.get(d.id), "שליחה לא מוגדרת (חסר מפתח אישור)")
        sig = sign(self.key, d.id, d.recipient_jid, d.text, d.media_chat_jid, d.media_message_id, d.expires_at)
        try:
            res = self.provider.send_approved(d.recipient_jid, d.text, approval={
                "id": d.id, "expires_at": d.expires_at, "signature": sig,
            }, media=({"chat_jid": d.media_chat_jid, "message_id": d.media_message_id} if d.media_message_id else None))
        except Exception as e:  # network error: we cannot know if it left the bridge
            log.exception("send failed")
            res = {"status": "unknown", "message": str(e)}
        status = res.get("status") or ("sent" if res.get("success") else "failed")
        if status not in ("sent", "failed", "unknown"):
            status = "failed"
        self._finish(d.id, status, message_id=res.get("message_id", ""), error="" if status == "sent" else res.get("message", ""))
        self.audit.log(actor, f"approval.{status}", d.recipient_jid, {"id": d.id, "message_id": res.get("message_id", "")},
                       ok=status == "sent")
        return Outcome(status == "sent", status, self.get(d.id), res.get("message", ""))

    def _finish(self, aid: str, status: str, message_id: str = "", error: str = "") -> None:
        self.db.execute("UPDATE approvals SET status = ?, message_id = ?, error = ? WHERE id = ?",
                        (status, message_id, error[:300], aid))
