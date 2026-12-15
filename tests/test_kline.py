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

    def test_update_kline_full_ignores_local_last_date(self) -> None:
        """full=True 要按 lookback_days 整段重拉（补更早的年份），默认增量仍从最后一根次日开始。"""
        base = date.today() - timedelta(days=10)
        rows = [mkrow((base + timedelta(days=i)).isoformat(), 10, 11, 9, 10.5) for i in range(5)]
        kline.save_kline(rows)
        calls: list[tuple[str, str]] = []

        def fake_ak(code, start, end):
            calls.append((start, end))
            return [mkrow((date.today() - timedelta(days=1)).isoformat(), 10, 11, 9, 10.9)]

        with mock.patch.object(kline, "fetch_akshare", side_effect=fake_ak):
            n = kline.update_kline("600519", source="akshare", lookback_days=400, full=True)
        self.assertEqual(n, 1)
        self.assertLessEqual(calls[0][0], (date.today() - timedelta(days=390)).isoformat())

        calls.clear()
        with mock.patch.object(kline, "fetch_akshare", side_effect=fake_ak):
            kline.update_kline("600519", source="akshare", lookback_days=400)
        self.assertEqual(calls[0][0], date.today().isoformat())  # 最后一根是昨天，增量从今天开始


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


class _FakeResultSet:
    """模拟 baostock 的 ResultData：next() 迭代 + fields/get_row_data。"""

    def __init__(self, rows: list[list[str]], error_code: str = "0") -> None:
        self.fields = ["date", "open", "high", "low", "close", "volume", "amount"]
        self._rows = rows
        self._i = -1
        self.error_code = error_code
        self.error_msg = ""

    def next(self) -> bool:
        self._i += 1
        return self._i < len(self._rows)

    def get_row_data(self) -> list[str]:
        return self._rows[self._i]


class _FakeBaostock:
    """假 baostock 模块：统计 login/logout 次数，可注入查询异常或空结果。"""

    def __init__(self, fail_first: bool = False, error_code: str = "0") -> None:
        self.logins = 0
        self.logouts = 0
        self.queries = 0
        self.fail_first = fail_first
        self.error_code = error_code

    def login(self):
        self.logins += 1
        return type("LG", (), {"error_code": "0", "error_msg": ""})()

    def logout(self):
        self.logouts += 1
        return type("LG", (), {"error_code": "0", "error_msg": ""})()

    def query_history_k_data_plus(self, *args, **kwargs):
        self.queries += 1
        if self.fail_first and self.queries == 1:
            raise ConnectionError("socket closed")
        return _FakeResultSet([["2026-12-01", "10", "11", "9", "10.5", "1000", "10500"]],
                              error_code=self.error_code)


class TestMarketPrefix(unittest.TestCase):
    def test_prefixes(self) -> None:
        from app.universe import market_prefix
        cases = {"600519": "sh", "900901": "sh", "000001": "sz", "300750": "sz",
                 "430047": "bj", "830799": "bj", "920006": "bj"}
        for code, want in cases.items():
            self.assertEqual(market_prefix(code), want, code)


