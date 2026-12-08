"""Core: the shared business layer (database, permissions, store, search,
tasks, reminders, settings, memory).

Used by both the agent service and the MCP server, so every surface applies
the same permission and business rules. The core holds no secrets: no AI
client, no approval signing key and no bridge token - the agent service adds
those on top (see service.AgentService).
"""

from __future__ import annotations

import json
import time

from .audit import Audit
from .calendar_events import Calendar
from .config import Config
from .db import Database
from .design import Design
from .finance import Finance
from .knowledge import Knowledge
from .leads import Leads
from .personal import Personal
from .meetings import Meetings
from .domains import Domains
from .memory import Memory
from .notify import Reminders
from .permissions import Permissions
from .projects import Projects
from .search import Search
from .settings import Settings
from .store import Store
from .tasks import Tasks
from .timeutil import tz_of

BRIDGE_STATUS_KEYS = ("connection_state", "last_connected_at", "last_disconnected_at", "history_sync_last_at",
                      "history_sync_progress", "offline_sync_completed_at", "kill_switch")


class Core:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.tz = tz_of(cfg.timezone)
        self.db = Database(cfg.db_path)
        self.db.migrate()
        self.audit = Audit(self.db)
        self.settings = Settings(self.db)
        self.perms = Permissions(self.db, self.audit, cfg.media_dir, cfg.default_chat_policy)
        self.store = Store(self.db, self.perms)
        self.search = Search(self.db, self.perms)
        self.tasks = Tasks(self.db, self.perms)
        self.domains = Domains(self.db, self.store)
        self.tasks.domains = self.domains
        self.memory = Memory(self.db)
        self.reminders = Reminders(self.db)
        self.calendar = Calendar(self.db, self.perms, self.tz, cfg.google_calendar_account)
        self.projects = Projects(self.db, self.perms, self.store, self.domains, self.tasks)
        self.design = Design(self.db, self.perms, self.store, self.projects, self.tz)
        self.knowledge = Knowledge(self.db, self.perms, self.projects)
        self.finance = Finance(self.db, self.perms, self.store, self.projects, self.domains, self.tasks, self.tz)
        self.leads = Leads(self.db, self.perms, self.store, self.domains, self.projects)
        self.personal = Personal(self.db, self.perms, self.store, self.domains, self.settings, self.tz)
        self.meetings = Meetings(self.db, self.perms, self.store, self.projects, self.design, self.tasks, self.settings,
                                 self.tz)

    def connection_status(self) -> dict:
        """Connection state as the bridge last recorded it in the database
        (the agent service overrides this with a live bridge call)."""
        st = {k: self.db.bridge_kv(k) for k in BRIDGE_STATUS_KEYS}
        st["connected"] = st.get("connection_state") == "connected"
        st["kill_switch"] = st.get("kill_switch") == "engaged"
        return st

    def killed(self) -> bool:
        return self.db.bridge_kv("kill_switch") == "engaged"

    # -- jobs for the agent service (used by the MCP server) ---------------------------------
    def enqueue_job(self, kind: str, payload: dict) -> int:
        from .timeutil import now_ts

        cur = self.db.execute("INSERT INTO jobs(kind, payload, status, created_at, updated_at) VALUES (?,?, 'pending', ?, ?)",
                              (kind, json.dumps(payload, ensure_ascii=False), now_ts(), now_ts()))
        return cur.lastrowid

    def wait_job(self, job_id: int, timeout: float = 10.0) -> dict | None:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            row = self.db.one("SELECT status, result FROM jobs WHERE id = ?", (job_id,))
            if row and row["status"] != "pending":
                return {"status": row["status"], "result": row["result"] or ""}
            time.sleep(0.3)
        return None
