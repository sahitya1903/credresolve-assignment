"""SQLite persistence layer.

SQLite is a deliberate choice for this assignment: zero-ops, a single file that ships with the
container, and enough for thousands of leads/day. The schema is plain SQL so it ports to Postgres
unchanged (see docs/02_architecture.md -> "Scaling path").
"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from typing import Any, Iterable, Iterator

from . import clock
from .config import settings

_lock = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS leads (
    id TEXT PRIMARY KEY,
    name TEXT, phone TEXT, email TEXT, city TEXT,
    source TEXT, campaign TEXT,
    created_at TEXT, updated_at TEXT,
    status TEXT DEFAULT 'new',            -- funnel stage, see app/funnel.py
    score REAL DEFAULT 0, score_band TEXT DEFAULT 'cold',
    profile_json TEXT DEFAULT '{}',       -- qualification facts captured in conversation
    profile_history_json TEXT DEFAULT '[]',
    preferred_channel TEXT DEFAULT 'whatsapp',
    preferred_language TEXT DEFAULT 'English',
    best_time_to_contact TEXT,
    consent_whatsapp INTEGER DEFAULT 1, consent_sms INTEGER DEFAULT 1,
    consent_email INTEGER DEFAULT 1, consent_call INTEGER DEFAULT 1,
    opted_out INTEGER DEFAULT 0, opted_out_at TEXT, opt_out_reason TEXT,
    human_handling INTEGER DEFAULT 0,
    last_contact_at TEXT, last_inbound_at TEXT,
    followup_attempts INTEGER DEFAULT 0,
    intent TEXT, sentiment TEXT, summary TEXT, disposition TEXT,
    interested_products_json TEXT DEFAULT '[]',
    objections_json TEXT DEFAULT '[]',
    competitors_json TEXT DEFAULT '[]',
    lost_reason TEXT,
    next_best_action TEXT,
    synthetic INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id TEXT, channel TEXT, started_at TEXT, last_message_at TEXT,
    status TEXT DEFAULT 'open', summary TEXT, disposition TEXT,
    analyzed INTEGER DEFAULT 0, degraded INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER, lead_id TEXT,
    role TEXT,            -- customer | agent | human_agent | system
    channel TEXT, content TEXT, created_at TEXT, meta_json TEXT DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS tool_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER, lead_id TEXT, name TEXT,
    input_json TEXT, output_json TEXT, success INTEGER, latency_ms INTEGER, created_at TEXT
);
CREATE TABLE IF NOT EXISTS llm_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    purpose TEXT, model TEXT, lead_id TEXT, conversation_id INTEGER,
    input_tokens INTEGER DEFAULT 0, output_tokens INTEGER DEFAULT 0,
    cache_read_tokens INTEGER DEFAULT 0, cache_write_tokens INTEGER DEFAULT 0,
    latency_ms INTEGER, cost_usd REAL DEFAULT 0, success INTEGER, error TEXT,
    prompt_version TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id TEXT, type TEXT, data_json TEXT DEFAULT '{}', created_at TEXT
);
CREATE TABLE IF NOT EXISTS followups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id TEXT, kind TEXT DEFAULT 'followup',   -- followup | callback | payment_reminder | survey_reminder
    due_at TEXT, channel TEXT, reason TEXT, context TEXT,
    message TEXT, status TEXT DEFAULT 'scheduled', -- scheduled | sent | skipped | cancelled
    decided_by TEXT, created_at TEXT, sent_at TEXT, skip_reason TEXT
);
CREATE TABLE IF NOT EXISTS escalations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id TEXT, conversation_id INTEGER, category TEXT, reason TEXT,
    priority TEXT DEFAULT 'normal', status TEXT DEFAULT 'open',
    summary TEXT, created_at TEXT, resolved_at TEXT, resolution TEXT
);
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id TEXT, channel TEXT, to_addr TEXT, subject TEXT, body TEXT,
    kind TEXT, status TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS bookings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id TEXT, slot_start TEXT, address TEXT, sku TEXT, kw REAL,
    status TEXT DEFAULT 'booked', created_at TEXT
);
CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id TEXT, booking_id INTEGER, amount REAL, purpose TEXT,
    token TEXT, status TEXT DEFAULT 'created', created_at TEXT, paid_at TEXT
);
CREATE TABLE IF NOT EXISTS quotes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id TEXT, sku TEXT, kw REAL, battery_kwh REAL, net_price REAL,
    quote_json TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS quality_flags (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id TEXT, conversation_id INTEGER, message_id INTEGER,
    flag_type TEXT, severity TEXT, detail TEXT, auto_fixed INTEGER DEFAULT 0,
    review_status TEXT DEFAULT 'open', reviewer_note TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    report_date TEXT, kind TEXT, path_md TEXT, path_html TEXT,
    delivered_to TEXT, metrics_json TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS eval_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_at TEXT, mode TEXT, summary_json TEXT, path TEXT
);
CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY, value TEXT
);
CREATE INDEX IF NOT EXISTS ix_messages_lead ON messages(lead_id);
CREATE INDEX IF NOT EXISTS ix_events_lead ON events(lead_id, type);
CREATE INDEX IF NOT EXISTS ix_followups_due ON followups(status, due_at);
CREATE INDEX IF NOT EXISTS ix_llm_calls_created ON llm_calls(created_at);
"""


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    """Open a short-lived connection, commit on success, always close."""
    conn = sqlite3.connect(settings.db_path, timeout=15, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with _lock, connect() as conn:
        conn.executescript(SCHEMA)


def query(sql: str, params: Iterable[Any] = ()) -> list[dict]:
    with connect() as conn:
        return [dict(r) for r in conn.execute(sql, tuple(params)).fetchall()]


def query_one(sql: str, params: Iterable[Any] = ()) -> dict | None:
    rows = query(sql, params)
    return rows[0] if rows else None


def scalar(sql: str, params: Iterable[Any] = ()) -> Any:
    with connect() as conn:
        row = conn.execute(sql, tuple(params)).fetchone()
        return row[0] if row else None


def execute(sql: str, params: Iterable[Any] = ()) -> int:
    with _lock, connect() as conn:
        cur = conn.execute(sql, tuple(params))
        return cur.lastrowid


def insert(table: str, row: dict) -> int:
    cols = ", ".join(row)
    marks = ", ".join("?" for _ in row)
    return execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", list(row.values()))


def update(table: str, key: str, key_value: Any, changes: dict) -> None:
    if not changes:
        return
    sets = ", ".join(f"{c} = ?" for c in changes)
    execute(f"UPDATE {table} SET {sets} WHERE {key} = ?", [*changes.values(), key_value])


# ---------- convenience helpers ----------

def log_event(lead_id: str | None, type_: str, data: dict | None = None, at: str | None = None) -> None:
    insert("events", {"lead_id": lead_id, "type": type_,
                      "data_json": json.dumps(data or {}, default=str),
                      "created_at": at or clock.now_iso()})


def kv_get(key: str, default: str | None = None) -> str | None:
    row = query_one("SELECT value FROM kv WHERE key = ?", [key])
    return row["value"] if row else default


def kv_set(key: str, value: str) -> None:
    execute("INSERT INTO kv(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            [key, value])


def get_lead(lead_id: str) -> dict | None:
    lead = query_one("SELECT * FROM leads WHERE id = ?", [lead_id])
    if lead:
        for col in ("profile_json", "profile_history_json", "interested_products_json",
                    "objections_json", "competitors_json"):
            try:
                lead[col.removesuffix("_json")] = json.loads(lead.get(col) or "null")
            except json.JSONDecodeError:
                lead[col.removesuffix("_json")] = None
    return lead


def update_lead(lead_id: str, changes: dict) -> None:
    changes = dict(changes)
    for key in list(changes):
        if key in ("profile", "profile_history", "interested_products", "objections", "competitors"):
            changes[f"{key}_json"] = json.dumps(changes.pop(key), default=str)
    changes["updated_at"] = clock.now_iso()
    update("leads", "id", lead_id, changes)


def reset_all() -> None:
    """Drop everything (used by the seed script and tests)."""
    with _lock, connect() as conn:
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        for t in tables:
            conn.execute(f"DROP TABLE IF EXISTS {t}")
        conn.executescript(SCHEMA)
