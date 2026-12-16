"""tools/score_eval 测试：面板拼装、统计输出、CLI 落盘（全部用合成日线，不打网络）。"""
from __future__ import annotations

import contextlib
import io
import json
import math
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

import pandas as pd

from app import kline
from tools import score_eval


def rows(n: int, drift: float, amp: float = 0.0, start: date | None = None) -> list[dict]:
    start = start or (date(2025, 1, 1))
    out = []
    for i in range(n):
        px = 10 + drift * i + amp * math.sin(i / 3)
        px = max(px, 1.0)
        out.append({
            "code": "600519", "date": (start + timedelta(days=i)).isoformat(),
            "open": px, "high": px * 1.01, "low": px * 0.99, "close": px,
            "volume": 1000 + 50 * (i % 7), "amount": px * 1e5,
        })
    return out


def fake_loader(table: dict[str, list[dict]]):
    def load(code, limit=None):
        data = table.get(code, [])
        return data[-limit:] if limit else data

    return load


class TestBuildPanel(unittest.TestCase):
    def test_panel_shape_and_columns(self) -> None:
        table = {f"{600000 + i:06d}": rows(80, 0.05 * (i - 2), amp=0.3 * i) for i in range(5)}
        with mock.patch.object(kline, "load_kline", side_effect=fake_loader(table)):
            panel, meta = score_eval.build_panel(list(table), min_bars=40, horizons=(1, 3))
        self.assertEqual(meta["codes"], 5)
        self.assertEqual(meta["rows"], 5 * 80)
        self.assertIn("fwd1", panel.columns)
        self.assertIn("fwd3", panel.columns)
        self.assertIn("tech", panel.columns)
        self.assertEqual(panel["code"].nunique(), 5)
        # 前向收益按各自序列算，每只最后 1 行 fwd1 必为 NaN
        self.assertTrue(math.isnan(panel[panel["code"] == "600000"]["fwd1"].iloc[-1]))

    def test_min_bars_filter_and_start_filter(self) -> None:
        table = {"600000": rows(80, 0.05), "000001": rows(30, 0.05)}
        with mock.patch.object(kline, "load_kline", side_effect=fake_loader(table)):
            panel, meta = score_eval.build_panel(list(table), min_bars=60, start="2025-02-01", horizons=(1,))
        self.assertEqual(meta["codes"], 1)
        self.assertEqual(meta["used_codes"], ["600000"])
        self.assertTrue((panel["date"] >= "2025-02-01").all())

    def test_empty(self) -> None:
        with mock.patch.object(kline, "load_kline", return_value=[]):
            panel, meta = score_eval.build_panel(["600519"], min_bars=60)
        self.assertTrue(panel.empty)
        self.assertEqual(meta["codes"], 0)

    def test_panel_start_keeps_only_old_codes(self) -> None:
        old = rows(80, 0.05, start=date(2025, 1, 1))
        new = rows(80, 0.05, start=date(2025, 6, 1))
        table = {"600000": old, "000001": new}
        with mock.patch.object(kline, "load_kline", side_effect=fake_loader(table)):
            panel, meta = score_eval.build_panel(list(table), min_bars=40, horizons=(1,),
                                                 panel_start="2025-01-05")
        self.assertEqual(meta["used_codes"], ["600000"])
        self.assertEqual(panel["code"].unique().tolist(), ["600000"])


