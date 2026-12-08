"""SND: the owner's own studio app (projects, tasks, meetings), reached over its private agent API.

What it does - only after the owner connected it with her PIN ("חבר SND"):
  * a task the owner chooses ("📤 העבירי ל-SND") is created in SND, once (external_ref wa:<id>)
  * done in one place -> done in the other (sync every few minutes)
  * SND's open tasks for today and meetings go into the morning digest and the "SND" view,
    and a meeting gets a reminder shortly before it starts

The token is made here, kept in a 0600 file under the data dir (never in the database, never shown
in WhatsApp, never given to the AI model or the MCP server's tools). SND stores only its sha256: the
owner pastes one SQL line with the hash into SND's database once. Nothing is sent to SND on its own
except the sync of tasks the owner already sent there.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from .timeutil import local_now, now_ts, to_local

log = logging.getLogger("chief.snd")

TOKEN_RE = re.compile(r"^snda_[a-f0-9]{64}$")
SYNC_EVERY = 600  # seconds between background syncs
BACKOFF = 1800  # after a failed sync
MEETING_LEAD = 3600  # remind this long before an SND meeting
CLOSED = ("done", "dismissed", "cancelled")
PRIORITY = {"urgent": "urgent", "high": "high", "normal": "normal", "low": "low"}

# transport(method, url, headers, body) -> (status, parsed JSON or {})
Transport = Callable[[str, str, dict, bytes | None], tuple[int, Any]]


class SndError(Exception):
    def __init__(self, status: int, message: str = ""):
        super().__init__(message or f"HTTP {status}")
        self.status = status


def _urllib_transport(method: str, url: str, headers: dict, body: bytes | None) -> tuple[int, Any]:
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:  # https URL from the owner's config
            raw = r.read(2_000_000)
            return r.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read(100_000) or b"{}")
        except (ValueError, OSError):
            return e.code, {}


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def sql_quote(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


class Snd:
    def __init__(self, db, settings, tasks, tz, base_url: str, token_path: Path, transport: Transport | None = None):
        self.db = db
        self.settings = settings
        self.tasks = tasks
        self.tz = tz
        self.base_url = (base_url or "").rstrip("/")
        self.token_path = Path(token_path)
        self.transport = transport or _urllib_transport

    # -- setup -------------------------------------------------------------------------------
    @property
    def has_url(self) -> bool:
        return self.base_url.startswith("https://") or self.base_url.startswith("http://127.0.0.1") \
            or self.base_url.startswith("http://localhost")

    def _token(self) -> str:
        try:
            t = self.token_path.read_text().strip()
        except OSError:
            return ""
        return t if TOKEN_RE.match(t) else ""

    @property
    def enabled(self) -> bool:
        return bool(self.settings.get("snd_enabled")) and self.has_url and bool(self._token())

    def connect(self) -> str:
        """Makes a token if there is none (kept across reconnects) and turns the link on. Returns the hash."""
        tok = self._token()
        if not tok:
            tok = "snda_" + secrets.token_hex(32)
            self.token_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd = os.open(self.token_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(tok)
        self.settings.set("snd_enabled", True)
        self.settings.set("snd_connected_at", now_ts())
        return token_hash(tok)

    def disconnect(self) -> str:
        """Turns the link off and deletes the token. Returns its hash (for the revoke line), or ""."""
        tok = self._token()
        self.settings.set("snd_enabled", False)
        try:
            self.token_path.unlink()
        except OSError:
            pass
        self.db.kv_set("snd_today", None)
        return token_hash(tok) if tok else ""

    def insert_sql(self, h: str, email: str = "") -> str:
        who = sql_quote(email.lower()) if email else "'המייל-שלך-ב-SND'"
        return ("insert into private_agent_tokens (studio_id, user_id, token_hash) "
                "select m.studio_id, u.id, " + sql_quote(h) + " from users u join studio_memberships m "
                "on m.user_id = u.id where u.email = " + who + " and m.role = 'owner';")

    @staticmethod
    def revoke_sql(h: str) -> str:
        return ("update private_agent_tokens set revoked_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') "
                "where token_hash = " + sql_quote(h) + ";")

    # -- API ---------------------------------------------------------------------------------
    def _call(self, method: str, path: str, body: dict | None = None) -> Any:
        tok = self._token()
        if not (self.has_url and tok):
            raise SndError(0, "not configured")
        headers = {"Authorization": f"Bearer {tok}", "Accept": "application/json", "User-Agent": "chief-agent"}
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode()
            headers["Content-Type"] = "application/json"
        try:
            status, payload = self.transport(method, self.base_url + path, headers, data)
        except (OSError, ValueError) as e:
            raise SndError(0, type(e).__name__) from None
        if status >= 400 or not isinstance(payload, dict):
            raise SndError(status, (payload or {}).get("error", "") if isinstance(payload, dict) else "")
        return payload

    def projects(self) -> list[dict]:
        return list(self._call("GET", "/api/agent/projects").get("projects") or [])

    def today(self) -> dict:
        return self._call("GET", "/api/agent/today")

    def tasks_by_ids(self, ids: list[str]) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for i in range(0, len(ids), 100):
            chunk = ",".join(ids[i:i + 100])
            for t in self._call("GET", "/api/agent/tasks?ids=" + urllib.request.quote(chunk, safe=",")).get("tasks") or []:
                out[str(t.get("id"))] = t
        return out

    def set_status(self, snd_task_id: str, status: str) -> dict:
        return self._call("PATCH", "/api/agent/tasks/" + urllib.request.quote(snd_task_id, safe=""),
                          {"status": status}).get("task") or {}

    # -- tasks the owner sends ---------------------------------------------------------------
    def link_of(self, task_id: int) -> dict | None:
        r = self.db.one("SELECT * FROM snd_links WHERE task_id = ?", (task_id,))
        return dict(r) if r else None

    def push_task(self, task_id: int, project_id: str | None, scope: str) -> dict:
        """Creates the task in SND (once). Returns the link row."""
        t = self.tasks.get(task_id)
        if not t:
            raise SndError(404, "task not found")
        link = self.link_of(task_id)
        if link:
            return link
        body: dict[str, Any] = {"title": t.title[:300], "external_ref": f"wa:{t.id}",
                                "priority": PRIORITY.get(t.priority, "normal"),
                                "scope": scope if scope in ("project", "studio", "personal") else "studio"}
        if project_id:
            body["project_id"] = project_id
        if t.due_at:
            body["due_on"] = to_local(t.due_at, self.tz).strftime("%Y-%m-%d")
        src = t.person_name or t.chat_name
        body["description"] = "נוצר מהעוזרת בוואטסאפ" + (f" · {src}" if src else "")
        r = self._call("POST", "/api/agent/tasks", body)
        snd = r.get("task") or {}
        if not snd.get("id"):
            raise SndError(500, "no id")
        ts = now_ts()
        self.db.execute(
            "INSERT OR REPLACE INTO snd_links(task_id, chat_jid, snd_task_id, snd_project_id, local_closed, snd_status, "
            "created_at, synced_at) VALUES (?,?,?,?,?,?,?,?)",
            (t.id, t.chat_jid or "", str(snd["id"]), project_id, 1 if t.status in CLOSED else 0,
             str(snd.get("status") or "open"), ts, ts))
        self.tasks.history(t.id, "owner", "snd", None, str(snd["id"]))
        return self.link_of(t.id) or {}

    def sync_links(self) -> dict:
        """Done in one place -> done in the other. The side that changed since the last sync wins;
        if both changed, a local close wins (the owner just did it here)."""
        out = {"pushed": 0, "pulled": 0}
        links = [dict(r) for r in self.db.query("SELECT * FROM snd_links ORDER BY task_id")]
        if not links:
            return out
        remote = self.tasks_by_ids([l["snd_task_id"] for l in links])
        for l in links:
            t = self.db.one("SELECT id, status FROM tasks WHERE id = ?", (l["task_id"],))
            r = remote.get(l["snd_task_id"])
            if not t or not r:
                continue  # gone here, or deleted / not visible in SND: leave both alone
            local_closed = t["status"] in CLOSED
            snd_status = str(r.get("status") or "open")
            if local_closed != bool(l["local_closed"]):
                want = "done" if local_closed else "open"
                if (snd_status == "done") != local_closed:
                    snd_status = str(self.set_status(l["snd_task_id"], want).get("status") or want)
                    out["pushed"] += 1
            elif snd_status != l["snd_status"]:
                if snd_status == "done" and not local_closed:
                    self.tasks.set_status(t["id"], "done", actor="snd")
                    local_closed = True
                    out["pulled"] += 1
                elif snd_status != "done" and l["snd_status"] == "done" and t["status"] == "done":
                    self.tasks.set_status(t["id"], "open", actor="snd")
                    local_closed = False
                    out["pulled"] += 1
            self.db.execute("UPDATE snd_links SET local_closed = ?, snd_status = ?, synced_at = ? WHERE task_id = ?",
                            (1 if local_closed else 0, snd_status, now_ts(), t["id"]))
        return out

    # -- today ------------------------------------------------------------------------------
    def today_cached(self, max_age: int = 900) -> dict | None:
        """Today's SND tasks and meetings: the cached copy if fresh and of today, else a new fetch.
        None when SND is not connected or not reachable."""
        if not self.enabled:
            return None
        c = self.db.kv_get("snd_today")
        day = local_now(self.tz).strftime("%Y-%m-%d")
        if isinstance(c, dict) and c.get("date") == day and now_ts() - int(c.get("_at", 0)) < max_age:
            return c
        try:
            c = self.today()
        except SndError as e:
            log.warning("SND today failed: %s", e)
            return None
        c["_at"] = now_ts()
        self.db.kv_set("snd_today", c)
        return c

    def meeting_reminders(self, notifier, today: dict) -> int:
        n = 0
        now = now_ts()
        for m in today.get("meetings") or []:
            start = meeting_ts(m)
            if start is None or not now < start <= now + MEETING_LEAD:
                continue
            mins = max(1, (start - now) // 60)
            where = " · ".join(x for x in (m.get("project_name"), m.get("location")) if x)
            text = (f"📅 *בעוד {mins} דק':* {m.get('title', '')}" + (f"\n📍 {where}" if where else "")
                    + f"\n🕒 {to_local(start, self.tz).strftime('%H:%M')} · מ-SND")
            if notifier.add("snd_meeting", text, f"snd:meeting:{m.get('id')}:{m['starts_at']}", level="high"):
                n += 1
        return n

    def tick(self, notifier) -> dict:
        """Background sync, at most every SYNC_EVERY seconds (BACKOFF after a failure)."""
        if not self.enabled:
            return {}
        now = now_ts()
        if now < int(self.db.kv_get("snd_next_sync", 0) or 0):
            return {}
        out: dict = {}
        try:
            out = self.sync_links()
            today = self.today()
            today["_at"] = now
            self.db.kv_set("snd_today", today)
            out["meetings"] = self.meeting_reminders(notifier, today)
            self.db.kv_set("snd_last_ok", now)
            self.db.kv_set("snd_error", "")
            self.db.kv_set("snd_next_sync", now + SYNC_EVERY)
        except SndError as e:
            log.warning("SND sync failed: %s", e)
            self.db.kv_set("snd_error", f"{e.status}")
            self.db.kv_set("snd_next_sync", now + BACKOFF)
        return out


def day_lines(today: dict, tz, limit: int = 6) -> list[str]:
    """Short lines for the digest and the SND view: overdue and today's SND tasks, then meetings."""
    lines = []
    for t in (today.get("tasks") or [])[:limit]:
        mark = "⚠️ " if t.get("overdue") else "• "
        proj = f" ({t['project_name']})" if t.get("project_name") else ""
        lines.append(f"{mark}{t.get('title', '')}{proj}")
    for m in (today.get("meetings") or [])[:limit]:
        start = meeting_ts(m)
        if start is None:
            continue
        proj = f" ({m['project_name']})" if m.get("project_name") else ""
        lines.append(f"📅 {to_local(start, tz).strftime('%H:%M')} {m.get('title', '')}{proj}")
    return lines


def meeting_ts(m: dict) -> int | None:
    try:
        return int(datetime.fromisoformat(str(m["starts_at"])).timestamp())
    except (KeyError, ValueError):
        return None
