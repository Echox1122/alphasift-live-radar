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

            -- 真实盘中评分留痕：每个交易日每只股票保留当日最后一轮交易时段扫描的
            -- 异动分 / 技术面分 / 综合分（UPSERT 覆盖），供后续检验线上 score 是否有区分度。
            CREATE TABLE IF NOT EXISTS scan_archive (
                date TEXT NOT NULL,
                code TEXT NOT NULL,
                name TEXT,
                updated_at TEXT NOT NULL,
                price REAL,
                change_pct REAL,
                alert REAL,
                technical REAL,
                tech_as_of TEXT,
                composite REAL,
                level TEXT,
                PRIMARY KEY (date, code)
            );
            CREATE INDEX IF NOT EXISTS idx_scan_archive_date ON scan_archive(date);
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


def save_scan_archive(date: str, updated_at: str, signals: list[dict[str, Any]]) -> int:
    """把一轮交易时段扫描的评分按 (交易日, 代码) UPSERT 进 scan_archive，返回写入行数。

    signals 为 engine.update + market_tech.annotate 之后的完整列表：
    score=真实盘中异动分，technical=技术面快照（可为 None），composite=综合分。
    同一交易日多轮扫描会覆盖为最后一轮；非交易时段不要调用（调用方判断）。
    """
    rows = []
    for s in signals:
        code = str(s.get("code") or "").strip()
        if not code:
            continue
        tech = s.get("technical") if isinstance(s.get("technical"), dict) else None
        rows.append((
            date,
            code,
            s.get("name", ""),
            updated_at,
            s.get("price"),
            s.get("change_pct"),
            s.get("score"),
            tech.get("score") if tech else None,
            tech.get("as_of") if tech else None,
            s.get("composite"),
            s.get("composite_level"),
        ))
    if not rows:
        return 0
    with connect() as conn:
        conn.executemany(
            "INSERT INTO scan_archive (date, code, name, updated_at, price, change_pct, alert, technical, tech_as_of, composite, level) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(date, code) DO UPDATE SET "
            "name=excluded.name, updated_at=excluded.updated_at, price=excluded.price, "
            "change_pct=excluded.change_pct, alert=excluded.alert, technical=excluded.technical, "
            "tech_as_of=excluded.tech_as_of, composite=excluded.composite, level=excluded.level",
            rows,
        )
    return len(rows)


def load_scan_archive(start: str = "", end: str = "", limit_dates: int = 0) -> list[dict[str, Any]]:
    """读 scan_archive（按 date, code 排序）。start/end 为 YYYY-MM-DD 闭区间；
    limit_dates>0 时只取最近 N 个交易日（便于抽样调试）。"""
    sql = "SELECT * FROM scan_archive"
    clauses, params = [], []
    if start:
        clauses.append("date >= ?")
        params.append(start)
    if end:
        clauses.append("date <= ?")
        params.append(end)
    if limit_dates > 0:
        sql_dates = "SELECT DISTINCT date FROM scan_archive"
        if clauses:
            sql_dates += " WHERE " + " AND ".join(clauses)
        sql_dates += " ORDER BY date DESC LIMIT ?"
        with connect() as conn:
            dates = [r["date"] for r in conn.execute(sql_dates, params + [int(limit_dates)]).fetchall()]
        if not dates:
            return []
        sql += " WHERE date IN (%s)" % ",".join("?" * len(dates))
        params = dates
    elif clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY date, code"
    with connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(row) for row in rows]


def count_scan_archive(date: str = "") -> int:
    sql = "SELECT COUNT(*) AS n FROM scan_archive"
    params: tuple[Any, ...] = ()
    if date:
        sql += " WHERE date = ?"
        params = (date,)
    with connect() as conn:
        row = conn.execute(sql, params).fetchone()
    return int(row["n"]) if row else 0


def prune_scan_archive(keep_days: int = 400) -> int:
    """清理过旧的评分留痕（保留最近 keep_days 个自然日），返回删除行数。"""
    cutoff = (datetime.now() - timedelta(days=int(keep_days))).strftime("%Y-%m-%d")
    with connect() as conn:
        cur = conn.execute("DELETE FROM scan_archive WHERE date < ?", (cutoff,))
        return int(cur.rowcount or 0)
