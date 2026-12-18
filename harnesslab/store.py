"""Storage layer (S10): one SQLite file holds runs, events, snapshots and issues.

Why SQLite: it is built into Python, it is one local file, it can be queried, and (from slice 2) the API
server and the per-run worker processes can share it safely. Every field is plain JSON-able data.
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, created_at REAL, experiment TEXT, batch_id TEXT, repeat INTEGER,
    task TEXT, provider TEXT, model TEXT, config TEXT, prompt_hash TEXT, code_version TEXT,
    workspace TEXT, status TEXT, stop TEXT, error TEXT,
    steps INTEGER DEFAULT 0, tool_calls INTEGER DEFAULT 0, retries INTEGER DEFAULT 0, nudges INTEGER DEFAULT 0,
    input_tokens INTEGER DEFAULT 0, output_tokens INTEGER DEFAULT 0, seconds REAL,
    passed INTEGER, hidden_passed INTEGER, hidden_failed INTEGER,
    tests_modified INTEGER, tampered_files TEXT, tests_weakened INTEGER, weakened_files TEXT,
    control TEXT DEFAULT 'run', heartbeat REAL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, step INTEGER, type TEXT, stage TEXT, role TEXT,
    data TEXT, ts REAL
);
CREATE TABLE IF NOT EXISTS snapshots (
    run_id TEXT, step INTEGER, created_at REAL, transcript TEXT, session_state TEXT, counters TEXT,
    config TEXT, workspace_commit TEXT, PRIMARY KEY (run_id, step)
);
CREATE TABLE IF NOT EXISTS issues (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, step INTEGER, role TEXT, check_name TEXT,
    input TEXT, output TEXT, reason TEXT, created_at REAL
);
CREATE INDEX IF NOT EXISTS events_run ON events (run_id, id);
"""

JSON_FIELDS = {"config", "tampered_files", "weakened_files"}


