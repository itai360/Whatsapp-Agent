"""SND link: PIN to connect, a private token (only its hash leaves), tasks sent only when the owner
chooses, done synced both ways, today's SND items in the digest, meeting reminders.
A fake SND in memory - no network, no real app."""

from __future__ import annotations

import hashlib
import json
import os
import stat
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest

from chief import digest, timeutil
from chief.snd import SndError
from chief.timeutil import local_now, now_ts

URL = "https://snd.example.test"
PIN = "4821"


class FakeSnd:
    """The four /api/agent routes, as SND answers them."""

    def __init__(self):
        self.hashes: set[str] = set()
        self.projects = [{"id": "p1", "name": "וילה הרצליה", "address": None, "clients": ["משפחת לוי"]},
                         {"id": "p2", "name": "דירה בגבעתיים", "address": None, "clients": []}]
        self.tasks: dict[str, dict] = {}
        self.meetings: list[dict] = []
        self.calls: list[tuple] = []
        self.down = False

    def __call__(self, method, url, headers, body):
        data = json.loads(body) if body else None
        self.calls.append((method, url, data))
        if self.down:
            raise OSError("unreachable")
        tok = headers.get("Authorization", "")[len("Bearer "):]
        if hashlib.sha256(tok.encode()).hexdigest() not in self.hashes:
            return 401, {"error": "unauthorized"}
        u = urlsplit(url)
        path = u.path
        if method == "GET" and path == "/api/agent/projects":
            return 200, {"projects": self.projects}
        if method == "POST" and path == "/api/agent/tasks":
            for t in self.tasks.values():
                if data.get("external_ref") and t["external_ref"] == data["external_ref"]:
                    return 200, {"task": t, "created": False}
            tid = f"t{len(self.tasks) + 1}"
            self.tasks[tid] = {"id": tid, "title": data["title"], "status": "open", "scope": data.get("scope"),
                               "project_id": data.get("project_id"), "due_on": data.get("due_on"),
                               "priority": data.get("priority"), "external_ref": data.get("external_ref"),
                               "description": data.get("description")}
            return 200, {"task": self.tasks[tid], "created": True}
        if method == "GET" and path == "/api/agent/tasks":
            ids = (parse_qs(u.query).get("ids") or [""])[0].split(",")
            return 200, {"tasks": [self.tasks[i] for i in ids if i in self.tasks]}
        if method == "PATCH" and path.startswith("/api/agent/tasks/"):
            t = self.tasks.get(path.rsplit("/", 1)[1])
            if not t:
                return 404, {"error": "task not found"}
            t.update({k: v for k, v in data.items() if k in ("status", "due_on", "priority", "title")})
            return 200, {"task": t}
        if method == "GET" and path == "/api/agent/today":
            day = local_now(timeutil.tz_of("Asia/Jerusalem")).strftime("%Y-%m-%d")
            due = [{**t, "overdue": t["due_on"] < day, "project_name": None}
                   for t in self.tasks.values() if t["status"] != "done" and t.get("due_on") and t["due_on"] <= day]
            return 200, {"date": day, "timezone": "Asia/Jerusalem", "tasks": due, "meetings": self.meetings}
        return 404, {"error": "not found"}


@pytest.fixture
def snd(make_svc, monkeypatch):
    monkeypatch.setenv("SND_URL", URL)
    hh = make_svc(seeded=False)
    fake = FakeSnd()
    hh.svc.snd.transport = fake
    hh.svc.settings.set_pin(PIN)
    hh.fake = fake
    return hh


def _connect(h, email="owner@example.test") -> str:
    h.say(f"חבר SND {email}")
    out = h.say(PIN)
    token = h.svc.snd._token()
    h.fake.hashes.add(hashlib.sha256(token.encode()).hexdigest())
    return out


def _db_text(h) -> str:
    out = []
    for (name,) in h.svc.db.query("SELECT name FROM sqlite_master WHERE type = 'table'"):
        if name.startswith("search_fts"):
            continue
        for r in h.svc.db.query(f"SELECT * FROM {name}"):
            out.append(json.dumps([str(v) for v in tuple(r)], ensure_ascii=False))
    return "\n".join(out)


def _click(h, action):
    menu = h.svc.conv.latest_menu()
    n = next(i + 1 for i, it in enumerate(menu.items) if it.action == action)
    return h.say(str(n))


def _open_task(h, task_id):
    h.say("משימות")
    menu = h.svc.conv.latest_menu()
    n = next(i + 1 for i, it in enumerate(menu.items) if it.args.get("task_id") == task_id)
    return h.say(str(n))


