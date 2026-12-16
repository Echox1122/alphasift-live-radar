"""盘中动量信号口径测试：评分公式、边界、命中条件、排序与候选池截断。"""
from __future__ import annotations

import unittest

from app import momentum


def mk(code: str, **kw) -> dict:
    base = {"code": code, "name": code, "price": 10.0, "high": 10.0, "low": 10.0,
            "change_pct": 0.0, "poll_change_pct": 0.0, "volume_ratio": 0.0,
            "amount_wan": 0.0, "score": 0.0}
    base.update(kw)
    return base


class TestMomentumFor(unittest.TestCase):
    def test_full_score_signal(self) -> None:
        s = mk("600519", price=10.9, high=11.0, low=10.0, poll_change_pct=1.5,
               change_pct=6.0, volume_ratio=5.0, amount_wan=3000.0)
        m = momentum.momentum_for(s)
        # 25 + 20 + 20*0.9 + 20 + 5 + 10(确认) = 98.0
        self.assertEqual(m["score"], 98.0)
        self.assertEqual(m["level"], "强")
        self.assertAlmostEqual(m["pos"], 0.9, places=3)
        self.assertTrue(m["confirm"])
        self.assertTrue(m["hit"])
        self.assertIn("本轮加速 +1.50%", m["reasons"])
        self.assertIn("当日大涨 +6.00%", m["reasons"])
        self.assertIn("贴近日内高点", m["reasons"])
        self.assertIn("放量 5.0x", m["reasons"])
        self.assertLessEqual(len(m["reasons"]), 4)

    def test_one_price_board_pos_is_midpoint(self) -> None:
        s = mk("600519", price=11.0, high=11.0, low=11.0, poll_change_pct=1.5,
               change_pct=10.0, volume_ratio=5.0, amount_wan=3000.0)
        m = momentum.momentum_for(s)
        self.assertAlmostEqual(m["pos"], 0.5, places=3)
        # 25 + 20 + 10 + 20 + 5 + 0（贴近日内高点不满足，不加确认分） = 80.0
        self.assertEqual(m["score"], 80.0)
        self.assertFalse(m["confirm"])
        self.assertTrue(m["hit"])

    def test_falling_stock_never_hits(self) -> None:
        s = mk("600519", price=9.5, high=10.2, low=9.4, poll_change_pct=-1.5,
               change_pct=-3.0, volume_ratio=6.0, amount_wan=5000.0)
        m = momentum.momentum_for(s)
        self.assertFalse(m["hit"])
        self.assertFalse(m["confirm"])
        # 只有日内位置（(9.5-9.4)/0.8=0.125 → 2.5）与量能/活跃度有分
        self.assertAlmostEqual(m["score"], round(20 * 0.125 + 20 + 5, 1), places=1)
        self.assertNotIn("当日大涨 -3.00%", m["reasons"])

    def test_no_poll_gain_blocks_hit_even_with_high_score(self) -> None:
        """本轮没涨（poll=0）即使当日大涨、贴近日内高点也不能命中。"""
        s = mk("600519", price=10.9, high=11.0, low=10.0, poll_change_pct=0.0,
               change_pct=6.0, volume_ratio=5.0, amount_wan=3000.0)
        m = momentum.momentum_for(s)
        # 25*0 + 20 + 18 + 20 + 5 + 0 = 63.0
        self.assertEqual(m["score"], 63.0)
        self.assertFalse(m["hit"])
        self.assertFalse(m["confirm"])

    def test_min_score_boundary(self) -> None:
        s = mk("600519", price=10.0, high=10.0, low=10.0, poll_change_pct=1.5, change_pct=6.0)
        # 25 + 20 + 10 = 55.0，恰好达到默认阈值
        self.assertEqual(momentum.momentum_for(s, min_score=55.0)["score"], 55.0)
        self.assertEqual(momentum.momentum_for(s, min_score=55.0)["level"], "中")
        self.assertTrue(momentum.momentum_for(s, min_score=55.0)["hit"])
        self.assertFalse(momentum.momentum_for(s, min_score=55.1)["hit"])
        self.assertEqual(momentum.momentum_for(s, min_score=55.0)["level"], "中")

    def test_score_capped_at_100(self) -> None:
        s = mk("600519", price=11.0, high=11.0, low=10.0, poll_change_pct=9.0,
               change_pct=20.0, volume_ratio=50.0, amount_wan=99999.0)
        self.assertEqual(momentum.momentum_for(s)["score"], 100.0)

    def test_missing_fields_are_safe(self) -> None:
        m = momentum.momentum_for({"code": "600519"})
        self.assertEqual(m["score"], 10.0)  # 无 high/low → pos=0.5，其它全 0
        self.assertFalse(m["hit"])
        self.assertEqual(m["level"], "弱")


