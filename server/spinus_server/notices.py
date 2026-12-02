"""Phone notifications: a short feed per user that the app polls (in the
background every ~15 minutes, and right away when the live socket says
something happened). Entries older than 30 days are dropped."""
from __future__ import annotations

import json
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS notices (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  kind TEXT NOT NULL,
  title TEXT NOT NULL,
  body TEXT NOT NULL,
  data TEXT,
  created REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS notices_user ON notices(user_id, id);
"""

KEEP_S = 30 * 86400


def install(db):
    with db.lock:
        db.conn.executescript(SCHEMA)


def add(db, user_id: str, kind: str, title: str, body: str, data: dict | None = None) -> int | None:
    if not user_id or db.user_name(user_id) is None:
        return None
    with db.lock:
        cur = db.conn.execute("INSERT INTO notices (user_id, kind, title, body, data, created) VALUES (?,?,?,?,?,?)",
                              (user_id, kind, title, body, json.dumps(data or {}), time.time()))
        db.conn.execute("DELETE FROM notices WHERE created < ?", (time.time() - KEEP_S,))
        return cur.lastrowid


def after(db, user_id: str, after_id: int, limit: int = 50) -> list[dict]:
    rows = db.q("SELECT * FROM notices WHERE user_id=? AND id>? ORDER BY id LIMIT ?", (user_id, after_id, limit))
    return [{"id": r["id"], "kind": r["kind"], "title": r["title"], "body": r["body"],
             "data": json.loads(r["data"] or "{}"),
             "createdAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(r["created"]))} for r in rows]


def latest_id(db, user_id: str) -> int:
    return db.q("SELECT COALESCE(MAX(id), 0) m FROM notices WHERE user_id=?", (user_id,))[0]["m"]
