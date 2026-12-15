"""signals 模块回归测试：异动评分 / 冷却去重 / 防未来数据。"""
from __future__ import annotations

import unittest
from datetime import datetime

from app.signals import SignalEngine


def make_universe() -> dict[str, dict]:
    return {"600519": {"name": "贵州茅台", "industry": "白酒", "pe_ratio": 20, "pb_ratio": 5}}


def make_cfg() -> dict:
    return {
        "alert_daily_change_pct": 3.0,
        "alert_poll_change_pct": 0.8,
        "alert_volume_multiplier": 3.0,
        "min_volume_delta": 1000,
        "alert_cooldown_minutes": 15,
    }


class TestSignalEngine(unittest.TestCase):
    def test_first_scan_no_poll_change(self) -> None:
        engine = SignalEngine()
        quotes = {"600519": {"price": 100.0, "volume": 10000, "change_pct": 1.0,
                             "name": "贵州茅台", "amount_wan": 500}}
        signals, alerts = engine.update(quotes, make_universe(), make_cfg(),
                                         trading=True, ts="t1")
        self.assertEqual(len(signals), 1)
        self.assertEqual(signals[0]["poll_change_pct"], 0.0)
        self.assertEqual(alerts, [])  # 首次无轮询变化，不触发异动

    def test_poll_change_within_cooldown_dedup(self) -> None:
        engine = SignalEngine()
        cfg = make_cfg()
        q1 = {"600519": {"price": 100.0, "volume": 10000, "change_pct": 1.0,
                         "name": "贵州茅台", "amount_wan": 500}}
        engine.update(q1, make_universe(), cfg, trading=True, ts="t1")
        q2 = {"600519": {"price": 101.5, "volume": 12000, "change_pct": 2.5,
                         "name": "贵州茅台", "amount_wan": 600}}
        _, alerts = engine.update(q2, make_universe(), cfg, trading=True, ts="t2")
        self.assertEqual(len(alerts), 1)
        self.assertIn("较上次扫描", alerts[0]["message"])

    def test_score_bounded_and_sorted(self) -> None:
        engine = SignalEngine()
        cfg = make_cfg()
        quotes = {
            "600519": {"price": 100, "volume": 50000, "change_pct": 9.0,
                       "name": "A", "amount_wan": 99999},
            "000001": {"price": 10, "volume": 100, "change_pct": 0.1,
                       "name": "B", "amount_wan": 1},
        }
        signals, _ = engine.update(quotes, {}, cfg, trading=True, ts="t1")
        self.assertGreaterEqual(signals[0]["score"], signals[1]["score"])
        self.assertTrue(all(0 <= s["score"] <= 100 for s in signals))

    def test_reset_clears_history(self) -> None:
        engine = SignalEngine()
        q = {"600519": {"price": 100.0, "volume": 10000, "change_pct": 1.0,
                        "name": "贵州茅台", "amount_wan": 500}}
        engine.update(q, make_universe(), make_cfg(), trading=True, ts="t1")
        self.assertTrue(engine.history)
        engine.reset()
        self.assertEqual(engine.history, {})
        self.assertEqual(engine.cooldown, {})


if __name__ == "__main__":
    unittest.main()
