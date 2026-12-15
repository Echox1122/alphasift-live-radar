"""kline 数据层测试：清洗、缓存、降级（隔离 DB 与数据源）。"""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from app import kline


def mkrow(d: str, o: float, h: float, l: float, c: float, v: float = 1000,
          code: str = "600519") -> dict:
    return {"code": code, "date": d, "open": o, "high": h, "low": l, "close": c,
            "volume": v, "amount": v * c}


class TestCleanKline(unittest.TestCase):
    def test_filters_bad_rows(self) -> None:
        rows = [
            mkrow("2026-01-01", 10, 11, 9, 10.5),
            mkrow("2026-01-02", 10, 8, 9, 10.5),   # high < low，脏
            mkrow("2026-01-03", -1, 11, 9, 10.5),  # 负价格
            mkrow("2030-01-01", 10, 11, 9, 10.5),  # 未来日期
            mkrow("2026-01-01", 10, 11, 9, 10.6),  # 重复日期，保留先出现者
        ]
        out = kline.clean_kline(rows, "600519", today="2026-12-15")
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["date"], "2026-01-01")
        self.assertEqual(out[0]["close"], 10.5)

    def test_empty(self) -> None:
        self.assertEqual(kline.clean_kline([], "600519"), [])


class TestKlineCache(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "kline.db"
        self.connections: list[sqlite3.Connection] = []
        real_connect = kline._connect

        @contextmanager
        def tracked():
            conn = real_connect()
            self.connections.append(conn)
            try:
                yield conn
            finally:
                conn.commit()

        self.patcher_db = mock.patch.object(kline, "DB_PATH", self.db)
        self.patcher_db.start()
        self.patcher_conn = mock.patch.object(kline, "_connect", tracked)
        self.patcher_conn.start()
        kline.init_kline_table()

    def tearDown(self) -> None:
        self.patcher_conn.stop()
        self.patcher_db.stop()
        for conn in self.connections:
            try:
                conn.close()
            except Exception:
                pass
        self.tmp.cleanup()

    def test_save_load_upsert(self) -> None:
        base = date(2026, 1, 1)
        rows = [mkrow((base + timedelta(days=i)).isoformat(), 10, 11, 9, 10 + i * 0.1) for i in range(50)]
        n = kline.save_kline(rows)
        self.assertEqual(n, 50)
        self.assertEqual(kline.latest_date("600519"), rows[-1]["date"])
        loaded = kline.load_kline("600519")
        self.assertEqual(len(loaded), 50)
        self.assertEqual(loaded[0]["date"], rows[0]["date"])

        kline.save_kline([mkrow(rows[0]["date"], 10, 11, 9, 99)])
        self.assertEqual(len(kline.load_kline("600519")), 50)
        self.assertEqual(kline.load_kline("600519")[0]["close"], 99)

    def test_get_kline_offline_no_datasource(self) -> None:
        base = date.today() - timedelta(days=5)
        rows = [mkrow((base + timedelta(days=i)).isoformat(), 10, 11, 9, 10 + i * 0.1) for i in range(40)]
        kline.save_kline(rows)
        result = kline.get_kline("600519", min_bars=35, allow_network=False)
        self.assertEqual(result["bars"], 40)
        self.assertTrue(result["enough"])
        self.assertIn("离线", result["note"])

    def test_get_kline_recomputes_fresh_after_update(self) -> None:
        """空缓存联网拉取后，fresh 应按更新后的最后一根K线重算，不能再是 False。"""
        today = date.today()
        fake = [mkrow((today - timedelta(days=i)).isoformat(), 10, 11, 9, 10.2)
                for i in range(9, -1, -1)]
        with mock.patch.object(kline, "fetch_akshare", return_value=fake), \
             mock.patch.object(kline, "fetch_baostock", side_effect=RuntimeError("unused")):
            result = kline.get_kline("600519", min_bars=5)
        self.assertEqual(result["bars"], 10)
        self.assertTrue(result["fresh"])
        self.assertEqual(result["source"], "updated")
        self.assertIn("已更新", result["note"])

    def test_update_kline_datasource_unavailable_degrades(self) -> None:
        with mock.patch.object(kline, "fetch_akshare", side_effect=RuntimeError("no akshare")), \
             mock.patch.object(kline, "fetch_baostock", side_effect=RuntimeError("no baostock")):
            self.assertEqual(kline.update_kline("600519"), 0)

    def test_update_kline_uses_available_source(self) -> None:
        fake = [mkrow("2026-12-01", 10, 11, 9, 10.5), mkrow("2026-12-02", 10, 11, 9, 10.8)]
        with mock.patch.object(kline, "fetch_akshare", return_value=fake):
            n = kline.update_kline("600519", source="akshare")
        self.assertEqual(n, 2)
        self.assertEqual(kline.latest_date("600519"), "2026-12-02")


class TestAkshareCompat(unittest.TestCase):
    def test_prefers_new_hist_em_api(self) -> None:
        """akshare>=1.20.46 更名后应优先调用 stock_zh_a_hist_em。"""
        import sys
        import types
        import pandas as pd
        calls = []

        def fake_new(**kw):
            calls.append(kw)
            return pd.DataFrame()

        mod = types.SimpleNamespace(stock_zh_a_hist_em=fake_new, stock_zh_a_hist=lambda **kw: (_ for _ in ()).throw(AssertionError("不应调用旧名")))
        with mock.patch.dict(sys.modules, {"akshare": mod}):
            kline.fetch_akshare("600519", "2025-10-01", "2026-12-15")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["adjust"], "qfq")

    def test_falls_back_to_old_api(self) -> None:
        import sys
        import types
        import pandas as pd
        calls = []

        def fake_old(**kw):
            calls.append(kw)
            return pd.DataFrame()

        mod = types.SimpleNamespace(stock_zh_a_hist=fake_old)  # 只有旧名
        with mock.patch.dict(sys.modules, {"akshare": mod}):
            kline.fetch_akshare("600519", "2025-10-01", "2026-12-15")
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
