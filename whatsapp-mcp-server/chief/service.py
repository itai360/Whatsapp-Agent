"""AgentService: wires the components together and runs 24/7.

Loop (single process, two threads):
  * inbound thread: polls the assistant channel (~1s), routes each owner
    message, sends the replies
  * tick thread (~30s): incremental indexing, follow-up extraction, media
    processing, bridge events (edits / deletions), MCP jobs, scheduler
A lock serialises routing and scheduled sends so state never interleaves.
"""

from __future__ import annotations

import json
import logging
import signal
import threading
import time
from pathlib import Path

from .agent import Agent
from .approvals import Approvals
from .channels import make_channel
from .channels.base import AssistantChannel, Inbound, Outbound, SendResult
from .config import Config
from .conversation import Conversation, MenuItem
from .core import Core
from .extraction import Extractor
from .llm import LLMGate, LLMProvider
from .media import MediaProcessor, Transcriber
from .notify import Notifier
from .providers import WhatsAppDataProvider, make_provider
from .router import CHUNK, Reply, Result, Router
from .scheduler import Scheduler
from .snd import Snd
from .timeutil import fmt_when, now_ts

log = logging.getLogger("chief.service")


class AgentService(Core):
    def __init__(self, cfg: Config, provider: WhatsAppDataProvider | None = None,
                 channel: AssistantChannel | None = None, llm_provider: LLMProvider | None = None,
                 transcriber: Transcriber | None = None):
        cfg.media_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        super().__init__(cfg)
        self.extractor = Extractor(self.db, self.store, self.tasks, self.perms, self.tz)
        self.extractor.calendar = self.calendar
        self.extractor.analyzers = [self.design, self.knowledge, self.finance, self.leads, self.personal]
        self.conv = Conversation(self.db)
        self.notifier = Notifier(self.db, self.settings, self.tasks, self.tz)
        self.notifier.calendar = self.calendar
        self.projects.notifier = self.notifier
        self.design.notifier = self.notifier
        self.meetings.notifier = self.notifier
        self.finance.notifier = self.notifier
        self.leads.notifier = self.notifier
        self.personal.notifier = self.notifier
        self.notifier.armed_since()  # first start: history is not "new"
        self.provider = provider or make_provider(cfg, self.db)
        self.channel = channel or make_channel(cfg, self.db, self.provider)
        self.approvals = Approvals(self.db, self.perms, self.audit, cfg.approval_key, self.provider)
        self.llm = LLMGate(self.db, self.settings, cfg, self.tz, llm_provider)
        self.transcriber = transcriber or Transcriber(cfg.whisper_model, cfg.whisper_device, cfg.whisper_compute_type,
                                                      enabled=cfg.transcription == "local")
        self.media = MediaProcessor(self.db, self.perms, self.search, self.provider, self.transcriber, cfg.media_dir,
                                    cfg.ocr)
        self.agent = Agent(self)
        self.router = Router(self)
        self.scheduler = Scheduler(self)
        self.snd = Snd(self.db, self.settings, self.tasks, self.tz, cfg.snd_url,
                       Path(cfg.snd_token_file) if cfg.snd_token_file else cfg.data_dir / "private" / "snd_agent_token")
        self.perms.on_change = self._on_policy_change
        if cfg.assistant_phone:
            # the chat with the agent's own number is the agent itself: never stored or analysed
            jid = f"{cfg.assistant_phone}@s.whatsapp.net"
            if self.perms.get(jid) != "never_store":
                self.perms.set(jid, "never_store", actor="system")
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._status_cache: tuple[float, dict] = (0.0, {})

    # -- status --------------------------------------------------------------------------------
    def connection_status(self) -> dict:
        ts, st = self._status_cache
        if time.time() - ts < 15 and st:
            return st
        st = self.provider.status()
        self._status_cache = (time.time(), st)
        return st

    def killed(self) -> bool:
        return self.db.bridge_kv("kill_switch") == "engaged" or bool(self.connection_status().get("kill_switch"))

    def engage_kill(self, reason: str, logout: bool = False) -> None:
        for d in [self.approvals.pending()]:
            if d:
                self.approvals.cancel(d.id, actor="kill_switch")
        try:
            self.provider.kill(logout=logout, reason=reason)
        except Exception:
            log.exception("bridge kill call failed")
        self.db.execute("INSERT INTO bridge_kv(key, value, updated_at) VALUES ('kill_switch','engaged',?) "
                        "ON CONFLICT(key) DO UPDATE SET value='engaged', updated_at=excluded.updated_at", (now_ts(),))
        self._status_cache = (0.0, {})
        self.audit.log("owner", "kill_switch.engaged", "", {"reason": reason, "logout": logout})

    # -- inbound -------------------------------------------------------------------------------
    def handle(self, inb: Inbound) -> list[SendResult]:
        with self._lock:
            res: Result = self.router.handle(inb)
            sent = self.deliver(res.replies)
            for fn in res.after:
                try:
                    fn()
                except Exception:
                    log.exception("post-send action failed")
            return sent

    def deliver(self, replies: list[Reply], notification: bool = False) -> list[SendResult]:
        out: list[SendResult] = []
        st = None
        for r in replies:
            text = r.text
            if len(text) > CHUNK:
                st = st or self.conv.load()
                parts = _chunk(text, CHUNK)
                text = parts[0] + "\n\n✂️ להמשך כתבי *תמשיך*"
                st.continuation = parts[1:]
                self.conv.save(st)
            menu = None
            if r.items:
                menu = self.conv.create_menu(r.kind, text.split("\n", 1)[0][:60], r.items, {"view": r.view or {}})
            ob = Outbound(text=text, menu_id=menu.id if menu else "",
                          options=[(f"m:{menu.id}:{i}", it.label[:24]) for i, it in enumerate(menu.items, 1)] if menu else [],
                          media=r.media, attachment=r.attachment, is_notification=notification)
            if self.killed() and not r.kind == "reply" and not text.startswith("🛑"):
                log.warning("kill switch engaged - not sending")
                out.append(SendResult(False, "", "rejected", "killed"))
                continue
            res = self.channel.send(ob)
            if menu and res.message_id:
                self.conv.attach_message(menu.id, res.message_id)
            if not res.ok:
                log.warning("send to owner failed: %s %s", res.status, res.error)
            self.conv.add_turn("agent", text)
            out.append(res)
        return out

    # -- scheduled sends --------------------------------------------------------------------------
    def send_digest(self, kind: str, late_minutes: int = 0) -> SendResult:
        from . import digest

        if kind == "review":
            from .business_views import review_view

            text, items = review_view(self)
        else:
            text, items = digest.daily(self) if kind == "daily" else digest.weekly(self)
        if late_minutes:
            text += f"\n_(נשלח באיחור של {late_minutes} דק' - השירות לא היה זמין בזמן)_"
        with self._lock:
            res = self.deliver([Reply(text, items, {"view": {"daily": "digest", "review": "review"}.get(kind, "weekly")},
                                      kind="digest")],
                               notification=True)
        return res[0] if res else SendResult(False, error="nothing sent")

    def send_reminder(self, r: dict) -> None:
        items = []
        text = f"⏰ *תזכורת:* {r['text']}"
        if r.get("task_id"):
            t = self.tasks.get(r["task_id"])
            if t and t.is_open:
                self.tasks.update(t.id, actor="system", snoozed_until=None)
                items = _notification_items(t)
                text += "\n\nמה לעשות? השיבי מספר:\n" + "\n".join(f"{i}. {it.label}" for i, it in enumerate(items, 1))
                with self._lock:
                    st = self.conv.load()
                    st.set_focus("task", t.id, t.title[:40], t.chat_jid)
                    self.conv.save(st)
            elif r.get("task_id"):
                return  # task closed in the meantime - stay quiet
        with self._lock:
            self.deliver([Reply(text, items, kind="reminder")], notification=True)

    def send_notification(self, n: dict) -> None:
        items = []
        text = n["text"]
        try:
            extra = json.loads(n.get("data") or "{}") if isinstance(n.get("data"), str) else (n.get("data") or {})
        except ValueError:
            extra = {}
        if extra.get("items"):
            items = [MenuItem(label, action, args) for label, action, args in extra["items"]]
            text += "\n" + "\n".join(f"{i}. {it.label}" for i, it in enumerate(items, 1))
        elif n.get("task_id"):
            t = self.tasks.get(n["task_id"])
            if t:
                items = _notification_items(t)
                text += "\n\nמה לעשות? השיבי מספר:\n" + "\n".join(f"{i}. {it.label}" for i, it in enumerate(items, 1))
                with self._lock:
                    st = self.conv.load()
                    st.set_focus("task", t.id, t.title[:40], t.chat_jid)
                    self.conv.save(st)
        with self._lock:
            res = self.deliver([Reply(text, items, kind="notification")], notification=True)
        if res and res[0].message_id:
            self.db.execute("UPDATE notifications SET message_id = ? WHERE id = ?", (res[0].message_id, n["id"]))

    # -- background work --------------------------------------------------------------------------
    def tick(self) -> dict:
        out: dict = {}
        with self._lock:
            out["events"] = self._process_events()
            out["indexed"] = self.search.index_new()
            self.extractor.own_ids = self._own_ids()
            st = self.extractor.run()
            out["extracted"] = st.created
            self.projects.suggest()
            self.projects.assign_tasks()
            try:
                out["meetings"] = self.meetings.tick()
                out["finance"] = self.finance.tick()
                out["personal"] = self.personal.tick()
            except Exception:
                log.exception("meeting / money / personal reminders failed")
            self.notifier.from_tasks(st.new_urgent or [])
            self.notifier.proactive()
            out["jobs"] = self._process_jobs()
        try:
            out["snd"] = self.snd.tick(self.notifier)
        except Exception:
            log.exception("SND sync failed")
        try:
            self.media.enqueue_new()
            out["media"] = self.media.process_pending()
        except Exception:
            log.exception("media processing failed")
        out["scheduler"] = self.scheduler.tick()
        return out

    def _own_ids(self) -> set[str]:
        ids = {self.cfg.owner_phone} if self.cfg.owner_phone else set()
        st = self.connection_status()
        for k in ("own_jid", "own_lid"):
            v = (st.get(k) or "").split("@")[0].split(":")[0].split(".")[0]
            if v.isdigit():
                ids.add(v)
        return ids

    def _process_events(self) -> int:
        """Bridge events other than assistant messages: edits / deletions
        (re-index), connection changes. Separate cursor from the channel."""
        cursor = int(self.db.kv_get("bridge_events_cursor", -1))  # 0 is a valid cursor
        if cursor < 0:
            cursor = int(self.db.scalar("SELECT MAX(seq) FROM events", (), 0) or 0)
            self.db.kv_set("bridge_events_cursor", cursor)
            return 0
        rows = self.db.query("SELECT seq, kind, chat_jid, ref_id, payload FROM events WHERE seq > ? AND kind != 'assistant_message' "
                             "ORDER BY seq LIMIT 500", (cursor,))
        for r in rows:
            cursor = r["seq"]
            if r["kind"] == "message_changed" and r["ref_id"]:
                self.search.reindex_message(r["ref_id"], r["chat_jid"])
            elif r["kind"] == "connection":
                self._status_cache = (0.0, {})
        if rows:
            self.db.kv_set("bridge_events_cursor", cursor)
        return len(rows)

    def _process_jobs(self) -> int:
        """Jobs queued by the MCP server, which has no approval key and no
        channel: drafts become approval cards in the owner's chat."""
        rows = self.db.query("SELECT * FROM jobs WHERE status = 'pending' ORDER BY id LIMIT 10")
        for j in rows:
            payload = json.loads(j["payload"] or "{}")
            ok, result = False, ""
            try:
                if j["kind"] == "draft":
                    from . import views

                    if not self.perms.can_send(payload["recipient_jid"]):
                        result = "chat not set to read_send"
                    else:
                        d, code = self.approvals.create(payload["recipient_jid"], payload["text"],
                                                        payload.get("recipient_name", ""), origin="mcp")
                        res = self.deliver([Reply("🔌 טיוטה שהוכנה דרך MCP:\n\n" + views.draft_card(d, code), kind="draft")])
                        ok = bool(res and res[0].ok)
                        result = d.id
                elif j["kind"] == "download":
                    path = self.media.local_file(payload["message_id"], payload["chat_jid"])
                    ok, result = bool(path), path
                elif j["kind"] == "group_members":
                    jid = payload["chat_jid"]
                    if jid.endswith("@g.us") and self.perms.is_readable(jid):
                        res = self.provider.group_members(jid)
                        ok = bool(res.get("success", True)) and "members" in res
                        result = json.dumps(res.get("members", []) if ok else res.get("message", "failed"),
                                            ensure_ascii=False)
                    else:
                        result = "not permitted"
                elif j["kind"] == "forward_media":
                    m = self.store.message(payload["message_id"], payload["chat_jid"])
                    if m and m.media_type:
                        res = self.deliver([Reply(f"📎 {m.filename or m.media_type} (לבקשת MCP)", media=payload, kind="file")])
                        ok = bool(res and res[0].ok)
                else:
                    result = "unknown job"
            except Exception as e:
                log.exception("job failed")
                result = str(e)
            self.db.execute("UPDATE jobs SET status = ?, result = ?, payload = NULL, updated_at = ? WHERE id = ?",
                            ("done" if ok else "failed", str(result)[:20000], now_ts(), j["id"]))
        return len(rows)

    def _on_policy_change(self, jid: str, old: str, new: str) -> None:
        try:
            self.provider.reload_policies()
        except Exception:
            log.warning("bridge policy reload failed (it polls every 5s anyway)")
        if new in ("read_only", "read_send") and old not in ("read_only", "read_send"):
            self.search.reindex_chat(jid)

    # -- run ------------------------------------------------------------------------------------
    def poll_once(self) -> int:
        if self.db.one("SELECT 1 FROM jobs WHERE status = 'pending' LIMIT 1"):
            with self._lock:  # MCP clients wait for these, so don't leave them for the next tick
                self._process_jobs()
        msgs = self.channel.poll()
        for m in msgs:
            try:
                self.handle(m)
            except Exception:
                log.exception("failed to handle inbound message")
        if msgs and hasattr(self.channel, "deliver_deferred"):
            for text in self.channel.deliver_deferred():
                self.deliver([Reply("📬 הודעה שחיכתה לך:\n" + text)])
        return len(msgs)

    def run_forever(self) -> None:
        self.channel.start()
        self.audit.log("system", "service.start", "", {"channel": self.channel.name, "provider": self.provider.name})
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                signal.signal(sig, lambda *_: self._stop.set())
            except ValueError:
                pass
        t = threading.Thread(target=self._tick_loop, name="tick", daemon=True)
        t.start()
        log.info("agent running (channel=%s provider=%s)", self.channel.name, self.provider.name)
        while not self._stop.is_set():
            try:
                self.poll_once()
            except Exception:
                log.exception("poll failed")
            self._stop.wait(self.cfg.poll_interval_sec)
        log.info("shutting down")
        self.channel.stop()
        t.join(timeout=20)
        self.audit.log("system", "service.stop")
        self.db.close()

    def _tick_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
                self.db.kv_set("last_tick_at", now_ts())
            except Exception:
                log.exception("tick failed")
            self._stop.wait(self.cfg.tick_interval_sec)

    def stop(self) -> None:
        self._stop.set()

    def healthy(self) -> bool:
        last = int(self.db.kv_get("last_tick_at", 0) or 0)
        return now_ts() - last < max(300, int(self.cfg.tick_interval_sec * 5))