class TestSplitPanel(unittest.TestCase):
    def _panel(self) -> pd.DataFrame:
        import pandas as pd
        return pd.DataFrame({
            "date": ["2024-12-31", "2025-01-02", "2025-06-30", "2025-07-01", "2026-03-02"],
            "code": ["600000"] * 5,
            "tech": [50.0, 60.0, 70.0, 80.0, 90.0],
        })

    def test_none_returns_single_segment(self) -> None:
        segs = score_eval.split_panel(self._panel(), "none")
        self.assertEqual(len(segs), 1)
        self.assertEqual(segs[0][0], "全区间")

    def test_by_year(self) -> None:
        segs = score_eval.split_panel(self._panel(), "year")
        self.assertEqual([s[0] for s in segs], ["2024", "2025", "2026"])
        self.assertEqual([len(s[1]) for s in segs], [1, 3, 1])

    def test_by_half(self) -> None:
        segs = score_eval.split_panel(self._panel(), "half")
        self.assertEqual([s[0] for s in segs], ["2024H2", "2025H1", "2025H2", "2026H1"])
        self.assertEqual([len(s[1]) for s in segs], [1, 2, 1, 1])

    def test_by_regime(self) -> None:
        dates = pd.bdate_range("2024-01-01", periods=80).strftime("%Y-%m-%d").tolist()
        px = [10 * (1.02 ** i) if i < 40 else 10 * (1.02 ** 40) * (0.98 ** (i - 40)) for i in range(80)]
        frame = pd.concat([pd.DataFrame({"date": dates, "code": code, "close": px})
                           for code in ("600000", "000001", "300001")], ignore_index=True)
        segs = score_eval.split_panel(frame, "regime", regime_window=10)
        self.assertEqual([s[0] for s in segs], ["上行", "下行"])
        up, down = segs[0][1], segs[1][1]
        cutoff = dates[40]
        self.assertTrue((up["date"] < dates[45]).all())    # 见顶后数日内才跌破均线
        self.assertTrue((down["date"] > cutoff).all())
        self.assertLess(len(up) + len(down), len(frame))   # 均线暖机期被剔除
        self.assertNotIn("_regime", up.columns)
        # 暖机期（前 10 天）不会出现在任何一段里
        self.assertFalse(any(d in set(up["date"]) | set(down["date"]) for d in dates[:9]))

    def test_empty_panel(self) -> None:
        segs = score_eval.split_panel(pd.DataFrame(), "year")
        self.assertEqual(len(segs), 1)

    def test_unknown_mode(self) -> None:
        with self.assertRaises(ValueError):
            score_eval.split_panel(self._panel(), "quarter")


