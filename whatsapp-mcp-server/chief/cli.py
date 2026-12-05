"""`chief` command line - setup, security and maintenance only.

Daily use happens in WhatsApp. The CLI runs on the server (or inside the
container) and is the trusted path for: generating secrets, setting the PIN,
AI consent, permissions, the emergency kill switch, backup / restore and full
deletion.
"""

from __future__ import annotations

import argparse
import base64
import getpass
import json
import logging
import os
import secrets
import shutil
import sqlite3
import sys
import tarfile
import time
from pathlib import Path

from .config import load_config


def _service(args, **kw):
    from .service import AgentService

    cfg = load_config(**kw)
    return AgentService(cfg)


def _db(cfg):
    from .db import Database

    db = Database(cfg.db_path)
    db.migrate()
    return db


def cmd_init(args) -> int:
    cfg = load_config()
    cfg.store_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    cfg.media_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    _db(cfg)
    print(f"database ready: {cfg.db_path}")
    if args.secrets_dir:
        d = Path(args.secrets_dir)
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
        files = {
            "bridge_api_token": secrets.token_urlsafe(36),
            "approval_signing_key": base64.b64encode(secrets.token_bytes(32)).decode(),
            "session_encryption_key": base64.b64encode(secrets.token_bytes(32)).decode(),
        }
        for name, value in files.items():
            p = d / name
            if p.exists() and not args.force:
                print(f"keeping existing {p}")
                continue
            p.write_text(value + "\n")
            p.chmod(0o600)
            print(f"wrote {p}")
        print("Back up session_encryption_key: without it the WhatsApp session cannot be decrypted (re-link with QR).")
    return 0


def cmd_serve(args) -> int:
    svc = _service(args)
    svc.run_forever()
    return 0


def cmd_chat(args) -> int:
    """Talk to the agent from the terminal (console channel)."""
    from .channels.base import Inbound
    from .channels.console import ConsoleChannel

    cfg = load_config(assistant_channel="console")
    from .service import AgentService

    svc = AgentService(cfg, channel=ConsoleChannel())
    svc.tick()
    print("chief console - type messages as you would in WhatsApp. /tick runs background jobs, /quit exits.")
    n = 0
    while True:
        try:
            line = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not line:
            continue
        if line in ("/quit", "/exit"):
            break
        if line == "/tick":
            print(json.dumps(svc.tick(), ensure_ascii=False, default=str))
            continue
        n += 1
        svc.handle(Inbound(id=f"console-{time.time_ns()}-{n}", text=line, ts=int(time.time()), channel="console"))
    return 0


def cmd_seed(args) -> int:
    cfg = load_config()
    if cfg.data_provider != "mock" and not args.force:
        print("refusing: seeding synthetic data is only for DATA_PROVIDER=mock (use --force for a throwaway test DB)")
        return 2
    from .synthetic import seed

    db = _db(cfg)
    print(seed(db, cfg.media_dir))
    return 0


def cmd_demo(args) -> int:
    """Fresh mock database + synthetic data + a scripted conversation."""
    import tempfile

    from .channels.base import Inbound
    from .channels.console import ConsoleChannel
    from .service import AgentService
    from .synthetic import seed

    tmp = Path(args.dir or tempfile.mkdtemp(prefix="chief-demo-"))
    os.environ.update({"DATA_DIR": str(tmp), "DATA_PROVIDER": "mock", "ASSISTANT_CHANNEL": "console"})
    os.environ.setdefault("APPROVAL_SIGNING_KEY", base64.b64encode(secrets.token_bytes(32)).decode())
    cfg = load_config()
    svc = AgentService(cfg, channel=ConsoleChannel())
    seed(svc.db, cfg.media_dir)
    svc.db.kv_set("notify_since", int(time.time()) - 3 * 86400)  # pretend the assistant has been running for days
    svc.tick()
    script = args.script or ["דשבורד", "2", "1", "סיכום", "מה נועה אמרה על הלוגו?", "שלח לנועה: היי נועה, הקבצים יגיעו היום עד 16:00"]
    for i, line in enumerate(script):
        print(f"\n>>> {line}")
        svc.handle(Inbound(id=f"demo-{i}", text=line, ts=int(time.time()), channel="console"))
    print(f"\n(demo data in {tmp})")
    return 0


