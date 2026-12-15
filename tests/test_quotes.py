"""quotes 模块回归测试：腾讯行情行解析（离线，不打网络）。"""
from __future__ import annotations

import unittest

from app.quotes import parse_quote_line


def build_line(fields: dict[int, str]) -> str:
    arr = [""] * 40
    arr[1] = "贵州茅台"
    arr[2] = "600519"
    arr[3] = "1500.00"
    arr[4] = "1480.00"
    arr[5] = "1495.00"
    arr[6] = "12345"
    arr[30] = "20261215103000"
    arr[31] = "20.00"
    arr[32] = "1.35"
    arr[33] = "1510.00"
    arr[34] = "1490.00"
    arr[37] = "18500.5"
    for idx, val in fields.items():
        arr[idx] = val
    return 'v_sh600519="' + "~".join(arr) + '";'


class TestParseQuoteLine(unittest.TestCase):
    def test_valid_line(self) -> None:
        quote = parse_quote_line(build_line({}))
        self.assertIsNotNone(quote)
        self.assertEqual(quote["code"], "600519")
        self.assertEqual(quote["price"], 1500.0)
        self.assertEqual(quote["change_pct"], 1.35)
        self.assertEqual(quote["time"], "2026-12-15 10:30:00")
        self.assertEqual(quote["amount_wan"], 18500.5)

    def test_malformed_line(self) -> None:
        self.assertIsNone(parse_quote_line("garbage"))
        self.assertIsNone(parse_quote_line('v_sh600519="1~2~3";'))

    def test_bad_numbers_default_zero(self) -> None:
        quote = parse_quote_line(build_line({32: "N/A", 37: ""}))
        self.assertIsNotNone(quote)
        self.assertEqual(quote["change_pct"], 0.0)
        self.assertEqual(quote["amount_wan"], 0.0)


if __name__ == "__main__":
    unittest.main()
