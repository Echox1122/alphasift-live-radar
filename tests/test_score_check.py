"""score_check 测试：前向收益、分档统计、单调性判定、横截面 Rank IC。"""
from __future__ import annotations

import math
import unittest

import pandas as pd

from app import score_check as sc


def mk_panel(scores: list[float], fwd1: list[float], codes: list[str] | None = None,
             date: str = "2026-12-15") -> pd.DataFrame:
    n = len(scores)
    codes = codes or [f"{600000 + i:06d}" for i in range(n)]
    return pd.DataFrame({
        "date": [date] * n, "code": codes, "tech": scores, "fwd1": fwd1,
    })


class TestForwardReturns(unittest.TestCase):
    def test_basic(self) -> None:
        df = pd.DataFrame({"close": [10.0, 11.0, 12.0, 13.0]})
        out = sc.forward_returns(df, (1, 2))
        self.assertAlmostEqual(out["fwd1"].iloc[0], 10.0, places=4)
        self.assertAlmostEqual(out["fwd1"].iloc[1], (12.0 / 11.0 - 1) * 100, places=4)
        self.assertTrue(math.isnan(out["fwd1"].iloc[-1]))
        self.assertAlmostEqual(out["fwd2"].iloc[0], 20.0, places=4)
        self.assertTrue(math.isnan(out["fwd2"].iloc[2]))


class TestLevelTable(unittest.TestCase):
    def test_group_stats_and_order(self) -> None:
        # 强档 3 个样本收益 +3/+2/-1 → 均值 1.333 胜率 66.7
        panel = mk_panel(
            [82.0, 85.0, 77.0, 65.0, 62.0, 48.0, 30.0, 22.0],
            [3.0, 2.0, -1.0, 1.0, 0.5, 0.0, -1.0, -2.0],
        )
        table = sc.level_table(panel, "tech", 1, min_n=1)
        self.assertEqual([r["level"] for r in table], ["强", "偏强", "中性", "偏弱", "弱"])
        strong = table[0]
        self.assertEqual(strong["n"], 3)
        self.assertAlmostEqual(strong["mean"], 1.333, places=2)
        self.assertEqual(strong["win_rate"], 66.7)
        self.assertEqual(table[-1]["level"], "弱")
        self.assertAlmostEqual(table[-1]["mean"], -2.0, places=3)

    def test_min_n_filters_buckets(self) -> None:
        panel = mk_panel([82.0, 85.0, 48.0], [1.0, 2.0, 0.0])
        table = sc.level_table(panel, "tech", 1, min_n=2)
        self.assertEqual([r["level"] for r in table], ["强"])  # 中性只有 1 个样本被过滤

    def test_missing_columns_or_data(self) -> None:
        self.assertEqual(sc.level_table(pd.DataFrame(), "tech", 1), [])
        panel = mk_panel([80.0], [float("nan")])
        self.assertEqual(sc.level_table(panel, "tech", 1, min_n=1), [])

    def test_monotonicity(self) -> None:
        dec = [{"mean": 2.0}, {"mean": 1.0}, {"mean": 0.0}, {"mean": -1.0}]
        inc = [{"mean": -1.0}, {"mean": 0.0}, {"mean": 1.0}]
        mixed = [{"mean": 2.0}, {"mean": -1.0}, {"mean": 0.5}]
        self.assertEqual(sc.monotonicity(dec), "递减")
        self.assertEqual(sc.monotonicity(inc), "递增")
        self.assertEqual(sc.monotonicity(mixed), "非单调")
        self.assertEqual(sc.monotonicity([{"mean": 1.0}]), "样本不足")


class TestRankIC(unittest.TestCase):
    def _perfect_panel(self, dates: int = 3, codes: int = 12) -> pd.DataFrame:
        rows = []
        for d in range(dates):
            for i in range(codes):
                rows.append({"date": f"2026-12-0{d + 1}", "code": f"{i:06d}",
                             "tech": 10.0 + i * 5, "fwd1": i * 0.3 - 1.0})
        return pd.DataFrame(rows)

    def test_perfect_monotone_relation_gives_ic_one(self) -> None:
        res = sc.rank_ic(self._perfect_panel(), "tech", 1, min_codes=10)
        self.assertAlmostEqual(res["ic"], 1.0, places=4)
        self.assertEqual(res["days"], 3)
        self.assertEqual(res["positive_ratio"], 100.0)

    def test_min_codes_filters_days(self) -> None:
        res = sc.rank_ic(self._perfect_panel(codes=6), "tech", 1, min_codes=10)
        self.assertEqual(res["days"], 0)
        self.assertIsNone(res["ic"])

    def test_constant_scores_skipped(self) -> None:
        panel = self._perfect_panel()
        panel["tech"] = 50.0
        res = sc.rank_ic(panel, "tech", 1, min_codes=10)
        self.assertEqual(res["days"], 0)

    def test_missing_column(self) -> None:
        res = sc.rank_ic(pd.DataFrame({"date": ["2026-12-15"], "tech": [1.0]}), "tech", 1)
        self.assertEqual(res["days"], 0)

    def test_negative_relation(self) -> None:
        panel = self._perfect_panel()
        panel["fwd1"] = -panel["fwd1"]
        res = sc.rank_ic(panel, "tech", 1, min_codes=10)
        self.assertAlmostEqual(res["ic"], -1.0, places=4)
        self.assertEqual(res["positive_ratio"], 0.0)


if __name__ == "__main__":
    unittest.main()
