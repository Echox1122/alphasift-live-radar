"""tools/backfill 测试：断点续传、限速、失败隔离、汇总与 CLI。"""
from __future__ import annotations

import contextlib
import io
import unittest
from datetime import date, timedelta
from unittest import mock

from app import kline
from tools import backfill


def rows_back(n: int, end: date | None = None) -> list[dict]:
    end = end or date.today()
    out = []
    for i in range(n):
        d = (end - timedelta(days=n - 1 - i)).isoformat()
        out.append({"code": "600519", "date": d, "open": 10, "high": 11, "low": 9,
                    "close": 10.5, "volume": 1000, "amount": 10500})
    return out


class TestParseCodes(unittest.TestCase):
    def test_parse(self) -> None:
        self.assertEqual(backfill._parse_codes("600519, 1，000001"), ["600519", "000001"])
        self.assertEqual(backfill._parse_codes("abc,123,600519,600519"), ["000123", "600519"])
        # --codes-file 常见的每行一个代码（含 CRLF）也要能解析
        self.assertEqual(backfill._parse_codes("600519\r\n000001\n\n300750\n"), ["600519", "000001", "300750"])


class TestPickCodes(unittest.TestCase):
    def test_deterministic_even_sampling(self) -> None:
        fake = [{"code": f"{i:06d}", "name": f"股{i}"} for i in range(100)]
        fake[10]["name"] = "ST某某"
        fake[20]["name"] = "某某退"
        with mock.patch("app.universe.get_universe", return_value=fake):
            codes = backfill.pick_codes_from_universe(10)
        self.assertEqual(len(codes), 10)
        self.assertNotIn(fake[10]["code"], codes)   # 剔除 ST
        self.assertNotIn(fake[20]["code"], codes)   # 剔除退市
        with mock.patch("app.universe.get_universe", return_value=fake):
            again = backfill.pick_codes_from_universe(10)
        self.assertEqual(codes, again)              # 确定性

    def test_n_larger_than_pool(self) -> None:
        fake = [{"code": "000001", "name": "平安银行"}]
        with mock.patch("app.universe.get_universe", return_value=fake):
            self.assertEqual(backfill.pick_codes_from_universe(5), ["000001"])


class TestPlan(unittest.TestCase):
    def test_skip_fresh_enough(self) -> None:
        local = {"600519": rows_back(150), "000001": rows_back(50), "300750": []}

        def fake_load(code, limit=None):
            return local[code]

        with mock.patch.object(kline, "load_kline", side_effect=fake_load):
            todo, skipped = backfill.plan(["600519", "000001", "300750"], min_bars=120, fresh_days=5, days=150)
        self.assertEqual(skipped, ["600519"])
        self.assertEqual(todo, ["000001", "300750"])

    def test_short_history_is_not_skipped(self) -> None:
        """本地只有 150 天、现在要 400 天：根数够也新鲜，但历史不够长，必须重拉。"""
        local = {"600519": rows_back(150)}
        with mock.patch.object(kline, "load_kline", side_effect=lambda code, limit=None: local[code]):
            todo, skipped = backfill.plan(["600519"], min_bars=120, fresh_days=5, days=400)
        self.assertEqual(todo, ["600519"])
        self.assertEqual(skipped, [])

    def test_stale_rows_are_not_skipped(self) -> None:
        old = rows_back(150, end=date.today() - timedelta(days=30))
        with mock.patch.object(kline, "load_kline", return_value=old):
            todo, skipped = backfill.plan(["600519"], min_bars=120, fresh_days=5)
        self.assertEqual(todo, ["600519"])
        self.assertEqual(skipped, [])

    def test_force_ignores_cache(self) -> None:
        with mock.patch.object(kline, "load_kline", return_value=rows_back(150)) as loader:
            todo, skipped = backfill.plan(["600519"], force=True, days=150)
        self.assertEqual(todo, ["600519"])
        self.assertEqual(skipped, [])
        loader.assert_not_called()


class TestBackfill(unittest.TestCase):
    def test_success_failure_and_sleep(self) -> None:
        sleeps: list[float] = []
        added = {"600519": 5, "000001": 0, "300750": 3}

        def fake_update(code, source="auto", lookback_days=400, full=False):
            return added[code]

        with mock.patch.object(backfill, "plan", return_value=(["600519", "000001", "300750"], [])), \
             mock.patch.object(kline, "update_kline", side_effect=fake_update), \
             mock.patch.object(kline, "load_kline", return_value=[]):
            res = backfill.backfill(["600519", "000001", "300750"], interval=0.5, sleep=sleeps.append)
        self.assertEqual(res["ok"], 2)                 # 600519 / 300750 成功
        self.assertEqual(res["rows"], 8)
        self.assertEqual([f["code"] for f in res["failed"]], ["000001"])
        self.assertEqual(sleeps, [0.5, 0.5])           # 3 只之间睡 2 次，最后一只后不睡

    def test_zero_new_but_local_exists_is_ok(self) -> None:
        with mock.patch.object(backfill, "plan", return_value=(["600519"], [])), \
             mock.patch.object(kline, "update_kline", return_value=0), \
             mock.patch.object(kline, "load_kline", return_value=[{"date": "2026-12-15"}]):
            res = backfill.backfill(["600519"], interval=0)
        self.assertEqual(res["ok"], 1)
        self.assertEqual(res["failed"], [])

    def test_exception_isolated(self) -> None:
        def fake_update(code, source="auto", lookback_days=400, full=False):
            if code == "000001":
                raise RuntimeError("boom")
            return 2

        with mock.patch.object(backfill, "plan", return_value=(["600519", "000001"], [])), \
             mock.patch.object(kline, "update_kline", side_effect=fake_update):
            res = backfill.backfill(["600519", "000001"], interval=0)
        self.assertEqual(res["ok"], 1)
        self.assertEqual(res["failed"][0]["code"], "000001")
        self.assertIn("boom", res["failed"][0]["error"])

    def test_resume_second_run_skips(self) -> None:
        local: dict[str, list[dict]] = {"600519": [], "000001": []}

        def fake_load(code, limit=None):
            data = local[code]
            return data[-limit:] if limit else data

        def fake_update(code, source="auto", lookback_days=400, full=False):
            local[code] = rows_back(150)
            return 150

        with mock.patch.object(kline, "load_kline", side_effect=fake_load), \
             mock.patch.object(kline, "update_kline", side_effect=fake_update):
            first = backfill.backfill(["600519", "000001"], interval=0, days=150)
            second = backfill.backfill(["600519", "000001"], interval=0, days=150)
        self.assertEqual((first["todo"], first["ok"]), (2, 2))
        self.assertEqual((second["todo"], second["skipped"], second["ok"]), (0, 2, 0))


class TestMain(unittest.TestCase):
    def test_main_runs_and_prints_summary(self) -> None:
        with mock.patch.object(backfill, "plan", return_value=(["600519"], [])), \
             mock.patch.object(kline, "update_kline", return_value=10):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = backfill.main(["--codes", "600519", "--interval", "0", "--quiet"])
        self.assertEqual(code, 0)
        text = buf.getvalue()
        self.assertIn("完成", text)
        self.assertIn("成功 1 只", text)

    def test_main_requires_codes(self) -> None:
        with self.assertRaises(SystemExit):
            with contextlib.redirect_stderr(io.StringIO()):
                backfill.main([])


if __name__ == "__main__":
    unittest.main()
