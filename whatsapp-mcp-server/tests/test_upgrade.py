"""Upgrading an existing (v3) database: data kept, ids kept, backup written first."""

import sqlite3

from chief.db import Database


class _V3(Database):
    def _migration_files(self):
        return [f for f in super()._migration_files() if int(f.name.split("_", 1)[0]) <= 3]


def test_migration_004_keeps_tasks_and_backs_up(tmp_path):
    path = tmp_path / "store" / "messages.db"
    old = _V3(path)
    old.migrate()
    old.execute("INSERT INTO tasks(id, kind, title, created_at, updated_at, status, manual_lock, details) "
                "VALUES (41, 'commitment', 'לשלוח תוכניות חשמל', 1, 1, 'open', 1, '{\"a\": 1}')")
    old.conn().close()

    db = Database(path)
    db.migrate()
    r = db.one("SELECT * FROM tasks WHERE id = 41")
    assert r["title"] == "לשלוח תוכניות חשמל" and r["manual_lock"] == 1 and r["details"] == '{"a": 1}'
    assert r["domain"] == "business" and r["depends_on"] == "[]"
    # new statuses are accepted
    db.execute("UPDATE tasks SET status = 'waiting_on_supplier' WHERE id = 41")
    backups = list((tmp_path / "store" / "backups").glob("messages-pre-v004-*.db"))
    assert len(backups) == 1
    b = sqlite3.connect(backups[0])
    assert b.execute("SELECT title FROM tasks WHERE id = 41").fetchone()[0] == "לשלוח תוכניות חשמל"
    assert (backups[0].stat().st_mode & 0o777) == 0o600
    # a second start does not back up again
    Database(path).migrate()
    assert len(list((tmp_path / "store" / "backups").glob("*.db"))) == 1