class TestRunAndReport(unittest.TestCase):
    def _panel(self):
        table = {f"{600000 + i:06d}": rows(90, 0.02 * (i + 1), amp=0.2 * i) for i in range(12)}
        with mock.patch.object(kline, "load_kline", side_effect=fake_loader(table)):
            panel, meta = score_eval.build_panel(list(table), min_bars=40, horizons=(1,))
        return panel, meta

    def test_run_structure(self) -> None:
        panel, _ = self._panel()
        result = score_eval.run(panel, (1,), min_codes=5)
        self.assertIn("tech|h1", result["tables"])
        self.assertIn("composite|h1", result["tables"])
        self.assertTrue(len(result["ic"]) == 8 * 1)  # 3 分数列 + 5 维度列
        cols = {item["col"] for item in result["ic"]}
        self.assertEqual(cols, set(score_eval.SCORE_COLS) | set(score_eval.DIM_COLS))

    def test_report_contains_sections(self) -> None:
        panel, meta = self._panel()
        result = score_eval.run(panel, (1,), min_codes=5)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            score_eval.print_report(result, meta, panel, (1,))
        text = buf.getvalue()
        self.assertIn("技术面分", text)
        self.assertIn("Rank IC", text)
        self.assertIn("口径与局限", text)
        self.assertIn("不构成任何买卖建议", text)

    def test_main_writes_json(self) -> None:
        table = {f"{600000 + i:06d}": rows(70, 0.03 * (i + 1), amp=0.1 * i) for i in range(12)}
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(kline, "load_kline", side_effect=fake_loader(table)):
            with contextlib.redirect_stdout(io.StringIO()):
                code = score_eval.main(["--codes", ",".join(table), "--min-bars", "40",
                                        "--horizons", "1", "--min-codes", "5", "--out", tmp])
            self.assertEqual(code, 0)
            files = list(Path(tmp).glob("score_eval_*.json"))
            self.assertEqual(len(files), 1)
            payload = json.loads(files[0].read_text(encoding="utf-8"))
        self.assertIn("result", payload)
        self.assertIn("tables", payload["result"])
        self.assertEqual(payload["params"]["horizons"], [1])

    def test_main_without_data_returns_1(self) -> None:
        with mock.patch.object(kline, "load_kline", return_value=[]), \
             contextlib.redirect_stdout(io.StringIO()):
            code = score_eval.main(["--codes", "600519", "--min-bars", "40"])
        self.assertEqual(code, 1)

    def test_main_split_year_writes_periods(self) -> None:
        table = {f"{600000 + i:06d}": rows(220, 0.02 * (i + 1), start=date(2025, 6, 1)) for i in range(6)}
        buf = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(kline, "load_kline", side_effect=fake_loader(table)):
            with contextlib.redirect_stdout(buf):
                code = score_eval.main(["--codes", ",".join(table), "--min-bars", "40",
                                        "--horizons", "1", "--min-codes", "3",
                                        "--split", "year", "--out", tmp])
            self.assertEqual(code, 0)
            payload = json.loads(next(Path(tmp).glob("score_eval_*.json")).read_text(encoding="utf-8"))
        text = buf.getvalue()
        self.assertIn("区间 2025", text)
        self.assertIn("区间 2026", text)
        self.assertEqual(payload["params"]["split"], "year")
        self.assertEqual(payload["params"]["regime_window"], 60)
        self.assertIsNone(payload["result"])                   # 分段模式不写整段 result
        self.assertIn("2026", payload["periods"])
        self.assertIn("tech|h1", payload["periods"]["2026"]["result"]["tables"])
        self.assertIn("分段汇总", text)
        self.assertEqual([s["label"] for s in payload["summary"]], ["2025", "2026"])
        self.assertIn("composite_ic_h1", payload["summary"][0])
        self.assertIn("mono", payload["summary"][0])

    def test_summarize_spread_and_mono(self) -> None:
        table = [{"level": "强", "n": 10, "mean": 0.4, "median": 0.1, "win_rate": 50.0},
                 {"level": "偏强", "n": 10, "mean": 0.1, "median": 0.1, "win_rate": 50.0},
                 {"level": "中性", "n": 10, "mean": 0.2, "median": 0.1, "win_rate": 50.0},
                 {"level": "偏弱", "n": 10, "mean": 0.0, "median": 0.1, "win_rate": 50.0},
                 {"level": "弱", "n": 10, "mean": -0.2, "median": 0.1, "win_rate": 50.0}]
        periods = {"2025": {
            "meta": {"rows": 50, "start": "2025-01-02", "end": "2025-06-30"},
            "result": {"tables": {"composite|h5": table},
                       "ic": [{"col": "composite", "horizon": 5, "ic": -0.05},
                              {"col": "tech", "horizon": 5, "ic": -0.03}]},
        }}
        out = score_eval.summarize(periods, (5,))
        self.assertEqual(len(out), 1)
        row = out[0]
        self.assertEqual(row["label"], "2025")
        self.assertAlmostEqual(row["spread"], 0.6)          # 强 0.4 - 弱 -0.2
        self.assertEqual(row["mono"], "非单调")
        self.assertAlmostEqual(row["composite_ic_h5"], -0.05)
        self.assertAlmostEqual(row["tech_ic_h5"], -0.03)
        self.assertNotIn("tech_ic_h1", row)                  # 未检验的周期不生成列
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            score_eval.print_summary(out, (5,))
        self.assertIn("强-弱 h5", buf.getvalue())
        self.assertIn("2025", buf.getvalue())
        self.assertEqual(score_eval.print_summary([], (5,)), None)   # 空输入不报错也不打印

    def test_main_panel_start_recorded(self) -> None:
        table = {"600000": rows(80, 0.05, start=date(2025, 1, 1)),
                 "000001": rows(80, 0.05, start=date(2025, 6, 1))}
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(kline, "load_kline", side_effect=fake_loader(table)), \
             contextlib.redirect_stdout(io.StringIO()):
            code = score_eval.main(["--codes", "600000,000001", "--min-bars", "40", "--horizons", "1",
                                    "--min-codes", "2", "--panel-start", "2025-01-05", "--out", tmp])
            payload = json.loads(next(Path(tmp).glob("score_eval_*.json")).read_text(encoding="utf-8"))
        self.assertEqual(code, 0)
        self.assertEqual(payload["params"]["codes"], 1)
        self.assertEqual(payload["params"]["panel_start"], "2025-01-05")


