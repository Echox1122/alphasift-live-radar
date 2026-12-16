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


class TestUiMomentumAndVisuals(unittest.TestCase):
    """界面优化：深色/浅色主题、市场宽度柱状图、盘中动量信号榜、分时迷你图。"""

    def setUp(self) -> None:
        self.html = INDEX.read_text(encoding="utf-8")

    def test_momentum_section(self) -> None:
        self.assertIn('id="momentumRows"', self.html)
        self.assertIn("d.momentum", self.html)
        self.assertIn("d.momentum_meta", self.html)
        self.assertIn("d.spark", self.html)
        self.assertIn("sparkSVG", self.html)
        self.assertIn("posBar", self.html)
        self.assertIn("pickCode", self.html)

    def test_breadth_section(self) -> None:
        self.assertIn('id="breadthBars"', self.html)
        self.assertIn("d.breadth", self.html)
        self.assertIn("renderBreadth", self.html)

    def test_theme_toggle(self) -> None:
        self.assertIn('id="themeToggle"', self.html)
        self.assertIn('data-theme="dark"', self.html)
        self.assertIn("radar-theme", self.html)

    def test_momentum_config_inputs(self) -> None:
        for el in ('id="momMinScore"', 'id="momTopN"', 'id="momCandN"'):
            self.assertIn(el, self.html)
        for key in ("momentum_min_score", "momentum_top_n", "momentum_candidate_n"):
            self.assertIn(key, self.html)


if __name__ == "__main__":
    unittest.main()
