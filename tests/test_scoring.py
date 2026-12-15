"""scoring 综合评分层测试：分维度数值、分档边界、缺维折算、综合合成。"""
from __future__ import annotations

import unittest

from app import scoring


def mktech(**over) -> dict:
    """以"强势多头"为基准的技术指标快照，可用 over 覆盖单个指标值。"""
    ind = {
        "ma5": {"value": 11.8, "min_bars": 5, "formula": ""},
        "ma10": {"value": 11.5, "min_bars": 10, "formula": ""},
        "ma20": {"value": 11.0, "min_bars": 20, "formula": ""},
        "macd": {"value": {"dif": 0.3, "dea": 0.2, "hist": 0.2}, "min_bars": 35, "formula": ""},
        "rsi12": {"value": 62.0, "min_bars": 13, "formula": ""},
        "boll": {"value": {"upper": 13.0, "mid": 11.0, "lower": 9.0}, "min_bars": 20, "formula": ""},
        "vol_ratio": {"value": 1.6, "min_bars": 6, "formula": ""},
    }
    for k, v in over.items():
        ind[k] = {"value": v, "min_bars": 0, "formula": ""}
    return {"bars": 60, "as_of": "2026-12-15", "close": 12.0, "indicators": ind}


class TestTechnicalScore(unittest.TestCase):
    def test_strong_bull_setup(self) -> None:
        res = scoring.technical_score(mktech())
        # ma 20 + macd 20 + rsi 20 + boll 20 + volume 18 = 98
        self.assertEqual(res["score"], 98.0)
        self.assertEqual(res["level"], "强")
        self.assertEqual(res["missing"], [])
        parts = {p["key"]: p for p in res["parts"]}
        self.assertEqual(parts["ma"]["score"], 20.0)
        self.assertEqual(parts["ma"]["label"], "多头排列")
        self.assertEqual(parts["macd"]["score"], 20.0)
        self.assertEqual(parts["rsi"]["score"], 20.0)
        self.assertEqual(parts["boll"]["score"], 20.0)
        self.assertEqual(parts["volume"]["score"], 18.0)
        self.assertEqual(parts["volume"]["label"], "明显放量")

    def test_weak_bear_setup(self) -> None:
        tech = {
            "close": 8.0,
            "indicators": {
                "ma5": {"value": 8.5}, "ma10": {"value": 9.0}, "ma20": {"value": 9.5},
                "macd": {"value": {"dif": -0.3, "dea": -0.2, "hist": -0.2}},
                "rsi12": {"value": 15.0},
                "boll": {"value": {"upper": 13.0, "mid": 9.5, "lower": 9.0}},
                "vol_ratio": {"value": 0.4},
            },
        }
        res = scoring.technical_score(tech)
        parts = {p["key"]: p for p in res["parts"]}
        self.assertEqual(parts["ma"]["score"], 0.0)
        self.assertEqual(parts["ma"]["label"], "空头排列")
        self.assertEqual(parts["macd"]["score"], 0.0)
        self.assertEqual(parts["rsi"]["score"], 10.0)
        self.assertEqual(parts["rsi"]["label"], "深度超卖区")
        self.assertEqual(parts["boll"]["score"], 8.0)
        self.assertEqual(parts["volume"]["score"], 5.0)
        self.assertEqual(res["score"], 23.0)  # (0+0+10+8+5)/100*100
        self.assertEqual(res["level"], "弱")

    def test_missing_dims_rescaled(self) -> None:
        tech = mktech()
        del tech["indicators"]["macd"]
        del tech["indicators"]["boll"]
        res = scoring.technical_score(tech)
        # 可用维度：ma 20 + rsi 20 + volume 18 = 58，满分 60 → 96.7
        self.assertEqual(res["available"], 3)
        self.assertEqual(sorted(res["missing"]), ["boll", "macd"])
        self.assertAlmostEqual(res["score"], round(58 / 60 * 100, 1), places=1)
        self.assertIn("macd", res["note"])

    def test_insufficient_bars(self) -> None:
        res = scoring.technical_score({"bars": 0, "as_of": None, "close": None, "indicators": {}})
        self.assertIsNone(res["score"])
        self.assertIsNone(res["level"])
        self.assertEqual(res["available"], 0)
        self.assertTrue(all(p["score"] is None for p in res["parts"]))
        self.assertIn("数据不足", res["note"])

    def test_none_input(self) -> None:
        res = scoring.technical_score(None)
        self.assertIsNone(res["score"])

    def test_each_dim_within_range(self) -> None:
        for tech in (mktech(), mktech(vol_ratio=9.9), mktech(rsi12=95.0)):
            for p in scoring.technical_score(tech)["parts"]:
                self.assertGreaterEqual(p["score"], 0.0)
                self.assertLessEqual(p["score"], scoring.DIM_MAX)


