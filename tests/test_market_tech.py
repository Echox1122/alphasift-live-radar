"""market_tech 测试：候选池技术面叠加、记忆化、覆盖统计与综合分重排。"""
from __future__ import annotations

import unittest
from datetime import date, timedelta
from unittest import mock

from app import kline, market_tech


def uptrend_rows(n: int = 40) -> list[dict]:
    base = date(2026, 10, 1)
    out = []
    for i in range(n):
        px = 10 + i * 0.1
        out.append({
            "code": "600519", "date": (base + timedelta(days=i)).isoformat(),
            "open": px, "high": px * 1.01, "low": px * 0.99, "close": px,
            "volume": 1000 + i, "amount": px * 1000,
        })
    return out


class TestTechFor(unittest.TestCase):
    def setUp(self) -> None:
        market_tech.clear_memo()

    def tearDown(self) -> None:
        market_tech.clear_memo()

    def test_no_local_kline(self) -> None:
        with mock.patch.object(kline, "latest_date", return_value=None):
            self.assertIsNone(market_tech.tech_for("600519"))

    def test_insufficient_bars_memoized(self) -> None:
        rows = uptrend_rows(10)
        with mock.patch.object(kline, "latest_date", return_value=rows[-1]["date"]), \
             mock.patch.object(kline, "load_kline", return_value=rows) as loader:
            self.assertIsNone(market_tech.tech_for("600519"))
            self.assertIsNone(market_tech.tech_for("600519"))  # 第二次走记忆化
        self.assertEqual(loader.call_count, 1)

    def test_computes_score_and_memoizes(self) -> None:
        rows = uptrend_rows(40)
        with mock.patch.object(kline, "latest_date", return_value=rows[-1]["date"]), \
             mock.patch.object(kline, "load_kline", return_value=rows) as loader:
            snap = market_tech.tech_for("600519")
            again = market_tech.tech_for("600519")
        self.assertIsNotNone(snap)
        self.assertIs(snap, again)
        self.assertEqual(loader.call_count, 1)
        self.assertEqual(snap["as_of"], rows[-1]["date"])
        self.assertEqual(snap["bars"], 40)
        self.assertGreater(snap["score"], 70.0)  # 单边上涨：均线/MACD 满分，RSI 超买与 BOLL 上轨附近会扣分
        self.assertEqual(snap["level"], "强")
        self.assertIn("均线 多头排列", snap["brief"])
        self.assertIn("MACD", snap["brief"])

    def test_memo_recomputed_when_new_bar_arrives(self) -> None:
        rows = uptrend_rows(40)
        with mock.patch.object(kline, "load_kline", return_value=rows) as loader:
            with mock.patch.object(kline, "latest_date", return_value="2026-11-10"):
                first = market_tech.tech_for("600519")
            with mock.patch.object(kline, "latest_date", return_value="2026-11-11"):
                second = market_tech.tech_for("600519")
        self.assertEqual(loader.call_count, 2)
        self.assertIsNot(first, second)

    def test_indicator_error_returns_none(self) -> None:
        rows = uptrend_rows(40)
        with mock.patch.object(kline, "latest_date", return_value=rows[-1]["date"]), \
             mock.patch.object(kline, "load_kline", return_value=rows), \
             mock.patch("app.indicators.calculate", side_effect=RuntimeError("pandas missing")):
            self.assertIsNone(market_tech.tech_for("600519"))


def mk_signal(code: str, score: float) -> dict:
    return {"code": code, "name": code, "score": score, "severity": "高", "reasons": []}


SNAP_90 = {"score": 90.0, "level": "强", "as_of": "2026-12-15", "bars": 60, "brief": "均线 多头排列"}


