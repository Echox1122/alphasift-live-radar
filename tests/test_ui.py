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


if __name__ == "__main__":
    unittest.main()