class TestZoneBoundaries(unittest.TestCase):
    def test_rsi_zones(self) -> None:
        cases = {85: ("超买区", 8.0), 70: ("偏热区", 14.0), 69.9: ("强势区", 20.0),
                 50: ("中性区", 14.0), 40: ("偏弱区", 10.0), 20: ("超卖区", 8.0),
                 19.9: ("深度超卖区", 10.0)}
        for rsi, (label, pts) in cases.items():
            part = next(p for p in scoring.technical_score(mktech(rsi12=rsi))["parts"] if p["key"] == "rsi")
            self.assertEqual((part["label"], part["score"]), (label, pts), f"rsi={rsi}")

    def test_boll_zone_boundary(self) -> None:
        tech = mktech()  # 上轨13 下轨9 → 宽度4
        tech["close"] = 13.0  # %B = 1.0 → 上轨之外
        part = next(p for p in scoring.technical_score(tech)["parts"] if p["key"] == "boll")
        self.assertEqual((part["label"], part["score"]), ("上轨之外", 8.0))

    def test_volume_zone_boundary(self) -> None:
        part = next(p for p in scoring.technical_score(mktech(vol_ratio=2.0))["parts"] if p["key"] == "volume")
        self.assertEqual((part["label"], part["score"]), ("显著放量", 20.0))


class TestEvaluate(unittest.TestCase):
    def test_both_present(self) -> None:
        out = scoring.evaluate(50.0, mktech())
        # 0.6*50 + 0.4*98 = 69.2
        self.assertAlmostEqual(out["composite"], 69.2, places=1)
        self.assertEqual(out["level"], "偏强")
        self.assertEqual(out["alert"], 50.0)
        self.assertEqual(out["technical"], 98.0)
        self.assertAlmostEqual(out["weights_used"]["alert"], 0.6, places=3)
        self.assertIn("不构成投资建议", out["note"])

    def test_alert_missing(self) -> None:
        out = scoring.evaluate(None, mktech())
        self.assertEqual(out["composite"], 98.0)
        self.assertEqual(out["weights_used"], {"alert": 0.0, "technical": 1.0})
        self.assertIn("仅展示技术面分", out["note"])

    def test_tech_missing(self) -> None:
        out = scoring.evaluate(66.6, {"bars": 0, "close": None, "indicators": {}})
        self.assertEqual(out["composite"], 66.6)
        self.assertEqual(out["weights_used"], {"alert": 1.0, "technical": 0.0})
        self.assertIsNone(out["technical"])
        self.assertIn("仅展示盘中异动分", out["note"])

    def test_both_missing(self) -> None:
        out = scoring.evaluate(None, None)
        self.assertIsNone(out["composite"])
        self.assertIsNone(out["level"])

    def test_levels_monotonic(self) -> None:
        labels = [scoring.evaluate(x, None)["level"] for x in (90, 70, 50, 30, 10)]
        self.assertEqual(labels, ["强", "偏强", "中性", "偏弱", "弱"])


class TestCompositeOf(unittest.TestCase):
    def test_both_scores(self) -> None:
        out = scoring.composite_of(80.0, 90.0)
        self.assertEqual(out["composite"], 84.0)  # 0.6*80 + 0.4*90
        self.assertEqual(out["level"], "强")
        self.assertEqual(out["weights_used"], {"alert": 0.6, "technical": 0.4})

    def test_only_alert(self) -> None:
        out = scoring.composite_of(70.0, None)
        self.assertEqual(out["composite"], 70.0)
        self.assertEqual(out["weights_used"]["technical"], 0.0)
        self.assertIn("仅展示盘中异动分", out["note"])

    def test_only_tech(self) -> None:
        out = scoring.composite_of(None, 55.0)
        self.assertEqual(out["composite"], 55.0)
        self.assertEqual(out["weights_used"]["alert"], 0.0)

    def test_both_missing(self) -> None:
        out = scoring.composite_of(None, None)
        self.assertIsNone(out["composite"])
        self.assertIsNone(out["level"])

    def test_nan_treated_as_missing(self) -> None:
        out = scoring.composite_of(float("nan"), 60.0)
        self.assertEqual(out["composite"], 60.0)


class TestWeightsConfig(unittest.TestCase):
    def test_weights_sum_to_one(self) -> None:
        self.assertAlmostEqual(scoring.WEIGHT_ALERT + scoring.WEIGHT_TECH, 1.0, places=6)
        self.assertEqual(scoring.DIM_MAX * 5, 100.0)


if __name__ == "__main__":
    unittest.main()
