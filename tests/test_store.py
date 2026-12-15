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


if __name__ == "__main__":
    unittest.main()