def _notification_items(t) -> list[MenuItem]:
    items = [MenuItem("✅ טופל", "task_done", {"task_id": t.id}, ver=t.updated_at),
             MenuItem("⏰ תזכירי לי מחר", "task_remind", {"task_id": t.id, "when": "מחר ב-9"}),
             MenuItem("⏰ תזכירי בעוד שעה", "task_remind", {"task_id": t.id, "when": "בעוד שעה"})]
    if t.chat_jid and t.kind == "client_wait":
        items += [MenuItem("📝 הכיני תזכורת לשליחה", "task_followup", {"task_id": t.id}),
                  MenuItem("💬 הציגי את השיחה", "show_chat", {"chat_jid": t.chat_jid})]
    elif t.chat_jid:
        items += [MenuItem("✍️ נסחי תשובה", "task_draft", {"task_id": t.id}),
                  MenuItem("💬 הציגי את השיחה", "show_chat", {"chat_jid": t.chat_jid})]
    items.append(MenuItem("🔕 אל תזכירי שוב", "task_dismiss", {"task_id": t.id}))
    return items


def _chunk(text: str, n: int) -> list[str]:
    parts, cur = [], ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > n and cur:
            parts.append(cur)
            cur = ""
        while len(line) > n:
            parts.append(line[:n])
            line = line[n:]
        cur = (cur + "\n" + line) if cur else line
    if cur:
        parts.append(cur)
    return parts
