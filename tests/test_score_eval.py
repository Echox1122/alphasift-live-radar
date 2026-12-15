"""tools/score_eval 测试：面板拼装、统计输出、CLI 落盘（全部用合成日线，不打网络）。"""
from __future__ import annotations

import contextlib
import io
import json
import math
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from app import kline
from tools import score_eval


def rows(n: int, drift: float, amp: float = 0.0, start: date | None = None) -> list[dict]:
    start = start or (date(2025, 1, 1))
    out = []
    for i in range(n):
        px = 10 + drift * i + amp * math.sin(i / 3)
        px = max(px, 1.0)
        out.append({
            "code": "600519", "date": (start + timedelta(days=i)).isoformat(),
            "open": px, "high": px * 1.01, "low": px * 0.99, "close": px,
            "volume": 1000 + 50 * (i % 7), "amount": px * 1e5,
        })
    return out


def fake_loader(table: dict[str, list[dict]]):
    def load(code, limit=None):
        data = table.get(code, [])
        return data[-limit:] if limit else data

    return load


class TestBuildPanel(unittest.TestCase):
    def test_panel_shape_and_columns(self) -> None:
        table = {f"{600000 + i:06d}": rows(80, 0.05 * (i - 2), amp=0.3 * i) for i in range(5)}
        with mock.patch.object(kline, "load_kline", side_effect=fake_loader(table)):
            panel, meta = score_eval.build_panel(list(table), min_bars=40, horizons=(1, 3))
        self.assertEqual(meta["codes"], 5)
        self.assertEqual(meta["rows"], 5 * 80)
        self.assertIn("fwd1", panel.columns)
        self.assertIn("fwd3", panel.columns)
        self.assertIn("tech", panel.columns)
        self.assertEqual(panel["code"].nunique(), 5)
        # 前向收益按各自序列算，每只最后 1 行 fwd1 必为 NaN
        self.assertTrue(math.isnan(panel[panel["code"] == "600000"]["fwd1"].iloc[-1]))

    def test_min_bars_filter_and_start_filter(self) -> None:
        table = {"600000": rows(80, 0.05), "000001": rows(30, 0.05)}
        with mock.patch.object(kline, "load_kline", side_effect=fake_loader(table)):
            panel, meta = score_eval.build_panel(list(table), min_bars=60, start="2025-02-01", horizons=(1,))
        self.assertEqual(meta["codes"], 1)
        self.assertEqual(meta["used_codes"], ["600000"])
        self.assertTrue((panel["date"] >= "2025-02-01").all())

    def test_empty(self) -> None:
        with mock.patch.object(kline, "load_kline", return_value=[]):
            panel, meta = score_eval.build_panel(["600519"], min_bars=60)
        self.assertTrue(panel.empty)
        self.assertEqual(meta["codes"], 0)


class TestRunAndReport(unittest.TestCase):
    def _panel(self):
        table = {f"{600000 + i:06d}": rows(90, 0.02 * (i + 1), amp=0.2 * i) for i in range(12)}
        with mock.patch.object(kline, "load_kline", side_effect=fake_loader(table)):
            panel, meta = score_eval.build_panel(list(table), min_bars=40, horizons=(1,))
        return panel, meta

    def test_run_structure(self) -> None:
        panel, _ = self._panel()
        result = score_eval.run(panel, (1,), min_codes=5)
        self.assertIn("tech|h1", result["tables"])
        self.assertIn("composite|h1", result["tables"])
        self.assertTrue(len(result["ic"]) == 8 * 1)  # 3 分数列 + 5 维度列
        cols = {item["col"] for item in result["ic"]}
        self.assertEqual(cols, set(score_eval.SCORE_COLS) | set(score_eval.DIM_COLS))

    def test_report_contains_sections(self) -> None:
        panel, meta = self._panel()
        result = score_eval.run(panel, (1,), min_codes=5)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            score_eval.print_report(result, meta, panel, (1,))
        text = buf.getvalue()
        self.assertIn("技术面分", text)
        self.assertIn("Rank IC", text)
        self.assertIn("口径与局限", text)
        self.assertIn("不构成任何买卖建议", text)

    def test_main_writes_json(self) -> None:
        table = {f"{600000 + i:06d}": rows(70, 0.03 * (i + 1), amp=0.1 * i) for i in range(12)}
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(kline, "load_kline", side_effect=fake_loader(table)):
            with contextlib.redirect_stdout(io.StringIO()):
                code = score_eval.main(["--codes", ",".join(table), "--min-bars", "40",
                                        "--horizons", "1", "--min-codes", "5", "--out", tmp])
            self.assertEqual(code, 0)
            files = list(Path(tmp).glob("score_eval_*.json"))
            self.assertEqual(len(files), 1)
            payload = json.loads(files[0].read_text(encoding="utf-8"))
        self.assertIn("result", payload)
        self.assertIn("tables", payload["result"])
        self.assertEqual(payload["params"]["horizons"], [1])

    def test_main_without_data_returns_1(self) -> None:
        with mock.patch.object(kline, "load_kline", return_value=[]), \
             contextlib.redirect_stdout(io.StringIO()):
            code = score_eval.main(["--codes", "600519", "--min-bars", "40"])
        self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()