class TestArchiveEval(unittest.TestCase):
    """--source archive：用真实盘中留痕（scan_archive）建面板与统计。"""

    def _fixture(self, n_codes: int = 6, n_days: int = 45):
        dates = [(date(2026, 1, 1) + timedelta(days=i)).isoformat() for i in range(n_days)]
        kline_table: dict[str, list[dict]] = {}
        archive: list[dict] = []
        for k in range(n_codes):
            code = f"{600000 + k:06d}"
            rows = []
            for i, d in enumerate(dates):
                px = 10.0 + 0.1 * i + k
                rows.append({"code": code, "date": d, "open": px, "high": px * 1.01, "low": px * 0.99,
                             "close": px, "volume": 1000, "amount": px * 100})
                score = float((k + 1) * 10 + (i % 5))
                archive.append({"date": d, "code": code, "name": code, "updated_at": d + " 14:55:00",
                                "price": px, "change_pct": 0.5, "alert": score, "technical": None,
                                "tech_as_of": None, "composite": score, "level": "中性"})
            kline_table[code] = rows
        return dates, kline_table, archive

    def test_panel_columns_and_forward_return(self) -> None:
        dates, kline_table, archive = self._fixture()
        with mock.patch.object(score_eval.store, "load_scan_archive", return_value=archive), \
             mock.patch.object(kline, "load_kline", side_effect=fake_loader(kline_table)):
            panel, meta = score_eval.build_archive_panel(horizons=(1, 3))
        self.assertEqual(meta["source"], "archive")
        self.assertEqual(meta["codes"], 6)
        self.assertEqual(meta["rows"], 6 * len(dates))
        for col in ("tech", "alert", "composite", "fwd1", "fwd3", "updated_at", "close", "price_src"):
            self.assertIn(col, panel.columns)
        self.assertEqual(meta["price_src"], {"kline": 6 * (len(dates) - 3), "archive": 18})  # 末尾 3 行日线没有未来 3 日
        first = panel[(panel["code"] == "600000") & (panel["date"] == dates[0])].iloc[0]
        self.assertEqual(first["price_src"], "kline")
        self.assertAlmostEqual(first["fwd1"], (10.1 / 10.0 - 1) * 100, places=6)
        self.assertAlmostEqual(first["fwd3"], (10.3 / 10.0 - 1) * 100, places=6)
        last = panel[(panel["code"] == "600000") & (panel["date"] == dates[-1])].iloc[0]
        self.assertTrue(math.isnan(last["fwd1"]))   # 最后一天没有未来收益

    def test_min_time_filters_early_snapshots(self) -> None:
        dates, kline_table, archive = self._fixture(n_days=5)
        early = dict(archive[0], updated_at=dates[0] + " 10:05:00")   # 早盘留痕
        archive = [early] + archive[1:]
        with mock.patch.object(score_eval.store, "load_scan_archive", return_value=archive), \
             mock.patch.object(kline, "load_kline", side_effect=fake_loader(kline_table)):
            panel, meta = score_eval.build_archive_panel(horizons=(1,), min_time="14:30:00")
        self.assertEqual(meta["rows"], 6 * 5 - 1)
        self.assertNotIn(dates[0], set(panel[(panel["code"] == "600000")]["date"]))
        with mock.patch.object(score_eval.store, "load_scan_archive", return_value=archive), \
             mock.patch.object(kline, "load_kline", side_effect=fake_loader(kline_table)):
            panel_all, meta_all = score_eval.build_archive_panel(horizons=(1,), min_time="")
        self.assertEqual(meta_all["rows"], 6 * 5)
        self.assertIn(dates[0], set(panel_all[(panel_all["code"] == "600000")]["date"]))

    def test_archive_price_fallback_when_no_kline(self) -> None:
        dates, kline_table, archive = self._fixture(n_days=5)
        kline_table.pop("600000")          # 本地没有这只的日线 → 只能用留痕 price 序列
        with mock.patch.object(score_eval.store, "load_scan_archive", return_value=archive), \
             mock.patch.object(kline, "load_kline", side_effect=fake_loader(kline_table)):
            panel, meta = score_eval.build_archive_panel(horizons=(1,), min_time="")
        sub = panel[panel["code"] == "600000"].sort_values("date").reset_index(drop=True)
        self.assertEqual(len(sub), 5)
        self.assertEqual(set(sub["price_src"]), {"archive"})
        self.assertEqual(meta["price_src"], {"kline": 20, "archive": 10})   # 其余 5 只各 4 行 kline + 末行 archive
        self.assertAlmostEqual(sub.loc[0, "fwd1"], (10.1 / 10.0 - 1) * 100, places=6)
        self.assertAlmostEqual(sub.loc[3, "fwd1"], (10.4 / 10.3 - 1) * 100, places=6)
        self.assertTrue(math.isnan(sub.loc[4, "fwd1"]))   # 留痕序列最后一天没有下一日
        other = panel[(panel["code"] == "600001") & (panel["date"] == dates[0])].iloc[0]
        self.assertEqual(other["price_src"], "kline")

    def test_partial_kline_falls_back_per_row(self) -> None:
        dates, kline_table, archive = self._fixture(n_days=4)
        kline_table["600000"] = kline_table["600000"][:2]   # 日线只到第 2 天
        with mock.patch.object(score_eval.store, "load_scan_archive", return_value=archive), \
             mock.patch.object(kline, "load_kline", side_effect=fake_loader(kline_table)):
            panel, meta = score_eval.build_archive_panel(horizons=(1,), min_time="")
        sub = panel[panel["code"] == "600000"].sort_values("date").reset_index(drop=True)
        self.assertEqual(sub["price_src"].tolist(), ["kline", "archive", "archive", "archive"])
        self.assertEqual(meta["price_src"], {"kline": 16, "archive": 8})   # 600000 后 3 行 + 其余 5 只末行
        # 第 2 天（kline 最后一天、没有未来 K 线）用留痕价格接续，收益仍按 10.1→10.2 算
        self.assertAlmostEqual(sub.loc[1, "fwd1"], (10.2 / 10.1 - 1) * 100, places=6)

    def test_empty_archive(self) -> None:
        with mock.patch.object(score_eval.store, "load_scan_archive", return_value=[]):
            panel, meta = score_eval.build_archive_panel()
        self.assertTrue(panel.empty)
        self.assertEqual(meta["source"], "archive")
        buf = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(score_eval.store, "load_scan_archive", return_value=[]), \
             contextlib.redirect_stdout(buf):
            code = score_eval.main(["--source", "archive", "--out", tmp])
        self.assertEqual(code, 1)
        self.assertIn("盘中留痕", buf.getvalue())

    def test_main_archive_writes_json_and_report(self) -> None:
        dates, kline_table, archive = self._fixture(n_days=40)
        buf = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(score_eval.store, "load_scan_archive", return_value=archive), \
             mock.patch.object(kline, "load_kline", side_effect=fake_loader(kline_table)), \
             contextlib.redirect_stdout(buf):
            code = score_eval.main(["--source", "archive", "--horizons", "1,3", "--min-codes", "3", "--out", tmp])
            self.assertEqual(code, 0)
            payload = json.loads(next(Path(tmp).glob("score_eval_*.json")).read_text(encoding="utf-8"))
        text = buf.getvalue()
        self.assertIn("盘中综合分", text)
        self.assertIn("盘中异动分", text)
        self.assertIn("前向收益价格来源", text)
        self.assertEqual(payload["params"]["source"], "archive")
        self.assertEqual(payload["params"]["archive_min_time"], "14:30:00")
        self.assertEqual(payload["meta"]["source"], "archive")
        self.assertEqual(payload["meta"]["price_src"], {"kline": 6 * 37, "archive": 18})  # 每只末尾 3 行用留痕价格
        cols = {item["col"] for item in payload["result"]["ic"]}
        self.assertEqual(cols, {"composite", "alert", "tech"})
        self.assertIn("composite|h1", payload["result"]["tables"])
        self.assertNotIn("proxy_alert|h1", payload["result"]["tables"])

    def test_main_kline_still_default_source(self) -> None:
        table = {"600000": rows(80, 0.05)}
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(kline, "load_kline", side_effect=fake_loader({"600000": table["600000"]})), \
             contextlib.redirect_stdout(io.StringIO()):
            code = score_eval.main(["--codes", "600000", "--min-bars", "40", "--horizons", "1", "--out", tmp])
            payload = json.loads(next(Path(tmp).glob("score_eval_*.json")).read_text(encoding="utf-8"))
        self.assertEqual(code, 0)
        self.assertEqual(payload["params"]["source"], "kline")
        self.assertIsNone(payload["params"]["archive_min_time"])


if __name__ == "__main__":
    unittest.main()
