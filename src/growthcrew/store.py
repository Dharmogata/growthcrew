"""SQLite state: contacts, runs, steps, agent calls, approvals and the outbox."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS contacts(
  email TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL, country TEXT NOT NULL,
  channel TEXT NOT NULL DEFAULT 'email', consent INTEGER NOT NULL DEFAULT 0,
  opted_out INTEGER NOT NULL DEFAULT 0, profile TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS runs(
  id TEXT PRIMARY KEY, campaign TEXT NOT NULL, goal TEXT NOT NULL,
  status TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS steps(
  run_id TEXT, name TEXT, status TEXT NOT NULL, output TEXT, error TEXT,
  PRIMARY KEY(run_id, name));
CREATE TABLE IF NOT EXISTS calls(
  id INTEGER PRIMARY KEY, run_id TEXT, agent TEXT, step TEXT, attempt INTEGER,
  ok INTEGER, problems TEXT, prompt_tokens INTEGER, completion_tokens INTEGER, latency_ms REAL);
CREATE TABLE IF NOT EXISTS items(
  id TEXT PRIMARY KEY, run_id TEXT NOT NULL, kind TEXT NOT NULL, target TEXT NOT NULL,
  payload TEXT NOT NULL, status TEXT NOT NULL, note TEXT, decided_by TEXT, sent_at TEXT);
CREATE TABLE IF NOT EXISTS leads(
  email TEXT PRIMARY KEY, name TEXT, score INTEGER, tier TEXT, reasons TEXT,
  data TEXT, synced INTEGER NOT NULL DEFAULT 0);
"""


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: str = ":memory:"):
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)

    def execute(self, sql: str, *args) -> sqlite3.Cursor:
        with self.db:
            return self.db.execute(sql, args)

    def all(self, sql: str, *args) -> list[dict]:
        return [dict(r) for r in self.db.execute(sql, args)]

    def one(self, sql: str, *args) -> dict | None:
        row = self.db.execute(sql, args).fetchone()
        return dict(row) if row else None

    def add_contacts(self, rows: list[dict]) -> None:
        with self.db:
            for r in rows:
                self.db.execute(
                    "INSERT INTO contacts VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(email) DO UPDATE SET "
                    "name=excluded.name, profile=excluded.profile",
                    (r["email"], r["name"], r["kind"], r["country"], r.get("channel", "email"),
                     int(r.get("consent", 0)), int(r.get("opted_out", 0)),
                     json.dumps(r.get("profile", {}), ensure_ascii=False)))

    def contact(self, email: str) -> dict | None:
        return self.one("SELECT * FROM contacts WHERE email=?", email)

    def last_sent(self, email: str) -> datetime | None:
        row = self.one("SELECT MAX(sent_at) t FROM items WHERE target=? AND kind='outreach' "
                       "AND status='sent'", email)
        return datetime.fromisoformat(row["t"]) if row and row["t"] else None

    def add_item(self, item_id, run_id, kind, target, payload, status, note=None) -> None:
        self.execute("INSERT OR IGNORE INTO items(id,run_id,kind,target,payload,status,note) "
                     "VALUES(?,?,?,?,?,?,?)", item_id, run_id, kind, target,
                     json.dumps(payload, ensure_ascii=False), status, note)
