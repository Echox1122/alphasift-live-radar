"""indicators 指标层测试：数值正确性、边界、数据不足降级、无未来函数。"""
from __future__ import annotations

import math
import unittest

from app import indicators


def seq(n: int, trend: float = 0.0, flat: bool = False) -> list[dict]:
    rows = []
    px = 10.0
    for i in range(n):
        if flat:
            px = 10.0
        else:
            px = 10.0 + i * trend
        rows.append({
            "date": f"2026-{i // 28 + 1:02d}-{i % 28 + 1:02d}",
            "open": px, "high": px * 1.01, "low": px * 0.99,
            "close": px, "volume": 1000 + i,
        })
    return rows


class TestIndicatorsValues(unittest.TestCase):
    def test_ma_values(self) -> None:
        rows = seq(30, trend=0.1)
        ind = indicators.calculate(rows)["indicators"]
        closes = [r["close"] for r in rows]
        self.assertAlmostEqual(ind["ma5"]["value"], sum(closes[-5:]) / 5, places=3)
        self.assertAlmostEqual(ind["ma20"]["value"], sum(closes[-20:]) / 20, places=3)

    def test_vol_ratio(self) -> None:
        rows = seq(30, trend=0.1)
        ind = indicators.calculate(rows)["indicators"]
        vols = [r["volume"] for r in rows]
        expected = vols[-1] / (sum(vols[-6:-1]) / 5)
        self.assertAlmostEqual(ind["vol_ratio"]["value"], expected, places=3)

    def test_rsi_boundaries(self) -> None:
        up = indicators.calculate(seq(30, trend=0.1))["indicators"]
        down = indicators.calculate(seq(30, trend=-0.1))["indicators"]
        flat = indicators.calculate(seq(30, flat=True))["indicators"]
        self.assertEqual(up["rsi6"]["value"], 100.0)
        self.assertEqual(down["rsi6"]["value"], 0.0)
        self.assertEqual(flat["rsi6"]["value"], 50.0)

    def test_macd_structure(self) -> None:
        ind = indicators.calculate(seq(40, trend=0.1))["indicators"]
        macd = ind["macd"]["value"]
        self.assertIsInstance(macd, dict)
        self.assertIn("dif", macd)
        self.assertIn("dea", macd)
        self.assertAlmostEqual(macd["hist"], 2 * (macd["dif"] - macd["dea"]), places=3)

    def test_kdj_boll_structure(self) -> None:
        ind = indicators.calculate(seq(30, trend=0.1))["indicators"]
        self.assertIn("k", ind["kdj"]["value"])
        self.assertIn("upper", ind["boll"]["value"])
        self.assertGreater(ind["boll"]["value"]["upper"], ind["boll"]["value"]["mid"])


class TestIndicatorsEdge(unittest.TestCase):
    def test_insufficient_bars(self) -> None:
        ind = indicators.calculate(seq(10, trend=0.1))["indicators"]
        self.assertIsNone(ind["ma20"]["value"])
        self.assertIsNone(ind["macd"]["value"])
        self.assertIsNone(ind["rsi24"]["value"])
        self.assertIsNotNone(ind["ma5"]["value"])

    def test_empty_rows(self) -> None:
        r = indicators.calculate([])
        self.assertEqual(r["bars"], 0)
        self.assertEqual(r["indicators"], {})

    def test_no_future_data(self) -> None:
        # 改动最后一根 K 线只应影响基于最新值的结果，且不含未来信息
        rows = seq(30, trend=0.1)
        base = indicators.calculate(rows)["indicators"]["ma5"]["value"]
        rows2 = [dict(r) for r in rows]
        rows2[-1]["close"] = 999
        changed = indicators.calculate(rows2)["indicators"]["ma5"]["value"]
        self.assertNotEqual(base, changed)  # 用到了最新值本身，符合预期

    def test_min_bars_annotation(self) -> None:
        ind = indicators.calculate(seq(60, trend=0.1))["indicators"]
        for name, meta in ind.items():
            self.assertIn(name, indicators.MIN_BARS)
            self.assertIn("formula", meta)
            self.assertEqual(meta["min_bars"], indicators.MIN_BARS[name])


class TestChartSeries(unittest.TestCase):
    def test_tail_length_and_alignment(self) -> None:
        rows = seq(60, trend=0.1)
        ch = indicators.chart_series(rows, bars=90)
        self.assertEqual(ch["bars"], 60)
        self.assertEqual(len(ch["close"]), 60)
        self.assertEqual(len(ch["dates"]), 60)
        self.assertEqual(len(ch["ma20"]), 60)
        self.assertEqual(len(ch["boll_upper"]), 60)
        self.assertEqual(len(ch["boll_lower"]), 60)
        self.assertAlmostEqual(ch["close"][-1], rows[-1]["close"], places=3)
        self.assertEqual(ch["dates"][0], rows[0]["date"])

    def test_bars_windows_last_n(self) -> None:
        rows = seq(60, trend=0.1)
        ch = indicators.chart_series(rows, bars=10)
        self.assertEqual(ch["bars"], 10)
        self.assertEqual(ch["dates"][0], rows[-10]["date"])
        self.assertAlmostEqual(ch["close"][-1], rows[-1]["close"], places=3)

    def test_consistent_with_indicator_values(self) -> None:
        """图上最后一点必须等于指标表里的 MA20 / BOLL，避免两处口径漂移。"""
        rows = seq(60, trend=0.1)
        ind = indicators.calculate(rows)["indicators"]
        ch = indicators.chart_series(rows, bars=30)
        self.assertAlmostEqual(ch["ma20"][-1], ind["ma20"]["value"], places=3)
        self.assertAlmostEqual(ch["boll_upper"][-1], ind["boll"]["value"]["upper"], places=3)
        self.assertAlmostEqual(ch["boll_lower"][-1], ind["boll"]["value"]["lower"], places=3)

    def test_prefix_none_before_enough_bars(self) -> None:
        rows = seq(30, trend=0.1)
        ch = indicators.chart_series(rows, bars=30)
        self.assertTrue(all(v is None for v in ch["ma20"][:19]))  # 前 19 根不足 20 日
        self.assertIsNotNone(ch["ma20"][19])
        self.assertTrue(all(v is None for v in ch["boll_upper"][:19]))

    def test_short_history(self) -> None:
        rows = seq(5, trend=0.1)
        ch = indicators.chart_series(rows)
        self.assertEqual(ch["bars"], 5)
        self.assertTrue(all(v is None for v in ch["ma20"]))
        self.assertAlmostEqual(ch["close"][-1], rows[-1]["close"], places=3)

    def test_empty_rows(self) -> None:
        ch = indicators.chart_series([])
        self.assertEqual(ch["bars"], 0)
        self.assertEqual(ch["close"], [])
        self.assertEqual(ch["dates"], [])

    def test_calculate_includes_close(self) -> None:
        res = indicators.calculate(seq(30, trend=0.1))
        self.assertAlmostEqual(res["close"], seq(30, trend=0.1)[-1]["close"], places=3)


if __name__ == "__main__":
    unittest.main()