def cmd_permissions(args) -> int:
    from .audit import Audit
    from .permissions import LABELS_HE, POLICIES, Permissions

    cfg = load_config()
    db = _db(cfg)
    perms = Permissions(db, Audit(db), cfg.media_dir, cfg.default_chat_policy)
    if args.action == "list":
        for r in perms.list_chats(only_new=args.new, limit=500):
            print(f"{r.policy:12} {'*' if not r.explicit else ' '} {r.jid:40} {r.name}  ({LABELS_HE[r.policy]})")
        print("* = no explicit decision (default)")
        return 0
    if args.policy not in POLICIES:
        print(f"policy must be one of {POLICIES}")
        return 2
    target = args.chat
    if "@" not in target:
        rows = perms.find_chats(target)
        if len(rows) != 1:
            print("ambiguous or unknown chat:", [f"{r.name} ({r.jid})" for r in rows])
            return 2
        target = rows[0].jid
    if args.policy == "never_store" and not args.yes:
        if input(f"never_store deletes everything stored from {target}. Type YES: ") != "YES":
            return 1
    old = perms.set(target, args.policy, actor="cli")
    print(f"{target}: {old} -> {args.policy}")
    if args.policy in ("read_only", "read_send") and old not in ("read_only", "read_send"):
        from .search import Search

        Search(db, perms).reindex_chat(target)
    _reload_bridge(cfg, db)
    return 0


def _reload_bridge(cfg, db) -> None:
    if cfg.data_provider != "bridge":
        return
    try:
        from .providers.bridge import BridgeProvider

        BridgeProvider(cfg).reload_policies()
    except Exception as e:
        print(f"(bridge reload skipped: {e}; the bridge re-reads policies within 5s)")


def cmd_consent(args) -> int:
    from .audit import Audit
    from .settings import Settings

    cfg = load_config()
    db = _db(cfg)
    s = Settings(db)
    on = args.state == "on"
    if on:
        print("Enabling the external AI provider (Anthropic Claude API).\n"
              "Relevant snippets of messages from READABLE chats only will be sent to the API to answer questions,\n"
              "summarise and draft. Hidden / never_store chats, approval codes and secrets are never sent.\n"
              f"Budget caps: ${cfg.llm_daily_budget_usd}/day, ${cfg.llm_monthly_budget_usd}/month (LLM_*_BUDGET_USD).")
        if not args.yes and input("Type YES to confirm: ") != "YES":
            return 1
    s.set("ai_consent", on, by="cli")
    if on:
        s.set("ai_consent_at", int(time.time()), by="cli")
    Audit(db).log("cli", "consent.ai_on" if on else "consent.ai_off")
    print("AI provider", "enabled" if on else "disabled")
    if on and not cfg.anthropic_api_key_present and os.environ.get("ANTHROPIC_USE_PROFILE", "").lower() != "true":
        print("note: no ANTHROPIC_API_KEY set - run `ant auth login` and set ANTHROPIC_USE_PROFILE=true, or set ANTHROPIC_API_KEY.")
    return 0


def cmd_pin(args) -> int:
    from .audit import Audit
    from .settings import Settings

    cfg = load_config()
    db = _db(cfg)
    pin = os.environ.get("CHIEF_NEW_PIN") or getpass.getpass("New PIN (4-12 digits): ")
    if not os.environ.get("CHIEF_NEW_PIN") and getpass.getpass("Repeat: ") != pin:
        print("PINs do not match")
        return 1
    Settings(db).set_pin(pin)
    Audit(db).log("cli", "auth.pin_set")
    print("PIN set. It is required in WhatsApp to widen permissions or enable the AI provider.")
    return 0


def cmd_panic(args) -> int:
    cfg = load_config()
    db = _db(cfg)
    from .audit import Audit
    from .providers import make_provider

    db.execute("UPDATE approvals SET status = 'cancelled', decided_at = ? WHERE status = 'pending'", (int(time.time()),))
    try:
        res = make_provider(cfg, db).kill(logout=args.logout, reason="cli panic")
        print("bridge:", res)
    except Exception as e:
        print(f"bridge not reachable ({e}). Creating the kill-switch file directly.")
        (cfg.store_dir / "KILL_SWITCH").write_text("cli panic\n")
    db.execute("INSERT INTO bridge_kv(key, value, updated_at) VALUES ('kill_switch','engaged',?) "
               "ON CONFLICT(key) DO UPDATE SET value='engaged'", (int(time.time()),))
    Audit(db).log("cli", "kill_switch.engaged", "", {"logout": args.logout})
    print("KILL SWITCH ENGAGED. Sends and scheduled messages are stopped. `chief resume` to undo"
          + (" (you logged out: re-link with a QR code)." if args.logout else "."))
    return 0


