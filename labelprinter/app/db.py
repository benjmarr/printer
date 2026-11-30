"""SQLite storage: settings, templates and print jobs (queue + history)."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time

HISTORY_KEEP = 50


class DB:
    def __init__(self, path: str):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            c = self.conn
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            c.execute("""CREATE TABLE IF NOT EXISTS templates (
                id INTEGER PRIMARY KEY, name TEXT NOT NULL, design TEXT NOT NULL,
                created REAL NOT NULL, updated REAL NOT NULL)""")
            c.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id INTEGER PRIMARY KEY, kind TEXT NOT NULL, name TEXT, design TEXT,
                copies INTEGER NOT NULL DEFAULT 1, status TEXT NOT NULL, error TEXT,
                created REAL NOT NULL, started REAL, finished REAL, thumb BLOB)""")
            c.execute("CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status, id)")
            cols = {r["name"] for r in c.execute("PRAGMA table_info(jobs)")}
            if "printed" not in cols:  # labels confirmed printed (for resuming)
                c.execute("ALTER TABLE jobs ADD COLUMN printed INTEGER NOT NULL DEFAULT 0")
            if "resync" not in cols:  # feed to next gap before resuming after a power cut
                c.execute("ALTER TABLE jobs ADD COLUMN resync INTEGER NOT NULL DEFAULT 0")
            # A job that was mid-print when the app stopped resumes like after a power cut.
            c.execute("UPDATE jobs SET status='queued', resync=1, "
                      "error='Interrupted by an app restart. The remaining labels will print next.' "
                      "WHERE status='printing'")

    # -------- settings
    def get_settings(self) -> dict:
        with self.lock:
            row = self.conn.execute("SELECT value FROM settings WHERE key='printer'").fetchone()
        return json.loads(row["value"]) if row else {}

    def put_settings(self, s: dict):
        with self.lock:
            self.conn.execute("INSERT INTO settings(key,value) VALUES('printer',?) "
                              "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(s),))

    # -------- templates
    def list_templates(self) -> list[dict]:
        with self.lock:
            rows = self.conn.execute("SELECT id,name,design,updated FROM templates ORDER BY name COLLATE NOCASE").fetchall()
        return [{"id": r["id"], "name": r["name"], "design": json.loads(r["design"]), "updated": r["updated"]} for r in rows]

    def get_template(self, tid: int) -> dict | None:
        with self.lock:
            r = self.conn.execute("SELECT id,name,design,updated FROM templates WHERE id=?", (tid,)).fetchone()
        return {"id": r["id"], "name": r["name"], "design": json.loads(r["design"]), "updated": r["updated"]} if r else None

    def create_template(self, name: str, design: dict) -> int:
        now = time.time()
        with self.lock:
            cur = self.conn.execute("INSERT INTO templates(name,design,created,updated) VALUES(?,?,?,?)",
                                    (name, json.dumps(design), now, now))
            return cur.lastrowid

    def update_template(self, tid: int, name: str | None, design: dict | None) -> bool:
        with self.lock:
            if not self.get_template(tid):
                return False
            if name is not None:
                self.conn.execute("UPDATE templates SET name=?, updated=? WHERE id=?", (name, time.time(), tid))
            if design is not None:
                self.conn.execute("UPDATE templates SET design=?, updated=? WHERE id=?",
                                  (json.dumps(design), time.time(), tid))
            return True

    def delete_template(self, tid: int) -> bool:
        with self.lock:
            return self.conn.execute("DELETE FROM templates WHERE id=?", (tid,)).rowcount > 0

    # -------- jobs
    @staticmethod
    def _job(r, with_design=False) -> dict:
        d = {k: r[k] for k in ("id", "kind", "name", "copies", "status", "error", "created", "started",
                               "finished", "printed", "resync")}
        if with_design:
            d["design"] = json.loads(r["design"]) if r["design"] else None
        return d

    def add_job(self, kind: str, name: str, design: dict | None, copies: int, thumb: bytes | None) -> dict:
        with self.lock:
            cur = self.conn.execute(
                "INSERT INTO jobs(kind,name,design,copies,status,created,thumb) VALUES(?,?,?,?, 'queued', ?, ?)",
                (kind, name, json.dumps(design) if design is not None else None, copies, time.time(), thumb))
            return self.get_job(cur.lastrowid)

    def get_job(self, jid: int, with_design=False) -> dict | None:
        with self.lock:
            r = self.conn.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
        return self._job(r, with_design) if r else None

    def get_thumb(self, jid: int) -> bytes | None:
        with self.lock:
            r = self.conn.execute("SELECT thumb FROM jobs WHERE id=?", (jid,)).fetchone()
        return r["thumb"] if r else None

    def next_queued(self) -> dict | None:
        with self.lock:
            r = self.conn.execute("SELECT * FROM jobs WHERE status='queued' ORDER BY id LIMIT 1").fetchone()
        return self._job(r, True) if r else None

    def count_queued(self) -> int:
        with self.lock:
            return self.conn.execute("SELECT COUNT(*) FROM jobs WHERE status='queued'").fetchone()[0]

    def set_status(self, jid: int, status: str, error: str | None = None):
        now = time.time()
        with self.lock:
            if status == "printing":
                self.conn.execute("UPDATE jobs SET status=?, started=COALESCE(started, ?) WHERE id=?",
                                  (status, now, jid))
            else:
                self.conn.execute("UPDATE jobs SET status=?, error=?, finished=? WHERE id=?", (status, error, now, jid))
            self._prune()

    def set_printed(self, jid: int, n: int):
        with self.lock:
            self.conn.execute("UPDATE jobs SET printed=? WHERE id=?", (n, jid))

    # -------- {rand} label counter (never reused, survives restarts)
    def next_rand(self) -> int:
        with self.lock:
            self.conn.execute("INSERT INTO settings(key,value) VALUES('rand_counter','1') "
                              "ON CONFLICT(key) DO UPDATE SET value=CAST(value AS INTEGER)+1")
            return int(self.conn.execute("SELECT value FROM settings WHERE key='rand_counter'").fetchone()[0])

    def peek_rand(self) -> int:
        with self.lock:
            r = self.conn.execute("SELECT value FROM settings WHERE key='rand_counter'").fetchone()
        return (int(r[0]) if r else 0) + 1

    def clear_resync(self, jid: int):
        with self.lock:
            self.conn.execute("UPDATE jobs SET resync=0 WHERE id=?", (jid,))

    def requeue_interrupted(self, jid: int, printed: int, msg: str):
        with self.lock:
            self.conn.execute("UPDATE jobs SET status='queued', printed=?, resync=1, error=? WHERE id=?",
                              (printed, msg, jid))

    def cancel_job(self, jid: int) -> bool:
        with self.lock:
            n = self.conn.execute("UPDATE jobs SET status='cancelled', finished=? WHERE id=? AND status='queued'",
                                  (time.time(), jid)).rowcount
            self._prune()
            return n > 0

    def _prune(self):
        self.conn.execute(
            "DELETE FROM jobs WHERE status NOT IN ('queued','printing') AND id NOT IN "
            "(SELECT id FROM jobs WHERE status NOT IN ('queued','printing') ORDER BY id DESC LIMIT ?)",
            (HISTORY_KEEP,))

    def list_jobs(self) -> dict:
        with self.lock:
            q = self.conn.execute("SELECT * FROM jobs WHERE status IN ('queued','printing') ORDER BY id").fetchall()
            h = self.conn.execute("SELECT * FROM jobs WHERE status NOT IN ('queued','printing') "
                                  "ORDER BY id DESC LIMIT ?", (HISTORY_KEEP,)).fetchall()
        return {"queue": [self._job(r) for r in q], "history": [self._job(r) for r in h]}
