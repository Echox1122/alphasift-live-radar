"""批量回填日线历史到本地 daily_kline（研究/验证取样用，不接任何交易接口）。

用法：
    python tools/backfill.py --universe 100 --days 400 --source baostock
    python tools/backfill.py --codes 600519,000001
    python tools/backfill.py --codes-file codes.txt --interval 0.3 --force

特性：
- 断点续传：本地已有 >= --min-bars 根且最后一根在 --fresh-days 天内，默认跳过（--force 不跳）；
- 限速：每只之间 sleep --interval 秒，避免把免费数据源打到限流（东财 push2 限流约 5 分钟起）；
- 进度：每只打印一行，结束汇总成功/跳过/失败/新增行数与耗时；
- 默认 source=baostock：会话复用后约 1.5 秒/只，比默认 auto 少一次东财限流等待。
"""
from __future__ import annotations

import argparse
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

# 允许 `python tools/backfill.py` 直接运行（把仓库根加入 sys.path）
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import kline  # noqa: E402


def _parse_codes(text: str) -> list[str]:
    out, seen = [], set()
    cleaned = text.replace("，", ",").replace(" ", ",").replace("\r", ",").replace("\n", ",")
    for token in cleaned.split(","):
        code = token.strip().zfill(6) if token.strip().isdigit() else ""
        if len(code) == 6 and code.isdigit() and code not in seen:
            seen.add(code)
            out.append(code)
    return out


def pick_codes_from_universe(n: int, exclude_st: bool = True) -> list[str]:
    """从本地股票池缓存等距抽样 n 只（确定性、覆盖代码分布），默认剔除 ST/退市。"""
    from app.universe import get_universe

    rows = get_universe()
    rows = sorted(rows, key=lambda r: r.get("code", ""))
    if exclude_st:
        rows = [r for r in rows if "ST" not in r.get("name", "").upper() and "退" not in r.get("name", "")]
    if n >= len(rows):
        return [r["code"] for r in rows]
    step = len(rows) / n
    return [rows[int(i * step)]["code"] for i in range(n)]


def plan(codes: list[str], *, min_bars: int = 120, fresh_days: int = 5, force: bool = False,
         days: int = 400, grace_days: int = 14) -> tuple[list[str], list[str]]:
    """断点续传：本地数据"足够新 + 足够多 + 已经覆盖到 --days 那么久"才跳过。

    只看根数和新鲜度会漏判——原来只有 1 年历史、现在要补 3 年时，根数够、也新鲜，
    但首根日期明显晚于 today-days，必须重拉（full 模式）。grace_days 给上市较晚的新股留容差。
    """
    todo: list[str] = []
    skipped: list[str] = []
    today = date.today()
    earliest_needed = (today - timedelta(days=days) + timedelta(days=grace_days)).isoformat()
    for code in codes:
        rows = kline.load_kline(code) if not force else []
        ok = False
        if rows and len(rows) >= min_bars:
            try:
                fresh = (today - datetime.fromisoformat(rows[-1]["date"]).date()).days <= fresh_days
                covered = str(rows[0]["date"]) <= earliest_needed
                ok = fresh and covered
            except ValueError:
                ok = False
        (skipped if ok else todo).append(code)
    return todo, skipped