def test_without_url_it_explains_the_one_setting(make_svc):
    h = make_svc(seeded=False)
    out = h.say("חבר SND")
    assert "SND_URL" in out
    assert not h.svc.snd.enabled


def test_connect_needs_pin_and_only_the_hash_leaves(snd):
    h = snd
    out = h.say("חבר SND owner@example.test")
    assert "PIN" in out and "snd.example.test" in out
    assert not h.svc.snd.enabled and not h.svc.snd._token()
    out = h.say(PIN)
    token = h.svc.snd._token()
    assert token.startswith("snda_") and len(token) == 69
    h_hex = hashlib.sha256(token.encode()).hexdigest()
    assert "insert into private_agent_tokens" in out and h_hex in out and "'owner@example.test'" in out
    # the token itself is never shown, logged or stored in the database
    assert token not in h.all_text()
    assert token[5:] not in _db_text(h)
    mode = stat.S_IMODE(os.stat(h.svc.snd.token_path).st_mode)
    assert mode == 0o600
    assert h.svc.snd.enabled
    # SND does not know the hash yet
    out = h.say("בדוק SND")
    assert "🔑" in out
    h.fake.hashes.add(h_hex)
    out = h.say("בדוק SND")
    assert "מחוברת ל-SND" in out and "2 פרויקטים" in out


def test_wrong_pin_connects_nothing(snd):
    h = snd
    h.say("חבר SND")
    h.say("0000")
    assert not h.svc.snd.enabled and not h.svc.snd._token()


def test_send_a_task_to_a_project_once(snd):
    h = snd
    _connect(h)
    due = int((local_now(h.svc.tz) + timedelta(days=2)).replace(hour=12, minute=0).timestamp())
    tid, _ = h.svc.tasks.create("לשלוח ללוי את תוכנית התאורה", kind="task", client="משפחת לוי", due_at=due,
                                priority="urgent", origin="manual", chat_name="משפחת לוי")
    out = _open_task(h, tid)
    assert "העבירי ל-SND" in out
    out = _click(h, "task_snd")
    assert "לאיזה פרויקט" in out
    assert out.index("וילה הרצליה") < out.index("דירה בגבעתיים")  # the client's project is suggested first
    assert "⭐ וילה הרצליה" in out
    out = h.say("1")
    assert "נוסף ל-SND" in out and "וילה הרצליה" in out
    [created] = h.fake.tasks.values()
    assert created["project_id"] == "p1" and created["scope"] == "project"
    assert created["priority"] == "urgent" and created["external_ref"] == f"wa:{tid}"
    assert created["due_on"] == (local_now(h.svc.tz) + timedelta(days=2)).strftime("%Y-%m-%d")
    # the card now says it is in SND and offers no second send
    out = _open_task(h, tid)
    assert "נמצא ב-SND" in out and "העבירי ל-SND" not in out
    assert h.svc.snd.push_task(tid, "p1", "project")["snd_task_id"] == created["id"]
    assert len(h.fake.tasks) == 1
    assert h.outbox() == []  # nothing went to anyone on WhatsApp


def test_nothing_reaches_snd_before_the_owner_chooses(snd):
    h = snd
    _connect(h)
    h.svc.tasks.create("משימה פרטית", origin="manual")
    h.fake.calls.clear()
    h.svc.tick()
    h.svc.db.kv_set("snd_next_sync", 0)
    h.svc.tick()
    assert all(c[0] == "GET" for c in h.fake.calls)  # sync and today only read
    assert h.fake.tasks == {}


def test_done_syncs_both_ways(snd):
    h = snd
    _connect(h)
    a, _ = h.svc.tasks.create("להזמין אריחים", origin="manual")
    b, _ = h.svc.tasks.create("לאשר מידות נגר", origin="manual")
    la = h.svc.snd.push_task(a, None, "studio")
    lb = h.svc.snd.push_task(b, "p2", "project")
    # done here -> done in SND
    h.svc.tasks.set_status(a, "done")
    h.svc.snd.sync_links()
    assert h.fake.tasks[la["snd_task_id"]]["status"] == "done"
    # done in SND -> done here (not locked: SND did it, not the owner)
    h.fake.tasks[lb["snd_task_id"]]["status"] = "done"
    h.svc.snd.sync_links()
    tb = h.svc.db.one("SELECT status, closed_by, manual_lock FROM tasks WHERE id = ?", (b,))
    assert tb["status"] == "done" and tb["closed_by"] == "snd"
    # reopened in SND -> open here again
    h.fake.tasks[lb["snd_task_id"]]["status"] = "open"
    h.svc.snd.sync_links()
    assert h.svc.tasks.get(b).status == "open"
    # nothing changed -> no writes to SND
    h.fake.calls.clear()
    h.svc.snd.sync_links()
    assert [c[0] for c in h.fake.calls] == ["GET"]