class TestAnnotate(unittest.TestCase):
    def setUp(self) -> None:
        market_tech.clear_memo()

    def _snap(self, code: str):
        return SNAP_90 if code in ("600519", "000004") else None

    def test_empty_signals(self) -> None:
        res = market_tech.annotate([], {"scan_tech_enabled": True})
        self.assertEqual(res["total"], 0)
        self.assertEqual(res["covered"], 0)

    def test_disabled_leaves_signals_untouched(self) -> None:
        sigs = [mk_signal("600519", 80.0)]
        res = market_tech.annotate(sigs, {"scan_tech_enabled": False})
        self.assertFalse(res["enabled"])
        self.assertNotIn("composite", sigs[0])
        self.assertNotIn("technical", sigs[0])

    def test_candidates_and_watchlist_annotated(self) -> None:
        sigs = [mk_signal("600519", 80.0), mk_signal("000002", 70.0),
                mk_signal("000003", 60.0), mk_signal("000004", 50.0)]
        cfg = {"scan_tech_enabled": True, "scan_tech_top_n": 2, "watchlist": ["000004"]}
        with mock.patch.object(market_tech, "tech_for", side_effect=self._snap) as getter:
            cov = market_tech.annotate(sigs, cfg)
        # 候选 = 前 2 只 + 自选股 000004（原本在 top_n 之外）
        self.assertEqual(cov["candidates"], 3)
        self.assertEqual(cov["covered"], 2)
        self.assertEqual(cov["total"], 4)
        self.assertEqual(getter.call_count, 3)

        by_code = {s["code"]: s for s in sigs}
        # 600519：0.6*80 + 0.4*90 = 84.0
        self.assertAlmostEqual(by_code["600519"]["composite"], 84.0, places=1)
        self.assertEqual(by_code["600519"]["composite_level"], "强")
        self.assertEqual(by_code["600519"]["technical"]["score"], 90.0)
        # 000004：0.6*50 + 0.4*90 = 66.0
        self.assertAlmostEqual(by_code["000004"]["composite"], 66.0, places=1)
        self.assertEqual(by_code["000004"]["composite_level"], "偏强")
        # 未覆盖的两只：综合分退回异动分
        self.assertIsNone(by_code["000002"]["technical"])
        self.assertEqual(by_code["000002"]["composite"], 70.0)
        self.assertIsNone(by_code["000003"]["technical"])
        self.assertEqual(by_code["000003"]["composite"], 60.0)
        self.assertEqual(by_code["000003"]["composite_level"], "偏强")

        # 按综合分重排：84 > 70 > 66 > 60
        self.assertEqual([s["code"] for s in sigs], ["600519", "000002", "000004", "000003"])

    def test_watchlist_code_absent_from_signals_is_ignored(self) -> None:
        sigs = [mk_signal("600519", 80.0)]
        cfg = {"scan_tech_top_n": 1, "watchlist": ["999999"]}
        with mock.patch.object(market_tech, "tech_for", return_value=SNAP_90):
            cov = market_tech.annotate(sigs, cfg)
        self.assertEqual(cov["candidates"], 1)
        self.assertEqual(cov["covered"], 1)

    def test_single_code_failure_does_not_break_batch(self) -> None:
        sigs = [mk_signal("600519", 80.0), mk_signal("000002", 70.0)]

        def flaky(code: str):
            if code == "600519":
                raise RuntimeError("bad rows")
            return SNAP_90

        with mock.patch.object(market_tech, "tech_for", side_effect=flaky):
            cov = market_tech.annotate(sigs, {"scan_tech_top_n": 10})
        self.assertEqual(cov["covered"], 1)
        by_code = {s["code"]: s for s in sigs}
        self.assertIsNone(by_code["600519"]["technical"])
        self.assertEqual(by_code["600519"]["composite"], 80.0)

    def test_tech_weak_can_demote_below_uncovered(self) -> None:
        """有技术面但很弱（30 分）时综合分低于仅异动分更高的票，属预期口径。"""
        sigs = [mk_signal("600519", 80.0), mk_signal("000002", 78.0)]
        weak = {"score": 30.0, "level": "弱", "as_of": "2026-12-15", "bars": 60, "brief": "空头排列"}
        with mock.patch.object(market_tech, "tech_for", side_effect=lambda c: weak if c == "600519" else None):
            market_tech.annotate(sigs, {"scan_tech_top_n": 2})
        # 600519: 0.6*80+0.4*30 = 60.0 < 000002: 78.0
        self.assertEqual([s["code"] for s in sigs], ["000002", "600519"])
        self.assertEqual({s["code"]: s["composite"] for s in sigs}["600519"], 60.0)

    def test_coverage_written_accessible_fields(self) -> None:
        sigs = [mk_signal("600519", 80.0)]
        with mock.patch.object(market_tech, "tech_for", return_value=SNAP_90):
            cov = market_tech.annotate(sigs, {"scan_tech_top_n": 5})
        for key in ("enabled", "total", "candidates", "covered", "note"):
            self.assertIn(key, cov)

    def test_extra_codes_expand_candidate_pool(self) -> None:
        """动量信号前 N 只（extra_codes）要能进候选池并拿到技术面/综合分。"""
        sigs = [mk_signal("600519", 80.0), mk_signal("000002", 70.0),
                mk_signal("000003", 60.0), mk_signal("000004", 50.0)]
        cfg = {"scan_tech_enabled": True, "scan_tech_top_n": 1, "watchlist": []}
        with mock.patch.object(market_tech, "tech_for", side_effect=self._snap) as getter:
            cov = market_tech.annotate(sigs, cfg, extra_codes=["600519", "000003", "000004", "999999", "000003"])
        # 候选 = 前 1 只(600519) + 扩容 000003、000004；600519/000003 重复不计数，999999 不在 signals 中忽略
        self.assertEqual(cov["candidates"], 3)
        self.assertEqual(cov["extra"], 2)
        self.assertEqual(getter.call_count, 3)
        self.assertIn("含动量信号扩容 2 只", cov["note"])
        by_code = {s["code"]: s for s in sigs}
        for code in ("000003", "000004", "600519"):
            self.assertIn("technical", by_code[code])
            self.assertIn("composite", by_code[code])
        # 只有 000004 在 _snap 里有技术面分：0.6*50 + 0.4*90 = 66.0
        self.assertAlmostEqual(by_code["000004"]["composite"], 66.0, places=1)
        # 000002 未进候选池（不在 top、不在 watch、也没被扩容），仍按异动分给综合分
        self.assertIsNone(by_code["000002"]["technical"])
        self.assertEqual(by_code["000002"]["composite"], 70.0)

    def test_extra_codes_default_empty(self) -> None:
        sigs = [mk_signal("600519", 80.0)]
        with mock.patch.object(market_tech, "tech_for", return_value=SNAP_90):
            cov = market_tech.annotate(sigs, {"scan_tech_top_n": 5})
        self.assertEqual(cov["extra"], 0)
        self.assertIn("扩容 0 只", cov["note"])
        # 空信号 / 关闭分支也带 extra 字段
        self.assertEqual(market_tech.annotate([], {})["extra"], 0)
        self.assertEqual(market_tech.annotate(sigs, {"scan_tech_enabled": False})["extra"], 0)


if __name__ == "__main__":
    unittest.main()