def cmd_resume(args) -> int:
    cfg = load_config()
    db = _db(cfg)
    from .audit import Audit
    from .providers import make_provider

    try:
        print("bridge:", make_provider(cfg, db).resume())
    except Exception as e:
        print(f"bridge not reachable: {e}")
    (cfg.store_dir / "KILL_SWITCH").unlink(missing_ok=True)
    db.execute("UPDATE bridge_kv SET value = '' WHERE key = 'kill_switch'")
    Audit(db).log("cli", "kill_switch.released")
    print("resumed")
    return 0


def cmd_status(args) -> int:
    cfg = load_config()
    db = _db(cfg)
    from .providers import make_provider

    st = make_provider(cfg, db).status()
    print(json.dumps(st, ensure_ascii=False, indent=2))
    print("last agent tick:", db.kv_get("last_tick_at"))
    return 0


def cmd_health(args) -> int:
    cfg = load_config()
    try:
        con = sqlite3.connect(f"file:{cfg.db_path}?mode=ro", uri=True, timeout=5)
        row = con.execute("SELECT value FROM kv WHERE key = 'last_tick_at'").fetchone()
        con.close()
    except sqlite3.Error as e:
        print(f"unhealthy: database not readable ({e})")
        return 1
    last = int(json.loads(row[0])) if row else 0
    if time.time() - last < 300:
        print("ok")
        return 0
    print("unhealthy: the agent service has not completed a tick in the last 5 minutes" if last
          else "unhealthy: the agent service has not run yet")
    return 1


def cmd_digest(args) -> int:
    from . import digest
    from .channels.console import ConsoleChannel
    from .service import AgentService

    cfg = load_config()
    svc = AgentService(cfg, channel=ConsoleChannel())
    svc.tick() if args.tick else None
    text, _ = digest.weekly(svc) if args.weekly else digest.daily(svc, short_mode=args.short or None)
    print(text)
    return 0


def cmd_audit(args) -> int:
    from .audit import Audit

    cfg = load_config()
    for r in reversed(Audit(_db(cfg)).recent(args.n)):
        print(time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["ts"])), r["actor"], r["action"], r["target"] or "",
              r["detail"] or "", "" if r["ok"] else "FAILED")
    return 0


def cmd_backup(args) -> int:
    """Consistent online backup: SQLite backup API + media files (+ the
    encrypted session file, which is useless without SESSION_ENCRYPTION_KEY)."""
    cfg = load_config()
    dest = Path(args.dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmpdb = dest.with_suffix(".db.tmp")
    src = sqlite3.connect(str(cfg.db_path))
    dst = sqlite3.connect(str(tmpdb))
    with dst:
        src.backup(dst)
    src.close()
    dst.close()
    with tarfile.open(dest, "w:gz") as tar:
        tar.add(tmpdb, arcname="messages.db")
        if cfg.media_dir.exists() and not args.no_media:
            tar.add(cfg.media_dir, arcname="media")
        enc = cfg.store_dir / "whatsapp.db.enc"
        if enc.exists():
            tar.add(enc, arcname="whatsapp.db.enc")
    tmpdb.unlink()
    dest.chmod(0o600)
    print(f"backup written: {dest} (contains private data - store it encrypted)")
    return 0


def cmd_restore(args) -> int:
    cfg = load_config()
    src = Path(args.src)
    if not args.yes and input(f"Restore {src} over {cfg.store_dir}? Stop the bridge and agent first. Type YES: ") != "YES":
        return 1
    import shutil
    import tempfile

    with tarfile.open(src, "r:gz") as tar:
        for m in tar.getmembers():
            if m.name.startswith("/") or ".." in Path(m.name).parts or m.issym() or m.islnk():
                print(f"refusing unsafe archive member {m.name}")
                return 2
        cfg.store_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=cfg.store_dir) as tmp:
            tar.extractall(tmp, filter="data")
            staged = Path(tmp)
            if not (staged / "messages.db").is_file():
                print("archive has no messages.db")
                return 2
            # a stale WAL from the old database would be replayed over the restored one
            for suffix in ("-wal", "-shm", "-journal"):
                Path(str(cfg.db_path) + suffix).unlink(missing_ok=True)
            os.replace(staged / "messages.db", cfg.db_path)
            if (staged / "media").is_dir():
                shutil.rmtree(cfg.media_dir, ignore_errors=True)
                shutil.move(str(staged / "media"), str(cfg.media_dir))
            if (staged / "whatsapp.db.enc").is_file():
                os.replace(staged / "whatsapp.db.enc", cfg.store_dir / "whatsapp.db.enc")
    print("restored")
    return 0


