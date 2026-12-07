"""SQLite access shared by the agent service, the MCP server and the CLI.

One database file (store/messages.db) is shared with the Go bridge, which owns
the chats/messages/assistant/outbox tables. This module owns the agent tables
(migrations/*.sql). WAL mode lets the bridge, the agent and the MCP server
read and write concurrently.

IMPORTANT: never create triggers on bridge tables - the bridge's SQLite build
has no FTS5, so a trigger touching an FTS table would break ingestion.
Indexing is incremental (search.Indexer) instead.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from importlib import resources
from pathlib import Path
from typing import Any, Iterator


def now_ts() -> int:
    return int(time.time())


class Database:
    def __init__(self, path: Path | str):
        self.path = str(path)
        self._local = threading.local()
        self._write_lock = threading.RLock()
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.fts_tokenizer = "trigram"

    # -- connections ----------------------------------------------------------
    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(self.path, timeout=15, isolation_level=None, check_same_thread=False)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA busy_timeout=15000")
            c.execute("PRAGMA foreign_keys=OFF")  # bridge schema uses FKs loosely
            c.execute("PRAGMA synchronous=NORMAL")
            self._local.conn = c
            if self.path != ":memory:":
                try:
                    os.chmod(self.path, 0o600)
                except OSError:
                    pass
        return c

    def close(self) -> None:
        c = getattr(self._local, "conn", None)
        if c is not None:
            c.close()
            self._local.conn = None

    def execute(self, sql: str, params: Any = ()) -> sqlite3.Cursor:
        with self._write_lock:
            return self.conn().execute(sql, params)

    def query(self, sql: str, params: Any = ()) -> list[sqlite3.Row]:
        return self.conn().execute(sql, params).fetchall()

    def one(self, sql: str, params: Any = ()) -> sqlite3.Row | None:
        return self.conn().execute(sql, params).fetchone()

    def scalar(self, sql: str, params: Any = (), default: Any = None) -> Any:
        row = self.conn().execute(sql, params).fetchone()
        return default if row is None or row[0] is None else row[0]

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self._write_lock:
            c = self.conn()
            c.execute("BEGIN IMMEDIATE")
            try:
                yield c
                c.execute("COMMIT")
            except BaseException:
                c.execute("ROLLBACK")
                raise

    # -- key/value --------------------------------------------------------------
    def kv_get(self, key: str, default: Any = None) -> Any:
        row = self.one("SELECT value FROM kv WHERE key = ?", (key,))
        if row is None:
            return default
        try:
            return json.loads(row[0])
        except (TypeError, ValueError):
            return row[0]

    def kv_set(self, key: str, value: Any) -> None:
        self.execute(
            "INSERT INTO kv(key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (key, json.dumps(value, ensure_ascii=False), now_ts()),
        )

    def bridge_kv(self, key: str) -> str:
        try:
            return self.scalar("SELECT value FROM bridge_kv WHERE key = ?", (key,), "") or ""
        except sqlite3.OperationalError:
            return ""

    # -- migrations ---------------------------------------------------------------
    def migrate(self) -> None:
        c = self.conn()
        c.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations (component TEXT NOT NULL, version INTEGER NOT NULL, "
            "applied_at INTEGER NOT NULL, PRIMARY KEY (component, version))"
        )
        self.fts_tokenizer = self._pick_tokenizer()
        files = self._migration_files()
        applied = {r[0] for r in c.execute("SELECT version FROM schema_migrations WHERE component='agent'")}
        pending = [int(f.name.split("_", 1)[0]) for f in files if int(f.name.split("_", 1)[0]) not in applied]
        if pending and applied and self.path != ":memory:":
            self._backup_before(min(pending))
        for f in files:
            version = int(f.name.split("_", 1)[0])
            if version in applied:
                continue
            sql = f.read_text(encoding="utf-8").replace("{{FTS_TOKENIZER}}", self.fts_tokenizer)
            with self.tx() as tx:
                for stmt in _split_sql(sql):
                    try:
                        tx.execute(stmt)
                    except sqlite3.OperationalError as e:
                        if "duplicate column name" in str(e):
                            continue
                        raise RuntimeError(f"migration {f.name} failed on: {stmt[:80]}... ({e})") from e
                tx.execute(
                    "INSERT INTO schema_migrations(component, version, applied_at) VALUES ('agent', ?, ?)",
                    (version, now_ts()),
                )

    def _migration_files(self) -> list:
        # only NNN_name.sql: ignores stray files such as macOS "._001_x.sql" copies
        return sorted(f for f in resources.files("chief.migrations").iterdir()
                      if re.fullmatch(r"\d{3}_[\w.-]+\.sql", f.name))

    def _backup_before(self, version: int) -> Path | None:
        """Copy an existing database before a schema migration (SQLite online
        backup, consistent while other processes write). Stays on the same
        private volume, mode 0600; `chief backup` is still the way to take a
        backup off the machine."""
        dest_dir = Path(self.path).parent / "backups"
        try:
            dest_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            dest = dest_dir / f"messages-pre-v{version:03d}-{now_ts()}.db"
            dst = sqlite3.connect(str(dest))
            try:
                self.conn().backup(dst)
            finally:
                dst.close()
            os.chmod(dest, 0o600)
            return dest
        except (OSError, sqlite3.Error) as e:
            raise RuntimeError(f"pre-migration backup failed, migration not applied: {e}") from e

    def _pick_tokenizer(self) -> str:
        c = self.conn()
        for tok in ("trigram remove_diacritics 1", "trigram", "unicode61 remove_diacritics 2"):
            try:
                c.execute(f"CREATE VIRTUAL TABLE temp._tok_probe USING fts5(x, tokenize='{tok}')")
                c.execute("DROP TABLE temp._tok_probe")
                return tok
            except sqlite3.OperationalError:
                continue
        raise RuntimeError("SQLite FTS5 is required")


def _split_sql(sql: str) -> list[str]:
    out, buf, depth, in_str = [], [], 0, False
    for line in sql.splitlines():
        if line.strip().startswith("--"):
            continue
        for ch in line + "\n":
            if ch == "'":
                in_str = not in_str
            if not in_str:
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                elif ch == ";" and depth == 0:
                    stmt = "".join(buf).strip()
                    if stmt:
                        out.append(stmt)
                    buf = []
                    continue
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        out.append(tail)
    return out
