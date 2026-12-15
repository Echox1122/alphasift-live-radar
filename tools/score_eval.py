"""评分分层检验 CLI：用本地日线检验"综合分/技术面分是否对未来收益有区分度"。

用法：
    python tools/score_eval.py                          # 用本地所有 >=60 根日线的股票
    python tools/score_eval.py --min-bars 80 --start 2025-06-01 --horizons 1,3,5
    python tools/score_eval.py --codes 600519,000001 --out data/eval

输出：终端表格 + data/eval/score_eval_<时间戳>.json（便于留档对比）。
口径与局限（每次运行都会打印）：
- 技术面分严格只用到当日及以前的日线，前向收益取该股自身第 t+h 个交易日收盘（停牌不填补）；
- 真实盘中异动分无法回溯，这里用"日线代理异动分"（涨跌幅/量比/成交额）替代，已在字段名上标注；
- 未计交易成本、涨跌停与流动性约束，未做样本外切分与多重检验校正，**不能当策略回测结论**；
- 只做统计描述，不构成任何买卖建议。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd  # noqa: E402

from app import kline, score_check, score_history  # noqa: E402
from app.config import DATA_DIR  # noqa: E402

SCORE_COLS = ["tech", "composite", "proxy_alert"]
DIM_COLS = ["d_ma", "d_macd", "d_rsi", "d_boll", "d_volume"]

LIMITS = """\
口径与局限：
1. 技术面分只用当日及以前的日线（rolling/ewm 因果），前向收益取该股自身第 t+h 个交易日收盘，停牌缺行不填补；
2. 真实盘中异动分无法回溯，composite / proxy_alert 里的异动侧是"日线代理"（涨跌幅/量比/成交额），与线上 alert_score 不同源；
3. 未计交易成本、涨跌停无法成交、流动性冲击，未做样本外切分与多重检验校正；
4. 以上均为统计描述，t 值仅供参考，不构成策略有效性的结论，更不构成任何买卖建议。"""


def _width(text: Any) -> int:
    return sum(2 if ord(ch) > 0x2E7F else 1 for ch in str(text))


def fmt_table(headers: list[str], rows: list[list[Any]]) -> str:
    widths = []
    for i, head in enumerate(headers):
        col = [_width(r[i]) for r in rows] or [0]
        widths.append(max([_width(head)] + col))

    def line(cells: Iterable[Any]) -> str:
        return "  ".join(str(c) + " " * (widths[i] - _width(c)) for i, c in enumerate(cells))

    out = [line(headers), "  ".join("-" * w for w in widths)]
    for row in rows:
        out.append(line(["--" if c is None else c for c in row]))
    return "\n".join(out)


def build_panel(
    codes: list[str],
    *,
    min_bars: int = 60,
    start: str = "",
    horizons: tuple[int, ...] = (1, 3, 5),
    panel_start: str = "",
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """把多只股票的打分表拼成一张面板。返回 (panel, meta)。

    panel_start：固定标的池——只保留"首根日线不晚于该日期"的股票，
    保证分段检验时各区间横截面一致（避免某年只有新股/只有老股）。
    """
    frames: list[pd.DataFrame] = []
    used: list[str] = []
    for code in codes:
        rows = kline.load_kline(code)
        if len(rows) < min_bars:
            continue
        if panel_start and str(rows[0]["date"]) > panel_start:
            continue
        df = score_history.score_series(rows)
        df["code"] = code
        frames.append(score_check.forward_returns(df, horizons))
        used.append(code)
    if not frames:
        return pd.DataFrame(), {"codes": 0, "rows": 0, "start": None, "end": None, "used_codes": []}
    panel = pd.concat(frames, ignore_index=True)
    if start:
        panel = panel[panel["date"] >= start].reset_index(drop=True)
    meta = {
        "codes": len(used),
        "rows": int(len(panel)),
        "start": str(panel["date"].min()) if len(panel) else None,
        "end": str(panel["date"].max()) if len(panel) else None,
        "used_codes": used,
    }
    return panel, meta


def run(panel: pd.DataFrame, horizons: tuple[int, ...], min_codes: int) -> dict[str, Any]:
    """产出全部统计：分档表 + 横截面 Rank IC（分数列 + 单维度列）。"""
    tables: dict[str, list[dict[str, Any]]] = {}
    ics: list[dict[str, Any]] = []
    for col in SCORE_COLS:
        for h in horizons:
            tables[f"{col}|h{h}"] = score_check.level_table(panel, col, h)
    for col in SCORE_COLS + DIM_COLS:
        for h in horizons:
            res = score_check.rank_ic(panel, col, h, min_codes=min_codes)
            res["col"] = col
            ics.append(res)
    return {"tables": tables, "ic": ics}


def _regime_series(panel: pd.DataFrame, window: int = 60) -> pd.Series:
    """按"市场状态"给日期打标签：等权市场指数在 window 日均线上方记 上行，下方记 下行。

    等权指数用面板内全部股票当日收益的均值累乘（不依赖外部指数）；均线未成形的前
    window 个交易日不标注（返回 None），避免刚开头几十天被误判。
    """
    data = panel[["date", "code", "close"]].copy()
    data["close"] = pd.to_numeric(data["close"], errors="coerce")
    data = data.sort_values(["code", "date"])
    data["ret"] = data.groupby("code")["close"].pct_change()
    daily = data.groupby("date")["ret"].mean().reindex(sorted(panel["date"].unique())).fillna(0.0)
    index = (1.0 + daily).cumprod()
    ma = index.rolling(int(window), min_periods=int(window)).mean()
    labels = pd.Series([None] * len(index), index=index.index, dtype=object)
    labels[ma.notna() & (index >= ma)] = "上行"
    labels[ma.notna() & (index < ma)] = "下行"
    return labels


def split_panel(panel: pd.DataFrame, mode: str = "none", regime_window: int = 60) -> list[tuple[str, pd.DataFrame]]:
    """按区间切面板：none=整段，year=自然年，half=半年（YYYYH1/YYYYH2），regime=市场状态（上行/下行）。"""
    if panel.empty or mode == "none":
        return [("全区间", panel)]
    if mode == "year":
        keys = panel["date"].astype(str).str.slice(0, 4)
    elif mode == "half":
        year = panel["date"].astype(str).str.slice(0, 4)
        month = panel["date"].astype(str).str.slice(5, 7).astype(int)
        keys = year + "H" + month.map(lambda m: "1" if m <= 6 else "2")
    elif mode == "regime":
        labels = _regime_series(panel, window=regime_window)
        keyed = panel.assign(_regime=panel["date"].map(labels)).dropna(subset=["_regime"])
        out: list[tuple[str, pd.DataFrame]] = []
        for name in ("上行", "下行"):
            sub = keyed[keyed["_regime"] == name].drop(columns=["_regime"]).reset_index(drop=True)
            if len(sub):
                out.append((name, sub))
        return out
    else:
        raise ValueError(f"unknown split mode: {mode}")
    out: list[tuple[str, pd.DataFrame]] = []
    for key in sorted(keys.unique()):
        sub = panel[keys == key].reset_index(drop=True)
        out.append((str(key), sub))
    return out


def summarize(periods: dict[str, Any], horizons: tuple[int, ...] = (1, 3, 5)) -> list[dict[str, Any]]:
    """把分段结果压成一张对照表：各区间 IC + 综合分最高档与最低档的均值差（强-弱）。

    便于横向比较"负 IC 是否稳定、是否只在某一年/半年出现"，也写进 JSON 方便留档。
    """
    hmax = max(horizons)
    out: list[dict[str, Any]] = []
    for label in sorted(periods.keys()):
        period = periods[label]
        res, meta = period["result"], period["meta"]
        item: dict[str, Any] = {"label": label, "rows": meta.get("rows"),
                                "start": meta.get("start"), "end": meta.get("end")}
        for col in ("composite", "tech"):
            for h in horizons:
                hit = next((x for x in res["ic"] if x.get("col") == col and x.get("horizon") == h), None)
                item[f"{col}_ic_h{h}"] = None if not hit else hit.get("ic")
        table = res["tables"].get(f"composite|h{hmax}") or []
        by_level = {r["level"]: r for r in table}
        strong, weak = by_level.get("强"), by_level.get("弱")
        item["spread"] = round(strong["mean"] - weak["mean"], 3) if strong and weak else None
        item["mono"] = score_check.monotonicity(table)
        out.append(item)
    return out


def print_summary(summary: list[dict[str, Any]], horizons: tuple[int, ...] = (1, 3, 5)) -> None:
    """打印分段对照表（横向看稳定性）。"""
    if not summary:
        return
    hmax = max(horizons)
    headers = ["区间", "样本行数"]
    headers += [f"综合IC h{h}" for h in horizons]
    headers += [f"技术IC h{h}" for h in horizons]
    headers += [f"强-弱 h{hmax}", "单调性"]
    rows = []
    for s in summary:
        row: list[Any] = [s["label"], s["rows"]]
        row += [s.get(f"composite_ic_h{h}") for h in horizons]
        row += [s.get(f"tech_ic_h{h}") for h in horizons]
        row += [s.get("spread"), s.get("mono")]
        rows.append(row)
    print("\n=== 分段汇总（各区间独立计算，逐日横截面 Rank IC）===")
    print(fmt_table(headers, rows))
    print(f"注：IC 单位为相关系数（负值=高分档后续收益偏低）；强-弱为综合分最高档与最低档未来 {hmax} 日均值之差（%）。")


def print_report(result: dict[str, Any], meta: dict[str, Any], panel: pd.DataFrame,
                 horizons: tuple[int, ...], compact: bool = False) -> None:
    """compact=True 用于分段模式：每个区间只打综合分分档表 + IC 全表，避免刷屏。"""
    print(f"样本：{meta['codes']} 只股票，{meta['rows']} 行（{meta['start']} ~ {meta['end']}）")
    valid = {c: int(panel[c].notna().sum()) for c in SCORE_COLS if c in panel.columns}
    print("有效打分行数：" + "，".join(f"{k}={v}" for k, v in valid.items()))

    names = {"tech": "技术面分", "composite": "综合分(代理异动)", "proxy_alert": "日线代理异动分"}
    table_cols = ["composite"] if compact else SCORE_COLS
    for col in table_cols:
        for h in horizons:
            table = result["tables"].get(f"{col}|h{h}") or []
            print(f"\n=== {names.get(col, col)} 分档 vs 未来 {h} 日收益（%） === 单调性：{score_check.monotonicity(table)}")
            if not table:
                print("（样本不足）")
                continue
            rows = [[r["level"], r["n"], r["mean"], r["median"], r["win_rate"]] for r in table]
            print(fmt_table(["分档", "样本数", "均值%", "中位数%", "胜率%"], rows))

    print("\n=== 横截面 Rank IC（逐日 Spearman，对天数取均值）===")
    rows = []
    for item in result["ic"]:
        if item.get("ic") is None:
            continue
        rows.append([item["col"], item.get("horizon"), item["ic"], item.get("ic_std"),
                     item.get("t_stat"), item.get("positive_ratio"), item.get("days")])
    if rows:
        print(fmt_table(["字段", "周期", "IC均值", "IC标准差", "t值", "IC>0占比%", "有效天数"], rows))
    else:
        print("（有效天数不足，无法计算 IC；可增大样本或降低 --min-codes）")

    if not compact:
        print("\n" + LIMITS)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="评分分层检验（研究用，不构成投资建议）")
    parser.add_argument("--codes", default="", help="逗号分隔代码；不传则用本地全部满足 min-bars 的股票")
    parser.add_argument("--limit", type=int, default=0, help="最多取 N 只")
    parser.add_argument("--min-bars", type=int, default=60, help="单只至少多少根日线才纳入（默认 60）")
    parser.add_argument("--start", default="", help="只统计该日期之后（YYYY-MM-DD）")
    parser.add_argument("--horizons", default="1,3,5", help="前向收益周期，逗号分隔（默认 1,3,5）")
    parser.add_argument("--min-codes", type=int, default=10, help="某日至少多少只才计算当日 IC（默认 10）")
    parser.add_argument("--out", default=str(DATA_DIR / "eval"), help="JSON 结果目录")
    parser.add_argument("--split", default="none", choices=["none", "year", "half", "regime"],
                        help="分段检验：year=按自然年，half=按半年，regime=按市场状态（等权指数在均线上下，默认 none=整段）")
    parser.add_argument("--regime-window", type=int, default=60,
                        help="--split regime 时判断上行/下行的均线天数（默认 60）")
    parser.add_argument("--panel-start", default="",
                        help="固定标的池：只保留首根日线不晚于该日期的股票，保证各区间横截面一致")
    args = parser.parse_args(argv)

    horizons = tuple(int(x) for x in args.horizons.replace("，", ",").split(",") if x.strip())
    if args.codes:
        codes = [c.strip().zfill(6) for c in args.codes.replace("，", ",").split(",") if c.strip()]
    else:
        codes = kline.list_codes(min_bars=args.min_bars)
    if args.limit > 0:
        codes = codes[: args.limit]
    if not codes:
        print("本地没有满足条件的日线数据，请先跑：python tools/backfill.py --universe 100")
        return 1

    panel, meta = build_panel(codes, min_bars=args.min_bars, start=args.start, horizons=horizons,
                              panel_start=args.panel_start)
    if panel.empty:
        print("没有可用样本（检查 --min-bars / --start / --panel-start）。")
        return 1

    result: dict[str, Any] | None = None
    periods: dict[str, Any] = {}
    summary: list[dict[str, Any]] = []
    if args.split == "none":
        result = run(panel, horizons, args.min_codes)
        print_report(result, meta, panel, horizons)
    else:
        for label, sub in split_panel(panel, args.split, regime_window=args.regime_window):
            sub_meta = dict(meta)
            sub_meta["rows"] = int(len(sub))
            sub_meta["start"] = str(sub["date"].min()) if len(sub) else None
            sub_meta["end"] = str(sub["date"].max()) if len(sub) else None
            print("\n" + "=" * 24 + f" 区间 {label}（{sub_meta['start']} ~ {sub_meta['end']}）" + "=" * 24)
            sub_res = run(sub, horizons, args.min_codes)
            print_report(sub_res, sub_meta, sub, horizons, compact=True)
            periods[label] = {"meta": {k: v for k, v in sub_meta.items() if k != "used_codes"}, "result": sub_res}
        summary = summarize(periods, horizons)
        print_summary(summary, horizons)
        print("\n" + LIMITS)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = out_dir / f"score_eval_{stamp}.json"
    payload = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "params": {"min_bars": args.min_bars, "start": args.start, "horizons": list(horizons),
                   "min_codes": args.min_codes, "codes": meta["codes"],
                   "split": args.split, "panel_start": args.panel_start,
                   "regime_window": args.regime_window},
        "meta": {k: v for k, v in meta.items() if k != "used_codes"},
        "result": result,
        "periods": periods,
        "summary": summary,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n结果已保存：{path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