def cmd_purge(args) -> int:
    from .audit import Audit
    from .permissions import Permissions

    cfg = load_config()
    db = _db(cfg)
    perms = Permissions(db, Audit(db), cfg.media_dir, cfg.default_chat_policy)
    rows = perms.find_chats(args.chat) if "@" not in args.chat else []
    jid = args.chat if "@" in args.chat else (rows[0].jid if len(rows) == 1 else "")
    if not jid:
        print("ambiguous or unknown chat")
        return 2
    print(perms.purge_chat(jid, delete_raw=True, actor="cli"))
    return 0


def cmd_wipe(args) -> int:
    from .audit import Audit
    from .permissions import Permissions

    cfg = load_config()
    if not args.yes and input("Delete ALL stored messages, media, tasks and AI data? Type DELETE: ") != "DELETE":
        return 1
    db = _db(cfg)
    Permissions(db, Audit(db), cfg.media_dir, cfg.default_chat_policy).wipe_all()
    db.execute("VACUUM")
    print("all agent data deleted. The WhatsApp session is untouched (use `chief panic --logout` to unlink).")
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO").upper(),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(prog="chief", description="Personal WhatsApp chief-of-staff agent")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("init", help="create directories and the database; optionally generate secrets")
    s.add_argument("--secrets-dir")
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_init)
    sub.add_parser("serve", help="run the agent service").set_defaults(fn=cmd_serve)
    sub.add_parser("chat", help="talk to the agent in the terminal").set_defaults(fn=cmd_chat)
    s = sub.add_parser("seed", help="insert synthetic Hebrew demo data (mock mode)")
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_seed)
    s = sub.add_parser("demo", help="scripted demo on synthetic data")
    s.add_argument("--dir")
    s.add_argument("script", nargs="*")
    s.set_defaults(fn=cmd_demo)
    s = sub.add_parser("permissions", help="list / set chat permissions")
    s.add_argument("action", choices=["list", "set"])
    s.add_argument("chat", nargs="?")
    s.add_argument("policy", nargs="?")
    s.add_argument("--new", action="store_true")
    s.add_argument("--yes", action="store_true")
    s.set_defaults(fn=cmd_permissions)
    s = sub.add_parser("consent", help="enable/disable the external AI provider")
    s.add_argument("what", choices=["ai"])
    s.add_argument("state", choices=["on", "off"])
    s.add_argument("--yes", action="store_true")
    s.set_defaults(fn=cmd_consent)
    s = sub.add_parser("pin", help="set the owner PIN")
    s.add_argument("action", choices=["set"])
    s.set_defaults(fn=cmd_pin)
    s = sub.add_parser("panic", help="emergency: stop sending and disconnect WhatsApp")
    s.add_argument("--logout", action="store_true", help="also unlink the device and destroy the session")
    s.set_defaults(fn=cmd_panic)
    sub.add_parser("resume", help="release the kill switch").set_defaults(fn=cmd_resume)
    sub.add_parser("status", help="bridge / connection status").set_defaults(fn=cmd_status)
    sub.add_parser("health", help="exit 0 if the agent loop is alive (docker healthcheck)").set_defaults(fn=cmd_health)
    s = sub.add_parser("digest", help="print the digest")
    s.add_argument("--weekly", action="store_true")
    s.add_argument("--short", action="store_true")
    s.add_argument("--tick", action="store_true", help="run indexing/extraction first")
    s.set_defaults(fn=cmd_digest)
    s = sub.add_parser("audit", help="show the audit log")
    s.add_argument("-n", type=int, default=50)
    s.set_defaults(fn=cmd_audit)
    s = sub.add_parser("backup", help="online backup to a .tar.gz")
    s.add_argument("dest")
    s.add_argument("--no-media", action="store_true")
    s.set_defaults(fn=cmd_backup)
    s = sub.add_parser("restore", help="restore a backup (services stopped)")
    s.add_argument("src")
    s.add_argument("--yes", action="store_true")
    s.set_defaults(fn=cmd_restore)
    s = sub.add_parser("purge", help="delete everything stored from one chat")
    s.add_argument("chat")
    s.set_defaults(fn=cmd_purge)
    s = sub.add_parser("wipe-all", help="delete all stored data")
    s.add_argument("--yes", action="store_true")
    s.set_defaults(fn=cmd_wipe)
    args = p.parse_args(argv)
    return args.fn(args) or 0


if __name__ == "__main__":
    sys.exit(main())
