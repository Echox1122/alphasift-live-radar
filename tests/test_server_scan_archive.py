"""scan_once 的评分留痕测试：只在交易时段写 scan_archive，且失败不影响扫描主流程。"""
from __future__ import annotations

import time
import unittest
from unittest import mock

from app import market_tech, server, store
from app.signals import SignalEngine


def _quotes() -> dict[str, dict]:
    return {
        "600519": {"code": "600519", "name": "贵州茅台", "price": 1500.0, "change_pct": 1.2,
                   "volume": 5000, "amount_wan": 7500.0, "high": 1510.0, "low": 1480.0, "time": "14:55:00"},
        "000001": {"code": "000001", "name": "平安银行", "price": 11.0, "change_pct": -0.5,
                   "volume": 8000, "amount_wan": 800.0, "high": 11.1, "low": 10.9, "time": "14:55:00"},
    }


def _annotate(signals, cfg=None):
    for s in signals:
        s["technical"] = {"score": 72.0, "level": "偏强", "as_of": "2026-12-15", "bars": 120}
        s["composite"] = 52.0
        s["composite_level"] = "中性"
    return {"enabled": True, "total": len(signals), "candidates": len(signals), "covered": len(signals)}


class TestScanArchive(unittest.TestCase):
    def _run(self, *, trading: bool, archive_enabled: bool = True) -> dict:
        cfg = dict(server.config)
        cfg.update({"scan_archive_enabled": archive_enabled, "scan_outside_hours": True})
        calls: dict = {}

        def fake_archive(date, updated_at, signals):
            calls["archive"] = (date, updated_at, [s["code"] for s in signals])
            return len(signals)

        def fake_fetch_all(codes, **kwargs):
            return _quotes(), 0.12

        with mock.patch.dict(server.config, cfg, clear=False), \
             mock.patch.dict(server.state, {}, clear=True), \
             mock.patch.object(server, "is_trading", return_value=trading), \
             mock.patch.object(server, "market_status", return_value="交易中" if trading else "已收盘"), \
             mock.patch.object(server, "load_universe_if_needed"), \
             mock.patch.object(server, "universe", [{"code": "600519"}, {"code": "000001"}]), \
             mock.patch.object(server, "universe_map", {"600519": {"name": "贵州茅台"}, "000001": {"name": "平安银行"}}), \
             mock.patch.object(server, "fetch_all", side_effect=fake_fetch_all), \
             mock.patch.object(server, "engine", SignalEngine()), \
             mock.patch.object(server, "last_prune", time.time()), \
             mock.patch.object(market_tech, "annotate", side_effect=_annotate), \
             mock.patch.object(store, "save_snapshot"), \
             mock.patch.object(store, "save_alert"), \
             mock.patch.object(store, "recent_alerts", return_value=[]), \
             mock.patch.object(store, "save_scan_archive", side_effect=fake_archive) as m_archive, \
             mock.patch.object(server, "load_env", return_value={}):
            server.scan_once()
            calls["state"] = dict(server.state)
        calls["mock"] = m_archive
        return calls

    def test_trading_scan_writes_archive(self) -> None:
        calls = self._run(trading=True)
        self.assertEqual(calls["mock"].call_count, 1)
        date, updated_at, codes = calls["archive"]
        self.assertEqual(len(date), 10)
        self.assertEqual(date, updated_at[:10])
        self.assertEqual(sorted(codes), ["000001", "600519"])
        self.assertEqual(calls["state"]["archive"],
                         {"date": date, "rows": 2, "updated_at": updated_at, "error": None})
        self.assertEqual(calls["state"]["status"], "运行中")

    def test_non_trading_scan_does_not_write_archive(self) -> None:
        calls = self._run(trading=False)
        self.assertEqual(calls["mock"].call_count, 0)
        self.assertIsNone(calls["state"]["archive"])

    def test_disabled_switch_skips_archive(self) -> None:
        calls = self._run(trading=True, archive_enabled=False)
        self.assertEqual(calls["mock"].call_count, 0)
        self.assertIsNone(calls["state"]["archive"])
        self.assertEqual(calls["state"]["status"], "运行中")

    def test_archive_failure_keeps_scan_running(self) -> None:
        cfg = dict(server.config)
        cfg.update({"scan_archive_enabled": True, "scan_outside_hours": True})
        with mock.patch.dict(server.config, cfg, clear=False), \
             mock.patch.dict(server.state, {}, clear=True), \
             mock.patch.object(server, "is_trading", return_value=True), \
             mock.patch.object(server, "market_status", return_value="交易中"), \
             mock.patch.object(server, "load_universe_if_needed"), \
             mock.patch.object(server, "universe", [{"code": "600519"}]), \
             mock.patch.object(server, "universe_map", {"600519": {"name": "贵州茅台"}}), \
             mock.patch.object(server, "fetch_all", return_value=({"600519": _quotes()["600519"]}, 0.1)), \
             mock.patch.object(server, "engine", SignalEngine()), \
             mock.patch.object(server, "last_prune", time.time()), \
             mock.patch.object(market_tech, "annotate", side_effect=_annotate), \
             mock.patch.object(store, "save_snapshot"), \
             mock.patch.object(store, "save_alert"), \
             mock.patch.object(store, "recent_alerts", return_value=[]), \
             mock.patch.object(store, "save_scan_archive", side_effect=RuntimeError("db locked")), \
             mock.patch.object(server, "load_env", return_value={}):
            server.scan_once()
            snap = dict(server.state)
        self.assertEqual(snap["status"], "运行中")   # 留痕失败不改变扫描状态
        self.assertEqual(snap["partial_failures"], 0)  # 也不冒充行情批次失败
        self.assertEqual(snap["archive"]["rows"], 0)
        self.assertEqual(snap["archive"]["error"], "db locked")


if __name__ == "__main__":
    unittest.main()
