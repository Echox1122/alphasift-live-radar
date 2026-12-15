from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .config import DATA_DIR

DB_PATH = DATA_DIR / "radar.db"


def connect() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS snapshots (
                ts TEXT NOT NULL,
                code TEXT NOT NULL,
                name TEXT,
                price REAL,
                change_pct REAL,
                volume REAL,
                amount_wan REAL,
                high REAL,
                low REAL
            );
            CREATE INDEX IF NOT EXISTS idx_snapshots_code_ts ON snapshots(code, ts);

            CREATE TABLE IF NOT EXISTS alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                code TEXT NOT NULL,
                name TEXT,
                type TEXT NOT NULL,
                severity TEXT NOT NULL,
                message TEXT,
                score REAL,
                price REAL,
                change_pct REAL,
                poll_change_pct REAL,
                volume_delta REAL
            );
            CREATE INDEX IF NOT EXISTS idx_alerts_ts ON alerts(ts DESC);

            CREATE TABLE IF NOT EXISTS explanations (
                code TEXT PRIMARY KEY,
                updated_at TEXT NOT NULL,
                payload TEXT NOT NULL
            );
            """
        )


def save_snapshot(ts: str, quotes: dict[str, dict[str, Any]]) -> None:
    rows = [
        (
            ts,
            q.get("code", ""),
            q.get("name", ""),
            q.get("price", 0.0),
            q.get("change_pct", 0.0),
            q.get("volume", 0.0),
            q.get("amount_wan", 0.0),
            q.get("high", 0.0),
            q.get("low", 0.0),
        )
        for q in quotes.values()
    ]
    with connect() as conn:
        conn.executemany(
            "INSERT INTO snapshots (ts, code, name, price, change_pct, volume, amount_wan, high, low) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )


def save_alert(alert: dict[str, Any]) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO alerts (ts, code, name, type, severity, message, score, price, change_pct, poll_change_pct, volume_delta) "
            "VALUES (:ts, :code, :name, :type, :severity, :message, :score, :price, :change_pct, :poll_change_pct, :volume_delta)",
            {
                "ts": alert.get("ts", ""),
                "code": alert.get("code", ""),
                "name": alert.get("name", ""),
                "type": alert.get("type", ""),
                "severity": alert.get("severity", "提示"),
                "message": alert.get("message", ""),
                "score": alert.get("score", 0.0),
                "price": alert.get("price", 0.0),
                "change_pct": alert.get("change_pct", 0.0),
                "poll_change_pct": alert.get("poll_change_pct", 0.0),
                "volume_delta": alert.get("volume_delta", 0.0),
            },
        )


def recent_alerts(limit: int = 100) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM alerts ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(row) for row in rows]


def clear_alerts() -> None:
    with connect() as conn:
        conn.execute("DELETE FROM alerts")


def save_explanation(code: str, payload: dict[str, Any]) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO explanations (code, updated_at, payload) VALUES (?, ?, ?) "
            "ON CONFLICT(code) DO UPDATE SET updated_at=excluded.updated_at, payload=excluded.payload",
            (code, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), json.dumps(payload, ensure_ascii=False)),
        )


def get_explanation(code: str) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute("SELECT payload FROM explanations WHERE code=?", (code,)).fetchone()
    if not row:
        return None
    try:
        return json.loads(row["payload"])
    except Exception:
        return None


def prune(days: int = 7) -> None:
    cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    with connect() as conn:
        conn.execute("DELETE FROM snapshots WHERE ts < ?", (cutoff,))
        conn.execute("DELETE FROM alerts WHERE ts < ?", (cutoff,))
        # explanations 只按 code 保留最新一条，旧的缓存解释会随更新被覆盖，
        # 但长期不再出现的股票会残留；按 updated_at 一并清理，避免只增不减。
        conn.execute("DELETE FROM explanations WHERE updated_at < ?", (cutoff,))
