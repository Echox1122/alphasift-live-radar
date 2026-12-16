"""盘中评分留痕（scan_archive）连续性检查：有没有漏记的交易日、哪天只跑了半天。

用法：
    python tools/archive_check.py                      # 检查到最后一条留痕日（默认）
    python tools/archive_check.py --end 2026-12-15     # 明确检查到某天（可发现最近几天漏记）
    python tools/archive_check.py --min-rows 4000 --strict --json data/logs/archive_check.json

判定：
- 应有交易日：按内置法定节假日表 + 周末推算（与行情判市同一套 config.is_closed_day）；
- 漏记：应有交易日但 scan_archive 里完全没有数据；
- 末轮偏早：当日最后一轮 updated_at 早于 --cutoff（默认 14:45:00），说明服务收盘前就停了；
- 行数偏少：当日行数少于 --min-rows（默认 0 不检查；全市场约 5500 行/日，可按需设阈值）。
只读本地 SQLite，不联网、不下单，也不构成任何投资建议。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import store  # noqa: E402
from app.config import is_closed_day  # noqa: E402

DEFAULT_CUTOFF = "14:45:00"     # 收盘 15:00，最后一轮扫描正常应晚于此
MARKET_CLOSE = "15:05:00"       # 今天过了这个点才算"已收盘"，之前按进行中处理
_FLAGS = ("进行中", "盘中停更", "末轮偏早", "行数偏少")
STALE_MINUTES = 5               # 交易时段内超过这么久没更新算盘中停更


def _minutes(hhmmss: str) -> int:
    try:
        h, m = hhmmss.split(":")[:2]
        return int(h) * 60 + int(m)
    except (ValueError, AttributeError):
        return -1


def _trading(day: str) -> bool:
    try:
        closed, _ = is_closed_day(datetime.fromisoformat(day))
    except ValueError:
        return False
    return not closed


def trading_days(start: str, end: str) -> list[str]:
    """闭区间 [start, end] 内的应有交易日（考虑周末与内置法定休市日）。"""
    d0, d1 = date.fromisoformat(start), date.fromisoformat(end)
    if d0 > d1:
        return []
    out: list[str] = []
    cur = d0
    while cur <= d1:
        key = cur.isoformat()
        if _trading(key):
            out.append(key)
        cur += timedelta(days=1)
    return out


def default_end(now: datetime | None = None) -> str:
    """默认检查到"最近一个已收盘的交易日"：今天收盘后含今天，盘中/盘前不含今天。"""
    now = now or datetime.now()
    d = now.date()
    if _trading(d.isoformat()) and now.time() >= time.fromisoformat(MARKET_CLOSE):
        return d.isoformat()
    d -= timedelta(days=1)
    for _ in range(40):
        if _trading(d.isoformat()):
            return d.isoformat()
        d -= timedelta(days=1)
    return (now.date() - timedelta(days=1)).isoformat()


def summarize(rows: list[dict[str, Any]], *, min_rows: int = 0, cutoff: str = DEFAULT_CUTOFF,
              today: str = "", now_time: str = "") -> list[dict[str, Any]]:
    """按日汇总留痕：行数、技术面覆盖、首末轮时间、异常标记。"""
    by_day: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_day.setdefault(str(r["date"]), []).append(r)
    out: list[dict[str, Any]] = []
    for day in sorted(by_day):
        items = by_day[day]
        stamps = sorted(str(r.get("updated_at") or "") for r in items if r.get("updated_at"))
        last_at = stamps[-1] if stamps else ""      # UPSERT 设计：整日每行都是当日最后一轮的时间
        tech = sum(1 for r in items if r.get("technical") is not None)
        flags: list[str] = []
        ongoing = bool(today and day == today and now_time and now_time < MARKET_CLOSE)
        if ongoing:
            flags.append("进行中")
            if last_at and _minutes(now_time) - _minutes(last_at[11:19]) > STALE_MINUTES:
                flags.append("盘中停更")     # 交易时段内长期没有新一轮扫描
        elif last_at and last_at[11:19] < cutoff:
            flags.append("末轮偏早")
        if min_rows and len(items) < min_rows:
            flags.append("行数偏少")
        out.append({
            "date": day, "rows": len(items), "tech": tech,
            "last_at": last_at, "flags": flags,
            "ok": not flags or flags == ["进行中"],
        })
    return out


def run_check(rows: list[dict[str, Any]], *, start: str, end: str, min_rows: int = 0,
              cutoff: str = DEFAULT_CUTOFF, now: datetime | None = None) -> dict[str, Any]:
    """汇总 + 应有交易日对比，返回 {days, missing, expected, covered, issues}。"""
    now = now or datetime.now()
    days = summarize(rows, min_rows=min_rows, cutoff=cutoff,
                     today=now.date().isoformat(), now_time=now.strftime("%H:%M:%S"))
    expected = trading_days(start, end) if start and end else [d["date"] for d in days]
    present = {d["date"] for d in days}
    missing = [d for d in expected if d not in present]
    bad_days = [d["date"] for d in days if not d["ok"]]
    return {
        "start": start, "end": end,
        "expected": len(expected), "covered": len(expected) - len(missing),
        "missing": missing, "days": days, "bad_days": bad_days,
        "issues": len(missing) + len(bad_days),
    }


def _width(text: Any) -> int:
    return sum(2 if ord(ch) > 0x2E7F else 1 for ch in str(text))


def fmt_table(headers: list[str], rows: list[list[Any]]) -> str:
    widths = []
    for i, head in enumerate(headers):
        col = [_width(r[i]) for r in rows] or [0]
        widths.append(max([_width(head)] + col))

    def line(cells: list[Any]) -> str:
        return "  ".join(str(c) + " " * (widths[i] - _width(c)) for i, c in enumerate(cells))

    out = [line(headers), "  ".join("-" * w for w in widths)]
    out += [line(r) for r in rows]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="盘中评分留痕连续性检查（只读本地 SQLite）")
    parser.add_argument("--start", default="", help="检查起始日 YYYY-MM-DD（默认最早一条留痕日）")
    parser.add_argument("--end", default="", help="检查结束日 YYYY-MM-DD（默认最近一个已收盘交易日）")
    parser.add_argument("--cutoff", default=DEFAULT_CUTOFF, help="当日最后一轮早于该时刻算末轮偏早（默认 14:45:00）")
    parser.add_argument("--min-rows", type=int, default=0, help="每日至少多少行，低于则标行数偏少（默认 0 不检查）")
    parser.add_argument("--json", default="", help="把检查结果另存为 JSON")
    parser.add_argument("--strict", action="store_true", help="有漏记/异常日时返回非 0 退出码")
    args = parser.parse_args(argv)

    rows = store.load_scan_archive()
    if not rows:
        print("还没有盘中留痕数据：先确保交易时段服务在跑（scan_archive_enabled=true），"
              "并且 scan_archive 表非空。")
        return 1
    dates = sorted({str(r["date"]) for r in rows})
    start = args.start or dates[0]
    end = args.end or max(default_end(), dates[-1])   # 盘中默认含今天（标"进行中"），不漏掉当天已落的数据
    result = run_check(rows, start=start, end=end, min_rows=args.min_rows, cutoff=args.cutoff)

    table_rows = []
    for d in result["days"]:
        flags = "；".join(d["flags"]) if d["flags"] else "正常"
        table_rows.append([d["date"], d["rows"], d["tech"],
                           d["last_at"][11:19], flags])
    print(fmt_table(["日期", "行数", "技术面", "最后更新", "状态"], table_rows))
    print(f"\n检查区间 {start} ~ {end}：应有交易日 {result['expected']} 个，已留痕 {result['covered']} 个，"
          f"漏记 {len(result['missing'])} 个，异常日 {len(result['bad_days'])} 个")
    if result["missing"]:
        print("漏记交易日：" + "、".join(result["missing"]))
    if result["bad_days"]:
        print("异常日：" + "、".join(result["bad_days"]))
    if not result["issues"]:
        print("检查通过：区间内每个交易日都有留痕且末轮时间正常。")
    if args.json:
        out = Path(args.json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"结果已保存：{out}")
    return 1 if (args.strict and result["issues"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
