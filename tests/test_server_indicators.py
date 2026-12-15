"""/api/indicators 路由测试：参数校验、正常返回结构、异常降级（不启真实端口）。"""
from __future__ import annotations

import unittest
from unittest import mock

from app import indicators, kline, server

FAKE_TECH = {
    "bars": 60, "as_of": "2026-12-15", "close": 12.0,
    "indicators": {
        "ma5": {"value": 11.8, "min_bars": 5, "formula": ""},
        "ma10": {"value": 11.5, "min_bars": 10, "formula": ""},
        "ma20": {"value": 11.0, "min_bars": 20, "formula": ""},
        "macd": {"value": {"dif": 0.3, "dea": 0.2, "hist": 0.2}, "min_bars": 35, "formula": ""},
        "rsi12": {"value": 62.0, "min_bars": 13, "formula": ""},
        "boll": {"value": {"upper": 13.0, "mid": 11.0, "lower": 9.0}, "min_bars": 20, "formula": ""},
        "vol_ratio": {"value": 1.6, "min_bars": 6, "formula": ""},
    },
    "note": "test",
}


class FakeHandler(server.Handler):
    """绕过 BaseHTTPRequestHandler 的 socket 初始化，只捕获 send_json 的入参。"""

    def __init__(self) -> None:
        self.payload = None
        self.status = None

    def send_json(self, data, status: int = 200) -> None:  # type: ignore[override]
        self.payload = data
        self.status = status


class TestServeIndicators(unittest.TestCase):
    def _call(self, query: dict, kline_ret: dict | None = None) -> FakeHandler:
        kline_ret = kline_ret or {
            "rows": [{"date": "2026-12-15", "close": 12.0}],
            "bars": 60, "fresh": True, "source": "local-cache", "note": "", "enough": True,
        }
        h = FakeHandler()
        with mock.patch.object(kline, "get_kline", return_value=kline_ret), \
             mock.patch.object(server, "universe_map", {"600519": {"name": "贵州茅台", "industry": "饮料"}}), \
             mock.patch.object(server, "latest_signals", [{"code": "600519", "name": "贵州茅台", "price": 1525.0,
                                                           "change_pct": -0.96, "score": 50.0}]):
            h._serve_indicators(query)
        return h

    def test_invalid_code(self) -> None:
        for bad in ("", "12", "abcdef", "12345"):
            h = self._call({"code": [bad]})
            self.assertEqual(h.status, 400, bad)
            self.assertEqual(h.payload["error"], "invalid_code")

    def test_happy_path_structure(self) -> None:
        with mock.patch.object(indicators, "calculate", return_value=FAKE_TECH):
            h = self._call({"code": ["600519"]})
        self.assertEqual(h.status, 200)
        p = h.payload
        self.assertEqual(p["code"], "600519")
        self.assertEqual(p["name"], "贵州茅台")
        self.assertEqual(p["alert_score"], 50.0)
        # rows 不下发，避免响应过大
        self.assertNotIn("rows", p["kline"])
        self.assertEqual(p["kline"]["bars"], 60)
        self.assertEqual(p["technical"]["as_of"], "2026-12-15")
        sc = p["scoring"]
        self.assertEqual(sc["alert"], 50.0)
        self.assertEqual(sc["technical"], 98.0)
        self.assertAlmostEqual(sc["composite"], 69.2, places=1)
        self.assertEqual(len(sc["technical_parts"]), 5)
        self.assertIn("不构成投资建议", p["disclaimer"])

    def test_signal_missing_degrades_to_technical_only(self) -> None:
        with mock.patch.object(indicators, "calculate", return_value=FAKE_TECH):
            h = self._call({"code": ["000001"]})  # universe_map/latest_signals 里都没有
        self.assertEqual(h.status, 200)
        self.assertIsNone(h.payload["alert_score"])
        self.assertEqual(h.payload["scoring"]["composite"], 98.0)
        self.assertEqual(h.payload["scoring"]["weights_used"]["alert"], 0.0)

    def test_empty_kline_degrades_to_alert_only(self) -> None:
        empty = {"rows": [], "bars": 0, "fresh": False, "source": "local-cache", "note": "无数据", "enough": False}
        with mock.patch.object(indicators, "calculate", return_value={"bars": 0, "as_of": None, "close": None,
                                                                      "indicators": {}, "note": "无K线数据"}):
            h = self._call({"code": ["600519"]}, kline_ret=empty)
        self.assertEqual(h.status, 200)
        sc = h.payload["scoring"]
        self.assertIsNone(sc["technical"])
        self.assertEqual(sc["composite"], 50.0)  # 退化为仅异动分
        self.assertEqual(sc["level"], "中性")
        self.assertTrue(all(p["score"] is None for p in sc["technical_parts"]))

    def test_datasource_exception_returns_500(self) -> None:
        h = FakeHandler()
        with mock.patch.object(kline, "get_kline", side_effect=RuntimeError("boom")):
            h._serve_indicators({"code": ["600519"]})
        self.assertEqual(h.status, 500)
        self.assertEqual(h.payload["error"], "indicators_failed")
        self.assertIn("boom", h.payload["note"])


if __name__ == "__main__":
    unittest.main()
