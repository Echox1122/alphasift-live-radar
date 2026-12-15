"""fetch_all 失败上报测试（mock fetch_batch，不打网络）。"""
from __future__ import annotations

import unittest
from unittest import mock

from app import quotes


class TestFetchAllErrors(unittest.TestCase):
    def test_partial_failure_reported(self) -> None:
        # 两批中一批失败：失败信息应回填 errors_out，成功批次仍返回
        batch_calls = {"n": 0}

        def fake_fetch(codes: list[str]) -> dict[str, dict]:
            batch_calls["n"] += 1
            if batch_calls["n"] == 1:
                raise RuntimeError("mock timeout")
            return {"600519": {"code": "600519", "price": 100.0}}

        errors: list[str] = []
        with mock.patch.object(quotes, "fetch_batch", side_effect=fake_fetch):
            result, _ = quotes.fetch_all(
                ["600519", "000001"], batch_size=1, max_workers=2,
                delay_between_batches=0, errors_out=errors,
            )
        self.assertEqual(len(errors), 1)
        self.assertIn("1 codes", errors[0])
        self.assertIn("600519", result)

    def test_all_success_no_errors(self) -> None:
        errors: list[str] = ["stale"]
        with mock.patch.object(quotes, "fetch_batch", return_value={"600519": {"code": "600519"}}):
            result, _ = quotes.fetch_all(
                ["600519"], batch_size=1, max_workers=1,
                delay_between_batches=0, errors_out=errors,
            )
        self.assertEqual(errors, [])
        self.assertIn("600519", result)

    def test_errors_out_optional(self) -> None:
        # 不传 errors_out 时向后兼容，不报错
        with mock.patch.object(quotes, "fetch_batch", return_value={"600519": {"code": "600519"}}):
            result, _ = quotes.fetch_all(["600519"], batch_size=1, delay_between_batches=0)
        self.assertIn("600519", result)

    def test_all_failed_raises(self) -> None:
        with mock.patch.object(quotes, "fetch_batch", side_effect=RuntimeError("down")):
            with self.assertRaises(RuntimeError):
                quotes.fetch_all(["600519", "000001"], batch_size=1,
                                 max_workers=2, delay_between_batches=0)


if __name__ == "__main__":
    unittest.main()
