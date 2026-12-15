"""config 模块回归测试：市场状态 / 节假日 / 代码规范化 / 配置边界。"""
from __future__ import annotations

import unittest
from datetime import datetime

from app import config


class TestMarketStatus(unittest.TestCase):
    def setUp(self) -> None:
        if hasattr(config._holiday_sets, "_cache"):
            del config._holiday_sets._cache  # type: ignore[attr-defined]

    def test_weekend_is_closed(self) -> None:
        sat = datetime(2026, 12, 19, 10, 30)  # 周六
        self.assertEqual(config.market_status(sat), "休市（周末）")
        self.assertFalse(config.is_trading(sat))

    def test_statutory_holiday_is_closed(self) -> None:
        # 这两个日期在本次优化前被误判为"盘中"
        for day in (datetime(2026, 10, 1, 10, 30), datetime(2026, 1, 1, 10, 30)):
            with self.subTest(day=day):
                self.assertEqual(config.market_status(day), "休市（法定节假日）")
                self.assertFalse(config.is_trading(day))

    def test_2027_holidays(self) -> None:
        # 国务院办公厅 2026-11-05 通知的工作日法定假日
        days = [
            datetime(2027, 1, 1),    # 元旦 周五
            datetime(2027, 2, 5),    # 春节 周五
            datetime(2027, 2, 8),    # 春节 周一
            datetime(2027, 4, 5),    # 清明 周一
            datetime(2027, 5, 3),    # 劳动节 周一
            datetime(2027, 6, 9),    # 端午 周三
            datetime(2027, 9, 15),   # 中秋 周三
            datetime(2027, 10, 4),   # 国庆 周一
        ]
        for day in days:
            with self.subTest(day=day.date()):
                self.assertFalse(config.is_trading(day.replace(hour=10, minute=30)))

    def test_2027_makeup_weekends_stay_closed(self) -> None:
        # 调休上班日均为周末，A 股周末休市，仍应判定为休市
        for day in (datetime(2027, 1, 31), datetime(2027, 5, 8), datetime(2027, 10, 9)):
            with self.subTest(day=day.date()):
                self.assertFalse(config.is_trading(day.replace(hour=10, minute=30)))

    def test_2027_normal_workday_open(self) -> None:
        self.assertTrue(config.is_trading(datetime(2027, 3, 10, 10, 30)))  # 周三，非假日

    def test_2025_corrected_holidays(self) -> None:
        # 官方核验：端午调休 6/2(周一)休假；旧表误列 5/6、5/27~29 已修正
        self.assertFalse(config.is_trading(datetime(2025, 6, 2, 10, 30)))   # 端午调休
        for wrong in (datetime(2025, 5, 6), datetime(2025, 5, 27), datetime(2025, 5, 29)):
            with self.subTest(day=wrong.date()):
                self.assertTrue(config.is_trading(wrong.replace(hour=10, minute=30)))  # 普通工作日

    def test_2026_corrected_holidays(self) -> None:
        # 官方核验：国庆放到 10/7，10/8(周四)正常开市；5/6(周三)非假期
        self.assertTrue(config.is_trading(datetime(2026, 10, 8, 10, 30)))
        self.assertTrue(config.is_trading(datetime(2026, 5, 6, 10, 30)))

    def test_normal_trading_day(self) -> None:
        day = datetime(2026, 12, 15, 10, 30)  # 周二，非节假日
        self.assertEqual(config.market_status(day), "盘中")
        self.assertTrue(config.is_trading(day))

    def test_intraday_phases(self) -> None:
        d = datetime(2026, 12, 15)
        cases = [
            (9, 20, "集合竞价"),
            (9, 40, "盘中"),
            (12, 0, "午间休市"),
            (14, 0, "盘中"),
            (15, 30, "休市"),
        ]
        for hour, minute, expected in cases:
            with self.subTest(time=f"{hour}:{minute}"):
                self.assertEqual(config.market_status(d.replace(hour=hour, minute=minute)), expected)

    def test_holiday_priority_over_weekday(self) -> None:
        # 节假日即便是工作日也必须休市
        closed, reason = config.is_closed_day(datetime(2026, 10, 1))
        self.assertTrue(closed)
        self.assertIn("法定节假日", reason)

    def test_configured_holiday_override(self) -> None:
        # 通过缓存注入模拟配置覆盖，验证 extra_trading_days 优先级高于 holidays
        config._holiday_sets._cache = (  # type: ignore[attr-defined]
            frozenset({"2026-12-15"}), frozenset({"2026-12-15"})
        )
        self.assertTrue(config.is_trading(datetime(2026, 12, 15, 10, 30)))


class TestNormalizeCodes(unittest.TestCase):
    def test_mixed_separators_and_prefixes(self) -> None:
        raw = "sh600519, sz000001; 300750 830001 123"
        self.assertEqual(
            config.normalize_codes(raw),
            ["600519", "000001", "300750", "830001"],
        )

    def test_list_input_dedup(self) -> None:
        raw = ["600519", "SH600519", "000001", "bad"]
        self.assertEqual(config.normalize_codes(raw), ["600519", "000001"])

    def test_invalid_input(self) -> None:
        self.assertEqual(config.normalize_codes(None), [])
        self.assertEqual(config.normalize_codes(123), [])


class TestNormalizeDateStrings(unittest.TestCase):
    def test_valid_and_invalid(self) -> None:
        raw = ["2026-10-01", "2026/10/02", "bad", "2026-10-05, 2026-10-06"]
        self.assertEqual(
            config.normalize_date_strings(raw),
            ["2026-10-01", "2026-10-05", "2026-10-06"],
        )


if __name__ == "__main__":
    unittest.main()
