"""SQLite: API-ключи и учёт использования.

Хранятся только метаданные (кто, когда, сколько токенов). Тексты запросов и ответов
НЕ сохраняются — это осознанное решение и часть обещания клиентам по приватности.
Ключи хранятся в виде sha256-хеша: исходный ключ показывается один раз при создании.
"""
from __future__ import annotations

import hashlib
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

# Расчётный месяц считаем по Москве: клиенты и счета — в московском времени.
BILLING_TZ = timezone(timedelta(hours=3))

SCHEMA = """
CREATE TABLE IF NOT EXISTS api_keys (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    key_hash TEXT NOT NULL UNIQUE,
    key_prefix TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    monthly_token_limit INTEGER NOT NULL,
    rpm_limit INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key_id INTEGER NOT NULL REFERENCES api_keys(id),
    ts INTEGER NOT NULL,
    model TEXT NOT NULL,
    endpoint TEXT NOT NULL,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    status INTEGER NOT NULL,
    latency_ms INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS usage_key_ts ON usage(key_id, ts);
CREATE TABLE IF NOT EXISTS leads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts INTEGER NOT NULL,
    name TEXT NOT NULL,
    company TEXT NOT NULL,
    contact TEXT NOT NULL,
    message TEXT NOT NULL
);
"""

# Служебный ключ демо-чата: его настоящий секрет никому не известен, по API им не войти.
DEMO_KEY_PREFIX = "__demo__"


def hash_key(plaintext: str) -> str:
    return hashlib.sha256(plaintext.encode()).hexdigest()


def month_bounds(month: str | None = None, now: datetime | None = None) -> tuple[int, int, str]:
    """Границы расчётного месяца (по МСК) как epoch-секунды: [start, end). month='YYYY-MM'."""
    if month:
        year, mon = (int(x) for x in month.split("-"))
    else:
        now = now or datetime.now(BILLING_TZ)
        year, mon = now.year, now.month
    start = datetime(year, mon, 1, tzinfo=BILLING_TZ)
    end = datetime(year + (mon == 12), mon % 12 + 1, 1, tzinfo=BILLING_TZ)
    return int(start.timestamp()), int(end.timestamp()), f"{year:04d}-{mon:02d}"


class Database:
    def __init__(self, path: str):
        self.path = path

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def init(self) -> None:
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as conn:
            # WAL + NORMAL: запись не ждёт fsync на каждый запрос (важно на медленных HDD).
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.executescript(SCHEMA)

    # --- ключи ---------------------------------------------------------------
    def create_key(self, name: str, monthly_token_limit: int, rpm_limit: int) -> tuple[int, str]:
        plaintext = "sk-" + secrets.token_urlsafe(32)
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO api_keys (name, key_hash, key_prefix, created_at, monthly_token_limit, rpm_limit)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (name, hash_key(plaintext), plaintext[:7], int(time.time()), monthly_token_limit, rpm_limit),
            )
            return int(cur.lastrowid), plaintext

    def find_key(self, plaintext: str) -> sqlite3.Row | None:
        with self.connect() as conn:
            return conn.execute(
                "SELECT * FROM api_keys WHERE key_hash = ? AND active = 1", (hash_key(plaintext),)
            ).fetchone()

    def list_keys(self) -> list[sqlite3.Row]:
        with self.connect() as conn:
            return conn.execute("SELECT * FROM api_keys ORDER BY id").fetchall()

    def revoke_key(self, key_id: int) -> bool:
        with self.connect() as conn:
            return conn.execute("UPDATE api_keys SET active = 0 WHERE id = ?", (key_id,)).rowcount > 0

    def ensure_demo_key(self) -> sqlite3.Row:
        """Служебный ключ, на который записывается расход демо-чата (виден в `admin usage` как «__demo__»)."""
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM api_keys WHERE key_prefix = ?", (DEMO_KEY_PREFIX,)).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO api_keys (name, key_hash, key_prefix, created_at, monthly_token_limit, rpm_limit)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    ("Публичное демо", hash_key(secrets.token_urlsafe(32)), DEMO_KEY_PREFIX,
                     int(time.time()), 10**12, 10**6),
                )
                row = conn.execute("SELECT * FROM api_keys WHERE key_prefix = ?", (DEMO_KEY_PREFIX,)).fetchone()
            return row

    # --- использование ---------------------------------------------------------
    def record_usage(
        self, key_id: int, model: str, endpoint: str, prompt_tokens: int, completion_tokens: int,
        status: int, latency_ms: int,
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO usage (key_id, ts, model, endpoint, prompt_tokens, completion_tokens, status, latency_ms)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (key_id, int(time.time()), model, endpoint, prompt_tokens, completion_tokens, status, latency_ms),
            )

    def month_tokens(self, key_id: int, now: datetime | None = None) -> int:
        start, end, _ = month_bounds(now=now)
        with self.connect() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(prompt_tokens + completion_tokens), 0) AS t FROM usage"
                " WHERE key_id = ? AND ts >= ? AND ts < ?",
                (key_id, start, end),
            ).fetchone()
        return int(row["t"])

    def day_tokens(self, key_id: int, now: datetime | None = None) -> int:
        now = now or datetime.now(BILLING_TZ)
        start = int(datetime(now.year, now.month, now.day, tzinfo=BILLING_TZ).timestamp())
        with self.connect() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(prompt_tokens + completion_tokens), 0) AS t FROM usage"
                " WHERE key_id = ? AND ts >= ?",
                (key_id, start),
            ).fetchone()
        return int(row["t"])

    # --- заявки ---------------------------------------------------------------
    def add_lead(self, name: str, company: str, contact: str, message: str) -> int:
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO leads (ts, name, company, contact, message) VALUES (?, ?, ?, ?, ?)",
                (int(time.time()), name, company, contact, message),
            )
            return int(cur.lastrowid)

    def list_leads(self, limit: int = 50) -> list[sqlite3.Row]:
        with self.connect() as conn:
            return conn.execute("SELECT * FROM leads ORDER BY id DESC LIMIT ?", (limit,)).fetchall()

    def usage_report(self, month: str | None = None) -> tuple[str, list[sqlite3.Row]]:
        start, end, label = month_bounds(month)
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT k.id, k.name, k.monthly_token_limit AS token_limit,"
                " COUNT(u.id) AS requests,"
                " COALESCE(SUM(u.prompt_tokens), 0) AS prompt_tokens,"
                " COALESCE(SUM(u.completion_tokens), 0) AS completion_tokens"
                " FROM api_keys k LEFT JOIN usage u ON u.key_id = k.id AND u.ts >= ? AND u.ts < ?"
                " GROUP BY k.id ORDER BY k.id",
                (start, end),
            ).fetchall()
        return label, rows
