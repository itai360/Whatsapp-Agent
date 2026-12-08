"""Runtime preferences the owner changes from WhatsApp (or the CLI).

Stored in the `settings` table so they survive restarts. Security-relevant
settings (AI consent, PIN) are changed only through explicit commands and are
audited.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from typing import Any

from .db import Database
from .timeutil import now_ts, parse_hhmm

DEFAULTS: dict[str, Any] = {
    "digest_enabled": True,
    "digest_time": "08:00",
    "digest_days": [0, 1, 2, 3, 4, 5, 6],  # 0 = Sunday
    "weekly_enabled": True,
    "weekly_day": 0,  # Sunday
    "weekly_time": "08:00",
    "short_mode": False,
    "notifications_enabled": True,
    "quiet_start": "22:00",
    "quiet_end": "07:30",
    "max_notifications_per_day": 6,
    "notify_waiting_hours": 4,  # nudge when someone has waited this long
    "waiting_others_days": 3,  # nudge when the owner has waited this many days for someone (no promised date)
    "retention_days": 0,  # 0 = keep everything
    "ai_consent": False,  # no data goes to an external AI provider until True
    "ai_consent_at": 0,
    "review_enabled": True,  # the Thursday business review
    "review_day": 4,  # Thursday (0 = Sunday)
    "review_time": "16:00",
    "meeting_prep_enabled": True,  # a prep page the evening before a project meeting, a nudge for a summary after
    "meeting_prep_time": "20:00",
    "personal_evening_time": "20:00",  # the evening-before reminder for kindergarten, birthdays and appointments
    "snd_enabled": False,  # the link to the owner's SND app (chief/snd.py), turned on with the PIN
    "snd_connected_at": 0,
    "pin_hash": "",
    "language": "he",
}

PUBLIC_KEYS = [k for k in DEFAULTS if k not in ("pin_hash",)]


class Settings:
    def __init__(self, db: Database):
        self.db = db

    def get(self, key: str) -> Any:
        row = self.db.one("SELECT value FROM settings WHERE key = ?", (key,))
        if row is None:
            return DEFAULTS.get(key)
        try:
            return json.loads(row[0])
        except ValueError:
            return row[0]

    def set(self, key: str, value: Any, by: str = "owner") -> None:
        if key not in DEFAULTS:
            raise KeyError(key)
        _validate(key, value)
        self.db.execute(
            "INSERT INTO settings(key, value, updated_at, updated_by) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at, "
            "updated_by = excluded.updated_by",
            (key, json.dumps(value, ensure_ascii=False), now_ts(), by),
        )

    def all_public(self) -> dict[str, Any]:
        return {k: self.get(k) for k in PUBLIC_KEYS}

    # -- PIN (scrypt) -------------------------------------------------------------
    def set_pin(self, pin: str) -> None:
        if not pin.isdigit() or not 4 <= len(pin) <= 12:
            raise ValueError("PIN must be 4-12 digits")
        salt = os.urandom(16)
        h = hashlib.scrypt(pin.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
        self.set("pin_hash", salt.hex() + ":" + h.hex(), by="cli")

    def has_pin(self) -> bool:
        return bool(self.get("pin_hash"))

    def check_pin(self, pin: str) -> bool:
        stored = self.get("pin_hash") or ""
        if ":" not in stored or not pin.isdigit():
            return False
        salt_hex, h_hex = stored.split(":", 1)
        h = hashlib.scrypt(pin.encode(), salt=bytes.fromhex(salt_hex), n=2**14, r=8, p=1, dklen=32)
        return hmac.compare_digest(h.hex(), h_hex)


def _validate(key: str, value: Any) -> None:
    if key in ("digest_time", "weekly_time", "quiet_start", "quiet_end", "meeting_prep_time", "review_time",
               "personal_evening_time"):
        parse_hhmm(str(value))
    elif key == "digest_days":
        if not isinstance(value, list) or not all(isinstance(d, int) and 0 <= d <= 6 for d in value):
            raise ValueError("digest_days must be a list of 0-6")
    elif key in ("weekly_day", "review_day"):
        if not isinstance(value, int) or not 0 <= value <= 6:
            raise ValueError("weekly_day must be 0-6")
    elif key in ("max_notifications_per_day", "notify_waiting_hours", "waiting_others_days"):
        if not isinstance(value, int) or not 0 <= value <= 100:
            raise ValueError(f"{key} must be 0-100")
    elif key == "retention_days":
        if value not in (0, 30, 60, 90):
            raise ValueError("retention_days must be 0 (all), 30, 60 or 90")
    elif key in ("digest_enabled", "weekly_enabled", "short_mode", "notifications_enabled", "ai_consent",
                 "snd_enabled", "meeting_prep_enabled", "review_enabled"):
        if not isinstance(value, bool):
            raise ValueError(f"{key} must be boolean")