class Store:
    """Thin wrapper over one SQLite file. Use ':memory:' for throwaway runs (tests, quick checks)."""

    def __init__(self, path: str | Path = ":memory:"):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), timeout=10, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")  # readers don't block the writer (API + workers)
        self.db.executescript(SCHEMA)
        self._add_missing_columns()

    def _add_missing_columns(self):
        """Upgrade a database made by an older version (slice 1 had no control/heartbeat columns)."""
        have = {r["name"] for r in self.db.execute("PRAGMA table_info(runs)")}
        for col, decl in (("control", "TEXT DEFAULT 'run'"), ("heartbeat", "REAL"), ("nudges", "INTEGER DEFAULT 0"),
                          ("tests_weakened", "INTEGER"), ("weakened_files", "TEXT")):
            if col not in have:
                self.db.execute(f"ALTER TABLE runs ADD COLUMN {col} {decl}")
        self.db.commit()

    # ---------------------------------------------------------------- runs
    def create_run(self, rec: dict):
        """Insert a new run row from a record dict."""
        self._write("INSERT INTO runs ({}) VALUES ({})", rec)

    def update_run(self, run_id: str, **fields):
        """Update some fields of one run."""
        if not fields:
            return
        cols = ", ".join(f"{k} = ?" for k in fields)
        self.db.execute(f"UPDATE runs SET {cols} WHERE id = ?", [*map(_enc, fields.items()), run_id])
        self.db.commit()

    def get_run(self, run_id: str) -> dict | None:
        row = self.db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        return _dec(row) if row else None

    def recent_runs(self, limit: int = 50) -> list[dict]:
        return [_dec(r) for r in self.db.execute("SELECT * FROM runs ORDER BY created_at DESC LIMIT ?", (limit,))]

    def runs(self, experiment: str | None = None, batch_id: str | None = None) -> list[dict]:
        """List runs, optionally filtered by experiment and batch, oldest first."""
        sql, args = "SELECT * FROM runs WHERE 1=1", []
        if experiment:
            sql, args = sql + " AND experiment = ?", args + [experiment]
        if batch_id:
            sql, args = sql + " AND batch_id = ?", args + [batch_id]
        return [_dec(r) for r in self.db.execute(sql + " ORDER BY created_at", args)]

    def latest_batch(self, experiment: str) -> str | None:
        row = self.db.execute("SELECT batch_id FROM runs WHERE experiment = ? ORDER BY created_at DESC LIMIT 1",
                              (experiment,)).fetchone()
        return row["batch_id"] if row else None

    # ---------------------------------------------------------------- events, snapshots, issues
    def add_event(self, run_id: str, ev: dict):
        """Store one trace event. Common keys get their own columns; the whole event is kept as JSON."""
        self.db.execute("INSERT INTO events (run_id, step, type, stage, role, data, ts) VALUES (?,?,?,?,?,?,?)",
                        (run_id, ev.get("step"), ev.get("type"), ev.get("stage"), ev.get("role"),
                         json.dumps(ev), time.time()))
        self.db.commit()

    def events(self, run_id: str, after_id: int = 0) -> list[dict]:
        rows = self.db.execute("SELECT id, data FROM events WHERE run_id = ? AND id > ? ORDER BY id",
                               (run_id, after_id))
        return [{"id": r["id"], **json.loads(r["data"])} for r in rows]

    def add_snapshot(self, run_id: str, step: int, transcript: list, session_state, counters: dict,
                     config: dict, workspace_commit: str | None):
        self.db.execute("INSERT OR REPLACE INTO snapshots VALUES (?,?,?,?,?,?,?,?)",
                        (run_id, step, time.time(), json.dumps(transcript), json.dumps(session_state),
                         json.dumps(counters), json.dumps(config), workspace_commit))
        self.db.commit()

    def snapshot(self, run_id: str, step: int | None = None) -> dict | None:
        """Return one snapshot (the latest if step is None), with JSON fields decoded."""
        if step is None:
            row = self.db.execute("SELECT * FROM snapshots WHERE run_id = ? ORDER BY step DESC LIMIT 1",
                                  (run_id,)).fetchone()
        else:
            row = self.db.execute("SELECT * FROM snapshots WHERE run_id = ? AND step = ?",
                                  (run_id, step)).fetchone()
        if not row:
            return None
        snap = dict(row)
        for k in ("transcript", "session_state", "counters", "config"):
            snap[k] = json.loads(snap[k])
        return snap

    def snapshot_steps(self, run_id: str) -> list[int]:
        return [r[0] for r in self.db.execute("SELECT step FROM snapshots WHERE run_id = ? ORDER BY step",
                                              (run_id,))]

    def add_issue(self, run_id: str, step: int, role: str, check_name: str, input: str, output: str, reason: str):
        self.db.execute("INSERT INTO issues (run_id, step, role, check_name, input, output, reason, created_at) "
                        "VALUES (?,?,?,?,?,?,?,?)", (run_id, step, role, check_name, input, output, reason,
                                                     time.time()))
        self.db.commit()

    def issues(self, run_id: str | None = None) -> list[dict]:
        if run_id:
            rows = self.db.execute("SELECT * FROM issues WHERE run_id = ? ORDER BY id", (run_id,))
        else:
            rows = self.db.execute("SELECT * FROM issues ORDER BY id")
        return [dict(r) for r in rows]

    def close(self):
        self.db.close()

    # ---------------------------------------------------------------- helpers
    def _write(self, sql: str, rec: dict):
        keys = list(rec)
        self.db.execute(sql.format(", ".join(keys), ", ".join("?" * len(keys))),
                        [_enc((k, rec[k])) for k in keys])
        self.db.commit()


def _enc(item):
    k, v = item
    return json.dumps(v) if k in JSON_FIELDS and v is not None else v


def _dec(row) -> dict:
    d = dict(row)
    for k in JSON_FIELDS:
        if d.get(k) is not None:
            d[k] = json.loads(d[k])
    for k in ("passed", "tests_modified", "tests_weakened"):
        if d.get(k) is not None:
            d[k] = bool(d[k])
    return d