class TestEvaluate(unittest.TestCase):
    def test_disabled_does_not_attach(self) -> None:
        sigs = [mk("600519", price=10.9, high=11.0, low=10.0, poll_change_pct=1.5,
                   change_pct=6.0, volume_ratio=5.0, amount_wan=3000.0)]
        res = momentum.evaluate(sigs, {"momentum_enabled": False})
        self.assertFalse(res["enabled"])
        self.assertEqual(res["top"], [])
        self.assertEqual(res["hits"], 0)
        self.assertEqual(res["candidates"], [])
        self.assertNotIn("momentum", sigs[0])

    def test_empty_signals(self) -> None:
        res = momentum.evaluate([], {"momentum_enabled": True})
        self.assertTrue(res["enabled"])
        self.assertEqual(res["top"], [])
        self.assertEqual(res["total"], 0)

    def test_ranking_and_candidate_truncation(self) -> None:
        strong = mk("600519", price=10.9, high=11.0, low=10.0, poll_change_pct=1.5,
                    change_pct=6.0, volume_ratio=5.0, amount_wan=3000.0, score=50.0)
        mid = mk("000002", price=10.0, high=10.0, low=10.0, poll_change_pct=1.5,
                 change_pct=6.0, score=80.0)
        weak = mk("000003", price=9.5, high=10.2, low=9.4, poll_change_pct=-1.5,
                  change_pct=-3.0, score=90.0)
        cfg = {"momentum_enabled": True, "momentum_min_score": 55.0,
               "momentum_top_n": 2, "momentum_candidate_n": 1}
        res = momentum.evaluate([weak, mid, strong], cfg)
        self.assertTrue(res["enabled"])
        self.assertEqual(res["hits"], 2)
        self.assertEqual([s["code"] for s in res["top"]], ["600519", "000002"])
        # 只取排名第一的送进技术面候选池
        self.assertEqual(res["candidates"], ["600519"])
        self.assertEqual(res["candidate_n"], 1)
        self.assertEqual(res["min_score"], 55.0)
        self.assertEqual(res["total"], 3)
        # 所有信号（含未命中）都挂上 momentum，便于前端展示日内位置
        for s in (strong, mid, weak):
            self.assertIn("momentum", s)
        self.assertFalse(weak["momentum"]["hit"])

    def test_candidate_n_zero_allows_empty_pool(self) -> None:
        sigs = [mk("600519", price=10.9, high=11.0, low=10.0, poll_change_pct=1.5,
                   change_pct=6.0, volume_ratio=5.0, amount_wan=3000.0)]
        res = momentum.evaluate(sigs, {"momentum_top_n": 5, "momentum_candidate_n": 0})
        self.assertEqual(len(res["top"]), 1)
        self.assertEqual(res["candidates"], [])

    def test_min_score_config_controls_hits(self) -> None:
        sigs = [mk("600519", price=10.0, high=10.0, low=10.0, poll_change_pct=1.5, change_pct=6.0)]
        res = momentum.evaluate(sigs, {"momentum_min_score": 60.0})
        self.assertEqual(res["hits"], 0)
        self.assertEqual(res["top"], [])

    def test_top_n_limits_display_not_hits(self) -> None:
        sigs = [mk(f"60000{i}", price=10.9, high=11.0, low=10.0, poll_change_pct=1.5,
                   change_pct=6.0, volume_ratio=5.0, amount_wan=3000.0) for i in range(5)]
        res = momentum.evaluate(sigs, {"momentum_top_n": 2, "momentum_candidate_n": 3})
        self.assertEqual(res["hits"], 5)
        self.assertEqual(len(res["top"]), 2)
        # 候选数不能超过展示数
        self.assertEqual(len(res["candidates"]), 2)


if __name__ == "__main__":
    unittest.main()
