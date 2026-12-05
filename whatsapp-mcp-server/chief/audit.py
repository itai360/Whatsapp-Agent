"""Append-only audit log of security-relevant actions (sends, approvals,
permission changes, consent, kill switch, deletions). Message content is
never written here - only identifiers and short descriptions."""

from __future__ import annotations

import json
import logging
from typing import Any

from .db import Database
from .timeutil import now_ts

log = logging.getLogger("chief.audit")


class Audit:
    def __init__(self, db: Database):
        self.db = db

    def log(self, actor: str, action: str, target: str = "", detail: Any = None, ok: bool = True) -> None:
        d = detail if isinstance(detail, str) or detail is None else json.dumps(detail, ensure_ascii=False)
        try:
            self.db.execute(
                "INSERT INTO audit_log(ts, actor, action, target, detail, ok) VALUES (?, ?, ?, ?, ?, ?)",
                (now_ts(), actor, action, target, d, 1 if ok else 0),
            )
        except Exception:  # auditing must never break the action itself
            log.exception("audit write failed")
        log.info("audit actor=%s action=%s target=%s ok=%s", actor, action, target, ok)

    def recent(self, limit: int = 30, action_prefix: str = "") -> list[dict]:
        rows = self.db.query(
            "SELECT ts, actor, action, target, detail, ok FROM audit_log WHERE action LIKE ? ORDER BY id DESC LIMIT ?",
            (action_prefix + "%", limit),
        )
        return [dict(r) for r in rows]
