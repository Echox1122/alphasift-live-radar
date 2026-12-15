"""score_history 测试：与实时评分对拍、无未来函数、数据不足降级。"""
from __future__ import annotations

import math
import unittest

from app import indicators, score_history, scoring


def make_rows(n: int, fn, vol_fn=None) -> list[dict]:
    rows = []
    for i in range(n):
        px = fn(i)
        rows.append({
            "code": "600519",
            "date": f"2026-{i // 28 + 1:02d}-{i % 28 + 1:02d}",
            "open": px, "high": px * 1.01, "low": px * 0.99,
            "close": px, "volume": vol_fn(i) if vol_fn else 1000 + i * 7,
            "amount": px * 1000 * (1 + i % 5),
        })
    return rows


CASES = {
    "uptrend": make_rows(80, lambda i: 10 + 0.1 * i),
    "downtrend": make_rows(80, lambda i: 30 - 0.1 * i),
    "oscillating": make_rows(90, lambda i: 10 + 2 * math.sin(i / 4) + 0.02 * i,
                             lambda i: 1000 + 400 * abs(math.sin(i / 3))),
    "flat": make_rows(80, lambda i: 10.0, lambda i: 1000.0),
}


class TestParityWithLiveScoring(unittest.TestCase):
    """历史向量化打分的最后一行，必须等于实时链路（indicators + scoring）的结果。"""

    def test_last_row_matches_live(self) -> None:
        for name, rows in CASES.items():
            with self.subTest(case=name):
                live = scoring.technical_score(indicators.calculate(rows))
                hist = score_history.score_series(rows).iloc[-1]
                self.assertAlmostEqual(float(hist["tech"]), float(live["score"]), delta=0.11)
                self.assertEqual(hist["level"], live["level"])
                parts = {p["key"]: p["score"] for p in live["parts"]}
                mapping = {"ma": "d_ma", "macd": "d_macd", "rsi": "d_rsi", "boll": "d_boll", "volume": "d_volume"}
                for key, col in mapping.items():
                    if parts[key] is None:
                        self.assertTrue(math.isnan(float(hist[col])), f"{name}.{key} 应为 NaN")
                    else:
                        self.assertAlmostEqual(float(hist[col]), float(parts[key]), places=6, msg=f"{name}.{key}")

    def test_short_history_matches_live(self) -> None:
        rows = make_rows(25, lambda i: 10 + 0.05 * i)
        live = scoring.technical_score(indicators.calculate(rows))
        hist = score_history.score_series(rows).iloc[-1]
        self.assertAlmostEqual(float(hist["tech"]), float(live["score"]), delta=0.11)

    def test_barely_enough_history_matches_live(self) -> None:
        for n in (6, 13, 20, 35):
            rows = make_rows(n, lambda i: 10 + 0.05 * i)
            live = scoring.technical_score(indicators.calculate(rows))
            hist = score_history.score_series(rows).iloc[-1]
            self.assertAlmostEqual(float(hist["tech"]), float(live["score"]), delta=0.11, msg=f"n={n}")


class TestNoLookahead(unittest.TestCase):
    def test_last_bar_does_not_affect_earlier_rows(self) -> None:
        rows = CASES["oscillating"]
        base = score_history.score_series(rows)["tech"].fillna(-1.0).tolist()
        changed = [dict(r) for r in rows]
        changed[-1]["close"] = changed[-1]["close"] * 1.3
        new = score_history.score_series(changed)["tech"].fillna(-1.0).tolist()
        self.assertEqual(base[:-1], new[:-1])      # 前面每一行都不受影响
        self.assertNotEqual(base[-1], new[-1])     # 只有最后一行变

    def test_future_bar_does_not_affect_earlier_rows(self) -> None:
        rows = CASES["uptrend"]
        base = score_history.score_series(rows)["tech"].fillna(-1.0).tolist()
        extended = rows + [dict(rows[-1], date="2026-12-01", close=999.0)]
        new = score_history.score_series(extended)["tech"].fillna(-1.0).tolist()
        self.assertEqual(base, new[:-1])


class TestDegrade(unittest.TestCase):
    def test_empty_rows(self) -> None:
        df = score_history.score_series([])
        self.assertEqual(len(df), 0)
        self.assertIn("tech", df.columns)

    def test_very_short(self) -> None:
        df = score_history.score_series(make_rows(3, lambda i: 10 + i))
        self.assertTrue(df["tech"].isna().all())
        self.assertTrue(df["composite"].isna().all())

    def test_columns_present(self) -> None:
        df = score_history.score_series(CASES["uptrend"])
        for col in ("date", "close", "tech", "level", "proxy_alert", "composite",
                    "d_ma", "d_macd", "d_rsi", "d_boll", "d_volume"):
            self.assertIn(col, df.columns)
        self.assertEqual(len(df), 80)

    def test_proxy_alert_and_composite_range(self) -> None:
        df = score_history.score_series(CASES["oscillating"]).dropna(subset=["composite"])
        self.assertTrue((df["proxy_alert"] >= 0).all() and (df["proxy_alert"] <= 100).all())
        # composite 必须等于 0.6*proxy + 0.4*tech（四舍五入到 0.1）
        diff = (df["composite"] - (0.6 * df["proxy_alert"] + 0.4 * df["tech"])).abs()
        self.assertLessEqual(float(diff.max()), 0.11)

    def test_first_row_has_no_proxy_alert(self) -> None:
        df = score_history.score_series(CASES["uptrend"])
        self.assertTrue(math.isnan(float(df["proxy_alert"].iloc[0])))


if __name__ == "__main__":
    unittest.main()
