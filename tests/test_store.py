"""store.prune 清理测试（临时 DB 隔离，不碰真实数据）。"""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from app import store


class TestPruneExplanations(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db = Path(self.tmpdir.name) / "test.db"
        self.connections: list[sqlite3.Connection] = []

        real_connect = store.connect

        @contextmanager
        def tracked_connect():
            conn = real_connect()
            self.connections.append(conn)
            try:
                yield conn
            finally:
                conn.commit()

        self._patcher_db = mock.patch.object(store, "DB_PATH", self.db)
        self._patcher_db.start()
        self._patcher_conn = mock.patch.object(store, "connect", tracked_connect)
        self._patcher_conn.start()
        store.init_db()

    def tearDown(self) -> None:
        self._patcher_conn.stop()
        self._patcher_db.stop()
        for conn in self.connections:
            try:
                conn.close()
            except Exception:
                pass
        self.tmpdir.cleanup()

    def test_prune_removes_old_explanations(self) -> None:
        old = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S")
        with store.connect() as conn:
            conn.execute(
                "INSERT INTO explanations (code, updated_at, payload) VALUES (?, ?, ?)",
                ("OLD001", old, "{}"),
            )
        store.prune(days=7)
        self.assertIsNone(store.get_explanation("OLD001"))

    def test_prune_keeps_recent_explanations(self) -> None:
        store.save_explanation("NEW001", {"summary": "ok"})
        store.prune(days=7)
        self.assertIsNotNone(store.get_explanation("NEW001"))

    def test_prune_cleans_all_tables(self) -> None:
        old = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S")
        with store.connect() as conn:
            conn.execute("INSERT INTO snapshots (ts, code) VALUES (?, ?)", (old, "OLD001"))
            conn.execute(
                "INSERT INTO alerts (ts, code, type, severity) VALUES (?, ?, ?, ?)",
                (old, "OLD001", "t", "低"),
            )
            conn.execute(
                "INSERT INTO explanations (code, updated_at, payload) VALUES (?, ?, ?)",
                ("OLD001", old, "{}"),
            )
        store.prune(days=7)
        with store.connect() as conn:
            counts = {
                "snapshots": conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0],
                "alerts": conn.execute("SELECT COUNT(*) FROM alerts").fetchone()[0],
                "explanations": conn.execute("SELECT COUNT(*) FROM explanations").fetchone()[0],
            }
        self.assertEqual(counts, {"snapshots": 0, "alerts": 0, "explanations": 0})


class TestScanArchive(unittest.TestCase):
    """真实盘中评分留痕表：UPSERT 覆盖、按日读取、清理。"""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db = Path(self.tmpdir.name) / "test.db"
        self.connections: list[sqlite3.Connection] = []
        real_connect = store.connect

        @contextmanager
        def tracked_connect():
            conn = real_connect()
            self.connections.append(conn)
            try:
                yield conn
            finally:
                conn.commit()

        self._p_db = mock.patch.object(store, "DB_PATH", self.db)
        self._p_db.start()
        self._p_conn = mock.patch.object(store, "connect", tracked_connect)
        self._p_conn.start()
        store.init_db()

    def tearDown(self) -> None:
        self._p_conn.stop()
        self._p_db.stop()
        for conn in self.connections:
            try:
                conn.close()
            except Exception:
                pass
        self.tmpdir.cleanup()

    def _signals(self, alert: float, tech_score: float | None = 70.0) -> list[dict]:
        tech = {"score": tech_score, "level": "偏强", "as_of": "2026-12-15", "bars": 120} if tech_score is not None else None
        return [
            {"code": "600519", "name": "贵州茅台", "price": 1500.0, "change_pct": 1.2,
             "score": alert, "technical": tech, "composite": 51.0 if tech else alert, "composite_level": "中性"},
            {"code": "000001", "name": "平安银行", "price": 11.0, "change_pct": -0.5,
             "score": 20.0, "technical": None, "composite": 20.0, "composite_level": "弱"},
        ]

    def test_upsert_keeps_one_row_per_day_per_code(self) -> None:
        n1 = store.save_scan_archive("2026-12-16", "2026-12-16 09:40:00", self._signals(30.0))
        n2 = store.save_scan_archive("2026-12-16", "2026-12-16 14:55:00", self._signals(66.0))
        self.assertEqual((n1, n2), (2, 2))
        rows = store.load_scan_archive()
        self.assertEqual(len(rows), 2)
        by_code = {r["code"]: r for r in rows}
        top = by_code["600519"]
        self.assertEqual(top["alert"], 66.0)           # 后一轮覆盖前一轮
        self.assertEqual(top["updated_at"], "2026-12-16 14:55:00")
        self.assertEqual(top["technical"], 70.0)
        self.assertEqual(top["tech_as_of"], "2026-12-15")   # 技术分来自上一交易日日线
        self.assertEqual(top["composite"], 51.0)
        self.assertEqual(top["level"], "中性")
        bank = by_code["000001"]
        self.assertIsNone(bank["technical"])           # 未覆盖技术面
        self.assertEqual(bank["composite"], 20.0)

    def test_multiple_dates_and_filters(self) -> None:
        store.save_scan_archive("2026-12-15", "2026-12-15 14:55:00", self._signals(40.0))
        store.save_scan_archive("2026-12-16", "2026-12-16 14:55:00", self._signals(50.0))
        store.save_scan_archive("2026-12-17", "2026-12-17 14:55:00", self._signals(60.0))
        self.assertEqual(store.count_scan_archive(), 6)
        self.assertEqual(store.count_scan_archive("2026-12-16"), 2)
        self.assertEqual([r["date"] for r in store.load_scan_archive(start="2026-12-16", end="2026-12-16")],
                         ["2026-12-16", "2026-12-16"])
        recent = store.load_scan_archive(limit_dates=2)
        self.assertEqual(sorted({r["date"] for r in recent}), ["2026-12-16", "2026-12-17"])
        self.assertEqual(len(recent), 4)

    def test_empty_signals_writes_nothing(self) -> None:
        self.assertEqual(store.save_scan_archive("2026-12-16", "2026-12-16 14:55:00", []), 0)
        self.assertEqual(store.count_scan_archive(), 0)

    def test_prune_scan_archive_by_keep_days(self) -> None:
        old_day = (datetime.now() - timedelta(days=500)).strftime("%Y-%m-%d")
        store.save_scan_archive(old_day, old_day + " 14:55:00", self._signals(10.0))
        store.save_scan_archive("2026-12-16", "2026-12-16 14:55:00", self._signals(20.0))
        removed = store.prune_scan_archive(keep_days=400)
        self.assertEqual(removed, 2)
        rows = store.load_scan_archive()
        self.assertEqual({r["date"] for r in rows}, {"2026-12-16"})


if __name__ == "__main__":
    unittest.main()
