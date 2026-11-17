"""Local state in SQLite: what was handled, the approval queue, opt-outs, the
audit log and the numbers for the daily summary. Everything is keyed so a
webhook delivered twice (respond.io retries at 30, 60 and 90 seconds) is
handled once.
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (key TEXT PRIMARY KEY, contact_id INTEGER, at REAL, outcome TEXT);
CREATE TABLE IF NOT EXISTS drafts (
    id INTEGER PRIMARY KEY AUTOINCREMENT, contact_id INTEGER, message_key TEXT UNIQUE, text TEXT,
    citations TEXT, lang TEXT, status TEXT, created REAL, decided REAL, decided_by TEXT, sent_message_id INTEGER,
    channel_id INTEGER, summary TEXT);
CREATE TABLE IF NOT EXISTS disclosed (contact_id INTEGER PRIMARY KEY, at REAL);
CREATE TABLE IF NOT EXISTS opt_outs (contact_id INTEGER PRIMARY KEY, at REAL, text TEXT);
CREATE TABLE IF NOT EXISTS after_hours (contact_id INTEGER, day TEXT, PRIMARY KEY (contact_id, day));
CREATE TABLE IF NOT EXISTS audit (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL, contact_id INTEGER, kind TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS ai_calls (day TEXT PRIMARY KEY, n INTEGER);
"""


class Store:
    def __init__(self, path: str | Path = ":memory:", clock=time.time):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.clock = clock

    # --- idempotency --------------------------------------------------------
    def claim(self, key: str, contact_id: int | None) -> bool:
        """True the first time a key is seen, False for every repeat."""
        cur = self.db.execute("INSERT OR IGNORE INTO events (key, contact_id, at, outcome) VALUES (?, ?, ?, 'started')",
                              (key, contact_id, self.clock()))
        self.db.commit()
        return cur.rowcount == 1

    def finish(self, key: str, outcome: str):
        self.db.execute("UPDATE events SET outcome=? WHERE key=?", (outcome, key))
        self.db.commit()

    def release(self, key: str):
        """Forget a key whose processing failed, so a retry can try again."""
        self.db.execute("DELETE FROM events WHERE key=?", (key,))
        self.db.commit()

    def outcome(self, key: str) -> str | None:
        row = self.db.execute("SELECT outcome FROM events WHERE key=?", (key,)).fetchone()
        return row["outcome"] if row else None

    # --- AI disclosure ------------------------------------------------------
    def needs_disclosure(self, contact_id: int) -> bool:
        return self.db.execute("SELECT 1 FROM disclosed WHERE contact_id=?", (contact_id,)).fetchone() is None

    def mark_disclosed(self, contact_id: int):
        self.db.execute("INSERT OR REPLACE INTO disclosed VALUES (?, ?)", (contact_id, self.clock()))
        self.db.commit()

    def reset_disclosure(self, contact_id: int):
        """A closed conversation that reopens is a new conversation: disclose again."""
        self.db.execute("DELETE FROM disclosed WHERE contact_id=?", (contact_id,))
        self.db.commit()

    # --- opt-out ------------------------------------------------------------
    def opt_out(self, contact_id: int, text: str):
        self.db.execute("INSERT OR REPLACE INTO opt_outs VALUES (?, ?, ?)", (contact_id, self.clock(), text[:200]))
        self.db.commit()

    def opt_in(self, contact_id: int):
        self.db.execute("DELETE FROM opt_outs WHERE contact_id=?", (contact_id,))
        self.db.commit()

    def is_opted_out(self, contact_id: int) -> bool:
        return self.db.execute("SELECT 1 FROM opt_outs WHERE contact_id=?", (contact_id,)).fetchone() is not None

    # --- after hours note, once per contact per day ---------------------------
    def after_hours_once(self, contact_id: int, day: str) -> bool:
        cur = self.db.execute("INSERT OR IGNORE INTO after_hours VALUES (?, ?)", (contact_id, day))
        self.db.commit()
        return cur.rowcount == 1

    # --- spend cap ----------------------------------------------------------
    def count_ai_call(self, day: str) -> int:
        self.db.execute("INSERT INTO ai_calls VALUES (?, 1) ON CONFLICT(day) DO UPDATE SET n=n+1", (day,))
        self.db.commit()
        return self.db.execute("SELECT n FROM ai_calls WHERE day=?", (day,)).fetchone()["n"]

    def ai_calls(self, day: str) -> int:
        row = self.db.execute("SELECT n FROM ai_calls WHERE day=?", (day,)).fetchone()
        return row["n"] if row else 0

    # --- approval queue -----------------------------------------------------
    def add_draft(self, contact_id: int, message_key: str, text: str, citations: list[str], lang: str,
                  channel_id: int | None, summary: str) -> int:
        cur = self.db.execute(
            "INSERT OR IGNORE INTO drafts (contact_id, message_key, text, citations, lang, status, created, channel_id,"
            " summary) VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?)",
            (contact_id, message_key, text, json.dumps(citations), lang, self.clock(), channel_id, summary))
        self.db.commit()
        if cur.rowcount == 0:
            return self.db.execute("SELECT id FROM drafts WHERE message_key=?", (message_key,)).fetchone()["id"]
        return cur.lastrowid

    def draft(self, draft_id: int) -> dict | None:
        row = self.db.execute("SELECT * FROM drafts WHERE id=?", (draft_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["citations"] = json.loads(d["citations"] or "[]")
        return d

    def pending(self) -> list[dict]:
        return [self.draft(r["id"]) for r in self.db.execute("SELECT id FROM drafts WHERE status='pending' ORDER BY id")]

    def lock_draft(self, draft_id: int, status: str, who: str) -> bool:
        """Move a pending draft on; False if someone else already decided it."""
        cur = self.db.execute("UPDATE drafts SET status=?, decided=?, decided_by=? WHERE id=? AND status='pending'",
                              (status, self.clock(), who, draft_id))
        self.db.commit()
        return cur.rowcount == 1

    def set_draft(self, draft_id: int, **fields):
        cols = ", ".join(f"{k}=?" for k in fields)
        self.db.execute(f"UPDATE drafts SET {cols} WHERE id=?", (*fields.values(), draft_id))  # keys are ours
        self.db.commit()

    # --- audit and summary ---------------------------------------------------
    def log(self, contact_id: int | None, kind: str, detail: dict | str = ""):
        if not isinstance(detail, str):
            detail = json.dumps(detail, ensure_ascii=False)
        self.db.execute("INSERT INTO audit (at, contact_id, kind, detail) VALUES (?, ?, ?, ?)",
                        (self.clock(), contact_id, kind, detail))
        self.db.commit()

    def audit(self, since: float = 0) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM audit WHERE at>=? ORDER BY id", (since,))]

    def counts(self, since: float) -> dict[str, int]:
        rows = self.db.execute("SELECT kind, COUNT(*) n FROM audit WHERE at>=? GROUP BY kind", (since,))
        return {r["kind"]: r["n"] for r in rows}