class TestBaostockSession(unittest.TestCase):
    def setUp(self) -> None:
        kline._BS_STATE["logged_in"] = False

    def tearDown(self) -> None:
        kline._BS_STATE["logged_in"] = False

    def test_login_once_across_calls(self) -> None:
        import sys
        fake = _FakeBaostock()
        with mock.patch.dict(sys.modules, {"baostock": fake}):
            r1 = kline.fetch_baostock("600519", "2026-11-01", "2026-12-15")
            r2 = kline.fetch_baostock("000001", "2026-11-01", "2026-12-15")
        self.assertEqual(len(r1), 1)
        self.assertEqual(len(r2), 1)
        self.assertEqual(fake.logins, 1)   # 两次查询只登录一次
        self.assertEqual(fake.logouts, 0)  # 中间不登出，保持会话
        self.assertEqual(fake.queries, 2)

    def test_relogin_and_retry_on_failure(self) -> None:
        import sys
        fake = _FakeBaostock(fail_first=True)
        with mock.patch.dict(sys.modules, {"baostock": fake}):
            rows = kline.fetch_baostock("600519", "2026-11-01", "2026-12-15")
        self.assertEqual(len(rows), 1)
        self.assertEqual(fake.logins, 2)   # 首次失败后重登重试
        self.assertEqual(fake.queries, 2)

    def test_raises_after_two_failures(self) -> None:
        import sys

        class AlwaysFail(_FakeBaostock):
            def query_history_k_data_plus(self, *a, **k):
                self.queries += 1
                raise ConnectionError("always down")

        fake = AlwaysFail()
        with mock.patch.dict(sys.modules, {"baostock": fake}):
            with self.assertRaises(ConnectionError):
                kline.fetch_baostock("600519", "2026-11-01", "2026-12-15")
        self.assertEqual(fake.logins, 2)
        self.assertFalse(kline._BS_STATE["logged_in"])

    def test_error_code_raises(self) -> None:
        import sys
        fake = _FakeBaostock(error_code="10001")
        with mock.patch.dict(sys.modules, {"baostock": fake}):
            with self.assertRaises(RuntimeError):
                kline.fetch_baostock("600519", "2026-11-01", "2026-12-15")

    def test_bse_920_and_b_shares_prefix(self) -> None:
        import sys
        seen: list[str] = []

        class Recorder(_FakeBaostock):
            def query_history_k_data_plus(self, *a, **k):
                seen.append(a[0])
                return super().query_history_k_data_plus(*a, **k)

        fake = Recorder()
        with mock.patch.dict(sys.modules, {"baostock": fake}):
            for code in ("920006", "430047", "900901", "600519", "000001"):
                kline.fetch_baostock(code, "2026-11-01", "2026-12-15")
        self.assertEqual(seen, ["bj.920006", "bj.430047", "sh.900901", "sh.600519", "sz.000001"])

    def test_close_baostock_logs_out_once(self) -> None:
        import sys
        fake = _FakeBaostock()
        with mock.patch.dict(sys.modules, {"baostock": fake}):
            kline.fetch_baostock("600519", "2026-11-01", "2026-12-15")
            kline.close_baostock()
            kline.close_baostock()  # 幂等
        self.assertEqual(fake.logouts, 1)
        self.assertFalse(kline._BS_STATE["logged_in"])


class TestPrefetch(unittest.TestCase):
    def test_dedupe_truncate_and_count(self) -> None:
        calls = []

        def fake_update(code, source="auto", lookback_days=400):
            calls.append(code)
            return 5 if code != "000001" else 0

        with mock.patch.object(kline, "update_kline", side_effect=fake_update), \
             mock.patch.object(kline, "load_kline", return_value=[]):
            res = kline.prefetch(["600519", "600519", "000001", "300750", "abc", "123"], limit=2)
        self.assertEqual(calls, ["600519", "000001"])  # 去重 + 过滤非法 + 截断
        self.assertEqual(res["requested"], 2)
        self.assertEqual(res["ok"], 1)          # 600519 有更新
        self.assertEqual(res["rows"], 5)
        self.assertEqual([f["code"] for f in res["failed"]], ["000001"])
        self.assertTrue(res["truncated"])

    def test_zero_update_but_cache_exists_counts_ok(self) -> None:
        with mock.patch.object(kline, "update_kline", return_value=0), \
             mock.patch.object(kline, "load_kline", return_value=[{"date": "2026-12-15"}]):
            res = kline.prefetch(["600519"])
        self.assertEqual(res["ok"], 1)
        self.assertEqual(res["failed"], [])
        self.assertEqual(res["rows"], 0)

    def test_limit_clamped(self) -> None:
        with mock.patch.object(kline, "update_kline", return_value=1):
            res = kline.prefetch(["600519"], limit=0)  # 0 → 夹到 1
        self.assertEqual(res["requested"], 1)
        with mock.patch.object(kline, "update_kline", return_value=1):
            big = [f"{i:06d}" for i in range(60)]
            res2 = kline.prefetch(big, limit=999)  # 上限 50
        self.assertEqual(res2["requested"], 50)

    def test_exception_on_one_code_does_not_abort(self) -> None:
        def fake_update(code, source="auto", lookback_days=400):
            if code == "000001":
                raise RuntimeError("network down")
            return 3

        with mock.patch.object(kline, "update_kline", side_effect=fake_update):
            res = kline.prefetch(["600519", "000001", "300750"])
        self.assertEqual(res["ok"], 2)
        self.assertEqual(res["rows"], 6)
        self.assertEqual(len(res["failed"]), 1)
        self.assertIn("network down", res["failed"][0]["error"])


if __name__ == "__main__":
    unittest.main()