def test_snd_view_marks_done_by_number(snd):
    h = snd
    _connect(h)
    day = local_now(h.svc.tz).strftime("%Y-%m-%d")
    h.fake.tasks["t9"] = {"id": "t9", "title": "לבדוק הזמנת ספות", "status": "open", "due_on": day, "external_ref": None}
    out = h.say("SND")
    assert "SND - היום" in out and "1. לבדוק הזמנת ספות" in out
    out = h.say("1")
    assert "בוצע" in out
    assert h.fake.tasks["t9"]["status"] == "done"


def test_digest_section_and_meeting_reminder(snd):
    h = snd
    _connect(h)
    day = local_now(h.svc.tz).strftime("%Y-%m-%d")
    h.fake.tasks["t5"] = {"id": "t5", "title": "לשלם מקדמה לספק", "status": "open", "due_on": "2000-01-01",
                          "external_ref": None}
    start = datetime.fromtimestamp(now_ts() + 40 * 60, UTC)
    h.fake.meetings = [{"id": "m1", "title": "פגישה עם ספק תאורה", "starts_at": start.isoformat().replace("+00:00", "Z"),
                        "duration_minutes": 60, "location": "שואורום", "project_name": "וילה הרצליה"}]
    text, _ = digest.daily(h.svc)
    assert "מ-SND היום" in text and "⚠️ לשלם מקדמה לספק" in text and "פגישה עם ספק תאורה" in text
    h.svc.tick()
    notes = [dict(r) for r in h.svc.db.query("SELECT * FROM notifications WHERE kind = 'snd_meeting'")]
    assert len(notes) == 1 and "בעוד" in notes[0]["text"] and "שואורום" in notes[0]["text"]
    h.svc.db.kv_set("snd_next_sync", 0)
    h.svc.tick()
    assert h.svc.db.scalar("SELECT COUNT(1) FROM notifications WHERE kind = 'snd_meeting'", (), 0) == 1
    assert day  # same local day


def test_unreachable_snd_backs_off_quietly(snd):
    h = snd
    _connect(h)
    h.fake.down = True
    h.svc.db.kv_set("snd_next_sync", 0)
    h.svc.tick()  # no exception
    assert int(h.svc.db.kv_get("snd_next_sync")) > now_ts() + 600
    out = h.say("בדוק SND")
    assert "לא הצלחתי להגיע" in out
    text, _ = digest.daily(h.svc)
    assert "סיכום יומי" in text and "SND" not in text.split("סיכום יומי", 1)[1].split("\n")[0]


def test_disconnect_deletes_the_token_and_gives_the_revoke_line(snd):
    h = snd
    _connect(h)
    token = h.svc.snd._token()
    out = h.say("נתק SND")
    assert "revoked_at" in out and hashlib.sha256(token.encode()).hexdigest() in out
    assert not h.svc.snd.token_path.exists() and not h.svc.snd.enabled
    assert "עדיין לא מחובר" in h.say("SND")


def test_purge_chat_removes_its_links_and_hidden_chats_stay_out(snd):
    h = snd
    _connect(h)
    jid = "972500000099@s.whatsapp.net"
    hidden = "972500000098@s.whatsapp.net"
    h.svc.db.execute("INSERT INTO chat_policy(jid, policy, updated_at, updated_by) VALUES (?, 'read_only', ?, 'test')",
                     (jid, now_ts()))
    tid, _ = h.svc.tasks.create("לחזור לספק", origin="manual", chat_jid=jid, chat_name="ספק בדיקה")
    hid, _ = h.svc.tasks.create("סוד", origin="manual", chat_jid=hidden, chat_name="מוסתר")
    # a hidden chat's task cannot be sent: the permission filter applies here too
    with pytest.raises(SndError):
        h.svc.snd.push_task(hid, None, "studio")
    h.svc.snd.push_task(tid, None, "studio")
    assert h.svc.db.scalar("SELECT COUNT(1) FROM snd_links", (), 0) == 1
    h.svc.perms.purge_chat(jid, delete_raw=True)
    assert h.svc.db.scalar("SELECT COUNT(1) FROM snd_links", (), 0) == 0
    assert [t["title"] for t in h.fake.tasks.values()] == ["לחזור לספק"]
