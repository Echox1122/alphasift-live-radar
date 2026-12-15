"""前端静态检查：确认 partial_failures 提示元素与渲染逻辑存在。"""
from __future__ import annotations

import unittest
from pathlib import Path

from app.config import BASE_DIR

INDEX = BASE_DIR / "app" / "index.html"


class TestUiPartialFailures(unittest.TestCase):
    def setUp(self) -> None:
        self.html = INDEX.read_text(encoding="utf-8")

    def test_badge_element_exists(self) -> None:
        self.assertIn('id="quoteBadge"', self.html)

    def test_render_uses_partial_failures(self) -> None:
        self.assertIn("d.partial_failures", self.html)

    def test_badge_toggle_present(self) -> None:
        self.assertIn('classList.toggle("show",pf>0)', self.html)


class TestUiScanTech(unittest.TestCase):
    """扫描结果里技术面/综合分列的静态检查。"""

    def setUp(self) -> None:
        self.html = INDEX.read_text(encoding="utf-8")

    def test_coverage_element_exists(self) -> None:
        self.assertIn('id="techCoverage"', self.html)
        self.assertIn("d.tech_coverage", self.html)

    def test_table_headers_updated(self) -> None:
        self.assertIn("<th>技术面</th>", self.html)
        self.assertIn("<th>综合分</th>", self.html)

    def test_rows_use_technical_and_composite(self) -> None:
        self.assertIn("s.technical", self.html)
        self.assertIn("s.composite", self.html)
        self.assertIn("s.composite_level", self.html)
        self.assertIn('colspan="13"', self.html)  # 表头列数与占位行一致


if __name__ == "__main__":
    unittest.main()