def backfill(
    codes: list[str],
    *,
    days: int = 400,
    interval: float = 0.3,
    min_bars: int = 120,
    fresh_days: int = 5,
    force: bool = False,
    source: str = "baostock",
    sleep: Callable[[float], None] = time.sleep,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """顺序回填，返回汇总 {todo, skipped, ok, failed[], rows, seconds}。"""
    started = time.time()
    todo, skipped = plan(codes, min_bars=min_bars, fresh_days=fresh_days, force=force, days=days)
    ok, rows_total = 0, 0
    failed: list[dict[str, str]] = []
    say = log or (lambda _msg: None)
    say(f"待回填 {len(todo)} 只，跳过 {len(skipped)} 只（本地已足够新），数据源 {source}，回看 {days} 天")
    for i, code in enumerate(todo, 1):
        try:
            # 待回填的代码要么本地没数据、要么历史不够长，统一按整段重拉（UPSERT 覆盖已有行）
            added = kline.update_kline(code, source=source, lookback_days=days, full=True)
        except Exception as exc:  # noqa: BLE001 - 单只失败不能拖垮整批
            failed.append({"code": code, "error": str(exc)})
            say(f"[{i}/{len(todo)}] {code} 失败：{exc}")
            continue
        if added > 0:
            ok += 1
            rows_total += added
            say(f"[{i}/{len(todo)}] {code} 成功，新增/更新 {added} 根")
        elif kline.load_kline(code, limit=1):
            ok += 1
            say(f"[{i}/{len(todo)}] {code} 无新数据（本地已有）")
        else:
            failed.append({"code": code, "error": "无数据（数据源不可用或该代码无日线）"})
            say(f"[{i}/{len(todo)}] {code} 失败：无数据")
        if i < len(todo) and interval > 0:
            sleep(interval)
    elapsed = time.time() - started
    return {
        "todo": len(todo),
        "skipped": len(skipped),
        "ok": ok,
        "failed": failed,
        "rows": rows_total,
        "seconds": round(elapsed, 1),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="批量回填日线历史到本地 daily_kline")
    parser.add_argument("--codes", default="", help="逗号分隔的 6 位代码")
    parser.add_argument("--codes-file", default="", help="每行一个代码的文件")
    parser.add_argument("--universe", type=int, default=0, help="从本地股票池等距抽样 N 只")
    parser.add_argument("--limit", type=int, default=0, help="最终最多回填 N 只")
    parser.add_argument("--days", type=int, default=400, help="向前回看自然日数（默认 400，约 260 个交易日）")
    parser.add_argument("--interval", type=float, default=0.3, help="每只之间休眠秒数（限速，默认 0.3）")
    parser.add_argument("--min-bars", type=int, default=120, help="断点续传判定：至少多少根才跳过（默认 120）")
    parser.add_argument("--fresh-days", type=int, default=5, help="断点续传判定：最后一根在几天内算新鲜（默认 5）")
    parser.add_argument("--source", default="baostock", choices=["auto", "akshare", "baostock"])
    parser.add_argument("--force", action="store_true", help="忽略断点续传，全部重拉")
    parser.add_argument("--quiet", action="store_true", help="只打印汇总")
    args = parser.parse_args(argv)

    codes: list[str] = []
    if args.codes:
        codes.extend(_parse_codes(args.codes))
    if args.codes_file:
        path = Path(args.codes_file)
        codes.extend(_parse_codes(path.read_text(encoding="utf-8")))
    if args.universe:
        codes.extend(pick_codes_from_universe(args.universe))
    # 去重保序
    seen: set[str] = set()
    codes = [c for c in codes if not (c in seen or seen.add(c))]
    if not codes:
        parser.error("至少给出 --codes / --codes-file / --universe 之一")
    if args.limit > 0:
        codes = codes[: args.limit]

    result = backfill(
        codes,
        days=args.days,
        interval=args.interval,
        min_bars=args.min_bars,
        fresh_days=args.fresh_days,
        force=args.force,
        source=args.source,
        log=(lambda _m: None) if args.quiet else print,
    )
    try:
        kline.close_baostock()  # 复用会话，收尾时主动登出，避免进程挂着不退出
    except Exception:
        pass
    print(
        f"完成：待回填 {result['todo']} 只，成功 {result['ok']} 只，跳过 {result['skipped']} 只，"
        f"失败 {len(result['failed'])} 只，新增/更新 {result['rows']} 根，耗时 {result['seconds']}s"
    )
    if result["failed"]:
        print("失败清单：" + "、".join(f["code"] for f in result["failed"][:20]))
    print("下一步：python tools/score_eval.py   # 用本地日线做评分分层检验")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
