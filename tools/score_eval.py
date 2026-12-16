"""评分分层检验 CLI：用本地日线检验"综合分/技术面分是否对未来收益有区分度"。

用法：
    python tools/score_eval.py                          # 用本地所有 >=60 根日线的股票
    python tools/score_eval.py --min-bars 80 --start 2025-06-01 --horizons 1,3,5
    python tools/score_eval.py --codes 600519,000001 --out data/eval
    python tools/score_eval.py --split year --panel-start 2024-01-01
    python tools/score_eval.py --source archive         # 用 scan_archive 真实盘中留痕检验线上评分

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

from app import kline, score_check, score_history, store  # noqa: E402
from app.config import DATA_DIR  # noqa: E402

SCORE_COLS = ["tech", "composite", "proxy_alert"]
DIM_COLS = ["d_ma", "d_macd", "d_rsi", "d_boll", "d_volume"]
# 盘中留痕（scan_archive）里保存的是真实异动分/技术面分/综合分，字段名与日线代理口径区分开
ARCHIVE_COLS = ["composite", "alert", "tech"]
ARCHIVE_NAMES = {"composite": "盘中综合分", "alert": "盘中异动分(真实alert_score)", "tech": "盘中技术面分"}
ARCHIVE_LIMITS = """\
口径与局限（盘中留痕）：
1. 分数来自交易时段最后一轮真实扫描（updated_at 晚于 --archive-min-time 才纳入，默认 14:30:00，避免盘中早段分数混入）；
2. 前向收益：本地日线已回填到该日且之后 h 日齐全的股票用前复权日线（price_src=kline）；否则用留痕里每日记录的 price 序列近似（price_src=archive，未复权、按留痕交易日计数，服务漏跑会缩短实际持有期）；留痕时点距收盘仍有几分钟到半小时的尾盘波动差；
3. 技术面分只覆盖扫描候选池（异动分前 N 只 + 自选股），未覆盖的股票 composite 退回异动分，archive 里 technical 为空；
4. 未计交易成本、涨跌停无法成交、流动性冲击，样本天数少时 IC 置信区间很宽；
5. 以上均为统计描述，不构成策略有效性的结论，更不构成任何买卖建议。"""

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


def run(panel: pd.DataFrame, horizons: tuple[int, ...], min_codes: int,
        cols: list[str] | None = None, dim_cols: list[str] | None = None) -> dict[str, Any]:
    """产出全部统计：分档表 + 横截面 Rank IC（分数列 + 单维度列）。"""
    cols = SCORE_COLS if cols is None else list(cols)
    dim_cols = DIM_COLS if dim_cols is None else list(dim_cols)
    tables: dict[str, list[dict[str, Any]]] = {}
    ics: list[dict[str, Any]] = []
    for col in cols:
        for h in horizons:
            tables[f"{col}|h{h}"] = score_check.level_table(panel, col, h)
    for col in cols + dim_cols:
        for h in horizons:
            res = score_check.rank_ic(panel, col, h, min_codes=min_codes)
            res["col"] = col
            ics.append(res)
    return {"tables": tables, "ic": ics}


def _positive(value: Any) -> float | None:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if v == v and v > 0 else None


def build_archive_panel(*, horizons: tuple[int, ...] = (1, 3, 5), start: str = "",
                        min_time: str = "14:30:00", limit_dates: int = 0) -> tuple[pd.DataFrame, dict[str, Any]]:
    """把 scan_archive（真实盘中评分留痕）拼成检验面板，并计算前向收益。

    min_time：只纳入 updated_at 时间 >= 该值的留痕（默认 14:30:00），保证每只用的是接近收盘的
    最后一轮分数；价格序列仍用该股票的全部留痕日（不因分数过滤而断档）。

    前向收益两种价格来源（列 price_src 标注）：
    - kline：本地 daily_kline 已回填到该日且之后 h 日都有收盘 → 用前复权日线（首选，口径与
      --source kline 一致）；
    - archive：未回填日线的股票（本地 daily_kline 大多只有 371 只）用留痕里每天记录的 price
      组成的价格序列近似：未复权、按留痕交易日计数（服务漏跑的日子会缩短实际持有期）——
      只用来自检"分数有没有区分度"，不能当精确回测收益。
    """
    rows = store.load_scan_archive(start=start, limit_dates=limit_dates)
    empty_meta = {"codes": 0, "rows": 0, "start": None, "end": None, "used_codes": [],
                  "source": "archive", "price_src": {"kline": 0, "archive": 0}}
    if not rows:
        return pd.DataFrame(), empty_meta
    by_code: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_code.setdefault(str(r["code"]), []).append(r)
    frames: list[pd.DataFrame] = []
    used: list[str] = []
    src_rows = {"kline": 0, "archive": 0}
    for code, items in sorted(by_code.items()):
        items = sorted(items, key=lambda r: str(r["date"]))
        # 留痕价格序列（含所有留痕日，不按 min_time 过滤，避免前向收益断档）
        a_dates: list[str] = []
        a_price: list[float] = []
        for r in items:
            p = _positive(r.get("price"))
            if p is not None:
                a_dates.append(str(r["date"]))
                a_price.append(p)
        a_pos = {d: i for i, d in enumerate(a_dates)}
        krows = kline.load_kline(code)
        k_dates = [str(k["date"]) for k in krows]
        k_pos = {d: i for i, d in enumerate(k_dates)}
        k_close = pd.to_numeric(pd.Series([k.get("close") for k in krows]), errors="coerce") if krows else pd.Series([], dtype=float)
        recs: list[dict[str, Any]] = []
        for r in items:
            day = str(r["date"])
            if min_time and str(r.get("updated_at") or "")[11:19] < min_time:
                continue
            use = "archive"
            ki = k_pos.get(day)
            if ki is not None and krows:
                base_k = float(k_close.iloc[ki]) if k_close.iloc[ki] == k_close.iloc[ki] else 0.0
                if base_k > 0 and all(ki + int(h) < len(k_dates) and float(k_close.iloc[ki + int(h)]) == float(k_close.iloc[ki + int(h)])
                                      for h in horizons):
                    use = "kline"
            rec: dict[str, Any] = {
                "date": day, "code": code,
                "tech": r.get("technical"), "alert": r.get("alert"), "composite": r.get("composite"),
                "level": r.get("level"), "updated_at": r.get("updated_at"), "price_src": use,
            }
            if use == "kline":
                assert ki is not None
                base = float(k_close.iloc[ki])
                rec["close"] = base
                for h in horizons:
                    end = float(k_close.iloc[ki + int(h)])
                    rec[f"fwd{int(h)}"] = (end / base - 1.0) * 100.0
            else:
                ai = a_pos.get(day)
                if ai is None:
                    continue          # 既没有可用日线也没有留痕价格
                base = a_price[ai]
                rec["close"] = base
                for h in horizons:
                    j = ai + int(h)
                    rec[f"fwd{int(h)}"] = ((a_price[j] / base - 1.0) * 100.0) if j < len(a_dates) else float("nan")
            src_rows[use] += 1
            recs.append(rec)
        if recs:
            used.append(code)
            frames.append(pd.DataFrame(recs))
    if not frames:
        return pd.DataFrame(), empty_meta
    panel = pd.concat(frames, ignore_index=True)
    if start:
        panel = panel[panel["date"] >= start].reset_index(drop=True)
    meta = {
        "codes": len(used), "rows": int(len(panel)),
        "start": str(panel["date"].min()) if len(panel) else None,
        "end": str(panel["date"].max()) if len(panel) else None,
        "used_codes": used, "source": "archive", "min_time": min_time,
        "price_src": src_rows,
    }
    return panel, meta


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
                 horizons: tuple[int, ...], compact: bool = False,
                 cols: list[str] | None = None, names: dict[str, str] | None = None,
                 limits: str = LIMITS) -> None:
    """compact=True 用于分段模式：每个区间只打综合分分档表 + IC 全表，避免刷屏。"""
    cols = SCORE_COLS if cols is None else list(cols)
    names = names or {"tech": "技术面分", "composite": "综合分(代理异动)", "proxy_alert": "日线代理异动分"}
    print(f"样本：{meta['codes']} 只股票，{meta['rows']} 行（{meta['start']} ~ {meta['end']}）")
    if meta.get("price_src"):
        ps = meta["price_src"]
        print(f"前向收益价格来源：kline(前复权日线)={ps.get('kline', 0)} 行，archive(留痕价格近似)={ps.get('archive', 0)} 行")
    valid = {c: int(panel[c].notna().sum()) for c in cols if c in panel.columns}
    print("有效打分行数：" + "，".join(f"{k}={v}" for k, v in valid.items()))

    table_cols = ["composite"] if compact else cols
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
        print("\n" + limits)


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
    parser.add_argument("--source", default="kline", choices=["kline", "archive"],
                        help="评分来源：kline=日线回溯合成(默认)，archive=scan_archive 真实盘中留痕")
    parser.add_argument("--archive-min-time", default="14:30:00",
                        help="--source archive 时只纳入 updated_at 时间不早于该值的留痕（默认 14:30:00，接近收盘）")
    parser.add_argument("--archive-limit-dates", type=int, default=0,
                        help="--source archive 时最多取最近 N 个交易日（调试用，0=全部）")
    args = parser.parse_args(argv)

    horizons = tuple(int(x) for x in args.horizons.replace("，", ",").split(",") if x.strip())
    is_archive = args.source == "archive"
    cols = ARCHIVE_COLS if is_archive else SCORE_COLS
    dim_cols: list[str] = [] if is_archive else DIM_COLS
    names = ARCHIVE_NAMES if is_archive else None
    limits = ARCHIVE_LIMITS if is_archive else LIMITS
    if is_archive:
        panel, meta = build_archive_panel(horizons=horizons, start=args.start,
                                          min_time=args.archive_min_time,
                                          limit_dates=args.archive_limit_dates)
        if panel.empty:
            print("没有可用的盘中留痕样本：确认服务在交易时段跑过（scan_archive_enabled=true）、"
                  "--archive-min-time 没有过滤掉全部留痕，且留痕当天的日线已在本地 daily_kline 里"
                  "（当天日线一般收盘后更新K线才有，前向收益也要等之后几天才有）。")
            return 1
    else:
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
        result = run(panel, horizons, args.min_codes, cols=cols, dim_cols=dim_cols)
        print_report(result, meta, panel, horizons, cols=cols, names=names, limits=limits)
    else:
        for label, sub in split_panel(panel, args.split, regime_window=args.regime_window):
            sub_meta = dict(meta)
            sub_meta["rows"] = int(len(sub))
            sub_meta["start"] = str(sub["date"].min()) if len(sub) else None
            sub_meta["end"] = str(sub["date"].max()) if len(sub) else None
            print("\n" + "=" * 24 + f" 区间 {label}（{sub_meta['start']} ~ {sub_meta['end']}）" + "=" * 24)
            sub_res = run(sub, horizons, args.min_codes, cols=cols, dim_cols=dim_cols)
            print_report(sub_res, sub_meta, sub, horizons, compact=True, cols=cols, names=names, limits=limits)
            periods[label] = {"meta": {k: v for k, v in sub_meta.items() if k != "used_codes"}, "result": sub_res}
        summary = summarize(periods, horizons)
        print_summary(summary, horizons)
        print("\n" + limits)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = out_dir / f"score_eval_{stamp}.json"
    payload = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "params": {"min_bars": args.min_bars, "start": args.start, "horizons": list(horizons),
                   "min_codes": args.min_codes, "codes": meta["codes"],
                   "split": args.split, "panel_start": args.panel_start,
                   "regime_window": args.regime_window, "source": args.source,
                   "archive_min_time": args.archive_min_time if is_archive else None},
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
