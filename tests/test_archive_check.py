"""tools/archive_check 测试：交易日历、留痕按日汇总、漏记检测与 CLI（不联网、不碰真实 DB）。"""
from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from tools import archive_check


def _rows(day: str, n: int = 3, hhmm: str = "14:55", tech: int = 1) -> list[dict]:
    out = []
    for i in range(n):
        out.append({
            "date": day, "code": f"{600000 + i:06d}", "updated_at": f"{day} {hhmm}:00",
            "alert": 20.0 + i, "technical": 70.0 if i < tech else None,
            "composite": 30.0 + i, "level": "中性",
        })
    return out


class TestCalendar(unittest.TestCase):
    def test_trading_days_skips_weekend_and_holiday(self) -> None:
        # 2026-12-31(四) 开市，2027-01-01(五) 元旦休市，1/2、1/3 周末，1/4(一) 开市
        self.assertEqual(archive_check.trading_days("2026-12-31", "2027-01-04"),
                         ["2026-12-31", "2027-01-04"])

    def test_trading_days_empty_when_reversed(self) -> None:
        self.assertEqual(archive_check.trading_days("2026-12-16", "2026-12-15"), [])

    def test_default_end(self) -> None:
        self.assertEqual(archive_check.default_end(datetime(2026, 12, 16, 10, 0)), "2026-12-15")   # 盘中不含今天
        self.assertEqual(archive_check.default_end(datetime(2026, 12, 16, 15, 30)), "2026-12-16")  # 收盘后含今天
        self.assertEqual(archive_check.default_end(datetime(2026, 12, 21, 9, 0)), "2026-12-18")    # 周一盘前→上周五
        self.assertEqual(archive_check.default_end(datetime(2027, 1, 2, 10, 0)), "2026-12-31")    # 跳过元旦假期


class TestSummarize(unittest.TestCase):
    def test_normal_day(self) -> None:
        days = archive_check.summarize(_rows("2026-12-15", n=4, tech=2))
        self.assertEqual(len(days), 1)
        d = days[0]
        self.assertEqual((d["date"], d["rows"], d["tech"]), ("2026-12-15", 4, 2))
        self.assertEqual(d["last_at"], "2026-12-15 14:55:00")
        self.assertEqual(d["flags"], [])
        self.assertTrue(d["ok"])

    def test_late_cutoff_flags(self) -> None:
        days = archive_check.summarize(_rows("2026-12-15", hhmm="10:30"))
        self.assertEqual(days[0]["flags"], ["末轮偏早"])
        self.assertFalse(days[0]["ok"])

    def test_ongoing_day_not_flagged(self) -> None:
        days = archive_check.summarize(_rows("2026-12-16", hhmm="10:00"), today="2026-12-16",
                                       now_time="10:03:00")
        self.assertEqual(days[0]["flags"], ["进行中"])
        self.assertTrue(days[0]["ok"])

    def test_ongoing_stale_since_last_scan(self) -> None:
        days = archive_check.summarize(_rows("2026-12-16", hhmm="09:40"), today="2026-12-16",
                                       now_time="10:03:00")
        self.assertEqual(days[0]["flags"], ["进行中", "盘中停更"])
        self.assertFalse(days[0]["ok"])

    def test_min_rows_and_sorted(self) -> None:
        rows = _rows("2026-12-15", n=2) + _rows("2026-12-14", n=5)
        days = archive_check.summarize(rows, min_rows=4)
        self.assertEqual([d["date"] for d in days], ["2026-12-14", "2026-12-15"])
        self.assertEqual(days[0]["flags"], [])
        self.assertEqual(days[1]["flags"], ["行数偏少"])


class TestRunCheck(unittest.TestCase):
    def test_missing_detected(self) -> None:
        rows = _rows("2026-12-14") + _rows("2026-12-15")
        res = archive_check.run_check(rows, start="2026-12-14", end="2026-12-16",
                                      now=datetime(2026, 12, 16, 15, 30))
        self.assertEqual(res["expected"], 3)
        self.assertEqual(res["covered"], 2)
        self.assertEqual(res["missing"], ["2026-12-16"])
        self.assertEqual(res["issues"], 1)

    def test_all_good(self) -> None:
        rows = _rows("2026-12-14") + _rows("2026-12-15") + _rows("2026-12-16")
        res = archive_check.run_check(rows, start="2026-12-14", end="2026-12-16",
                                      now=datetime(2026, 12, 16, 15, 30))
        self.assertEqual(res["issues"], 0)
        self.assertEqual(res["missing"], [])


class TestMain(unittest.TestCase):
    def test_no_archive_returns_1(self) -> None:
        buf = io.StringIO()
        with mock.patch.object(archive_check.store, "load_scan_archive", return_value=[]), \
             contextlib.redirect_stdout(buf):
            code = archive_check.main([])
        self.assertEqual(code, 1)
        self.assertIn("盘中留痕", buf.getvalue())

    def test_main_reports_table_and_missing(self) -> None:
        rows = _rows("2026-12-01") + _rows("2026-12-02")
        buf = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "check.json"
            with mock.patch.object(archive_check.store, "load_scan_archive", return_value=rows), \
                 contextlib.redirect_stdout(buf):
                code = archive_check.main(["--start", "2026-12-01", "--end", "2026-12-03",
                                           "--json", str(out), "--strict"])
            payload = json.loads(out.read_text(encoding="utf-8"))
        text = buf.getvalue()
        self.assertEqual(code, 1)                      # 12-03 漏记 → --strict 返回 1
        self.assertIn("漏记交易日：2026-12-03", text)
        self.assertEqual(payload["missing"], ["2026-12-03"])
        self.assertEqual([d["date"] for d in payload["days"]], ["2026-12-01", "2026-12-02"])
        self.assertEqual(text.count("正常"), 2)

    def test_main_all_good_exit_0(self) -> None:
        rows = _rows("2026-12-01") + _rows("2026-12-02") + _rows("2026-12-03")
        buf = io.StringIO()
        with mock.patch.object(archive_check.store, "load_scan_archive", return_value=rows), \
             contextlib.redirect_stdout(buf):
            code = archive_check.main(["--start", "2026-12-01", "--end", "2026-12-03", "--strict"])
        self.assertEqual(code, 0)
        self.assertIn("检查通过", buf.getvalue())
        self.assertIn("应有交易日 3 个，已留痕 3 个", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
