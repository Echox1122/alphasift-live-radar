"""历史 K 线数据层（可选增强模块）。

设计原则（对应选型结论）：
- AKShare / Baostock 全部延迟导入，未安装时不影响本项目其余功能；
- 前复权口径统一，落 SQLite 的 daily_kline 表，按交易日增量更新；
- 先用本地缓存，联网失败自动降级，绝不因数据源不可用导致主流程崩溃；
- 过滤脏数据（非正价格、最高价<最低价），剔除未来日期，防前视偏差；
- 不含任何实盘交易接口。
"""
from __future__ import annotations

import sqlite3
import threading
import warnings
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from .config import DATA_DIR
from .universe import market_prefix

DB_PATH = DATA_DIR / "radar.db"
KLINE_COLUMNS = ["code", "date", "open", "high", "low", "close", "volume", "amount"]

# baostock 底层是"登录一次拿一条 socket"的会话式接口，反复 login/logout 单只就要 1~2 秒。
# 这里复用会话：首次调用登录一次，之后所有查询共用一个连接；连接异常时自动重登一次。
# 锁是必须的：baostock 客户端非线程安全，并发查询会串数据。
_BS_LOCK = threading.Lock()
_BS_STATE: dict[str, bool] = {"logged_in": False}


def _connect() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def init_kline_table() -> None:
    """在既有 radar.db 中建 K 线表（幂等）。"""
    with _connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS daily_kline (
                code TEXT NOT NULL,
                date TEXT NOT NULL,
                open REAL NOT NULL,
                high REAL NOT NULL,
                low REAL NOT NULL,
                close REAL NOT NULL,
                volume REAL,
                amount REAL,
                PRIMARY KEY (code, date)
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_kline_code_date ON daily_kline(code, date)")


def _to_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def clean_kline(rows: list[dict[str, Any]], code: str,
                today: str | None = None) -> list[dict[str, Any]]:
    """清洗 K 线：统一列、过滤脏数据、去重、剔除未来日期。"""
    today = today or date.today().isoformat()
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for row in rows:
        d = str(row.get("date", ""))[:10]
        if not d or d > today or d in seen:
            continue
        try:
            o = _to_float(row.get("open"))
            h = _to_float(row.get("high"))
            l = _to_float(row.get("low"))
            c = _to_float(row.get("close"))
        except Exception:
            continue
        if min(o, h, l, c) <= 0 or h < l or h < max(o, c) or l > min(o, c):
            continue
        seen.add(d)
        out.append({
            "code": code, "date": d,
            "open": o, "high": h, "low": l, "close": c,
            "volume": _to_float(row.get("volume")),
            "amount": _to_float(row.get("amount")),
        })
    out.sort(key=lambda x: x["date"])
    return out


def fetch_akshare(code: str, start: str, end: str) -> list[dict[str, Any]]:
    """AKShare 日线，前复权。延迟导入，未安装抛明确错误。

    兼容 akshare 版本差异：1.20.46+ 将 stock_zh_a_hist 更名为 stock_zh_a_hist_em
    （参数与返回列一致）。优先新名，回退旧名。
    """
    try:
        import akshare as ak  # type: ignore
    except ImportError as exc:
        raise RuntimeError("未安装 akshare（可选）：pip install akshare") from exc
    hist = getattr(ak, "stock_zh_a_hist_em", None) or getattr(ak, "stock_zh_a_hist", None)
    if hist is None:
        raise RuntimeError("当前 akshare 版本无日线接口档（stock_zh_a_hist_em / stock_zh_a_hist）")
    raw = hist(
        symbol=code, period="daily",
        start_date=start.replace("-", ""), end_date=end.replace("-", ""),
        adjust="qfq",
    )
    rename = {
        "日期": "date", "开盘": "open", "收盘": "close", "最高": "high",
        "最低": "low", "成交量": "volume", "成交额": "amount",
    }
    rows: list[dict[str, Any]] = []
    for _, r in raw.rename(columns=rename).iterrows():
        rows.append({k: r.get(k) for k in ("date", "open", "high", "low", "close", "volume", "amount")})
    return rows


def fetch_baostock(code: str, start: str, end: str) -> list[dict[str, Any]]:
    """Baostock 日线，前复权（adjustflag=2）。延迟导入，会话复用。

    会话复用：首次调用登录一次并保持，后续查询不再 login/logout；
    查询异常（多为长连接被服务端断开）时标记会话失效、重登一次再重试。
    调用方仍无需关心登录状态；进程退出前可调 close_baostock() 优雅登出。
    """
    try:
        import baostock as bs  # type: ignore
    except ImportError as exc:
        raise RuntimeError("未安装 baostock（可选）：pip install baostock") from exc
    prefix = market_prefix(code)
    with _BS_LOCK:
        for attempt in (0, 1):
            if not _BS_STATE["logged_in"]:
                lg = bs.login()
                if getattr(lg, "error_code", "0") != "0":
                    raise RuntimeError(f"baostock 登录失败: {getattr(lg, 'error_msg', '')}")
                _BS_STATE["logged_in"] = True
            try:
                rs = bs.query_history_k_data_plus(
                    f"{prefix}.{code}", "date,open,high,low,close,volume,amount",
                    start_date=start, end_date=end, frequency="d", adjustflag="2",
                )
                if getattr(rs, "error_code", "0") != "0":
                    raise RuntimeError(f"baostock 查询失败: {getattr(rs, 'error_msg', '')}")
                rows: list[dict[str, Any]] = []
                while rs.next():
                    rows.append(dict(zip(rs.fields, rs.get_row_data())))
                return rows
            except Exception:
                # 会话可能已失效：置为未登录，下一轮循环重登重试；第二次仍失败则抛出
                _BS_STATE["logged_in"] = False
                if attempt == 1:
                    raise
    return []


def close_baostock() -> None:
    """优雅登出 baostock（服务退出时调用；不调用也不会残留，进程结束即断开）。"""
    with _BS_LOCK:
        if not _BS_STATE["logged_in"]:
            return
        try:
            import baostock as bs  # type: ignore
            bs.logout()
        except Exception:
            pass
        finally:
            _BS_STATE["logged_in"] = False


def save_kline(rows: list[dict[str, Any]]) -> int:
    """写入 K 线（按 code+date 去重更新）。"""
    if not rows:
        return 0
    init_kline_table()
    with _connect() as conn:
        conn.executemany(
            "INSERT INTO daily_kline (code, date, open, high, low, close, volume, amount) "
            "VALUES (:code, :date, :open, :high, :low, :close, :volume, :amount) "
            "ON CONFLICT(code, date) DO UPDATE SET "
            "open=excluded.open, high=excluded.high, low=excluded.low, close=excluded.close, "
            "volume=excluded.volume, amount=excluded.amount",
            rows,
        )
    return len(rows)


def load_kline(code: str, limit: int | None = None) -> list[dict[str, Any]]:
    """从本地缓存读取 K 线（按日期升序）。"""
    init_kline_table()
    sql = "SELECT " + ", ".join(KLINE_COLUMNS) + " FROM daily_kline WHERE code=? ORDER BY date"
    with _connect() as conn:
        rows = conn.execute(sql, (code,)).fetchall()
    data = [dict(r) for r in rows]
    return data[-limit:] if limit else data


def list_codes(min_bars: int = 0) -> list[str]:
    """列出本地有日线的代码（可按最少根数过滤），供研究/检验脚本使用。"""
    init_kline_table()
    with _connect() as conn:
        rows = conn.execute(
            "SELECT code, COUNT(*) AS n FROM daily_kline GROUP BY code "
            "HAVING COUNT(*) >= ? ORDER BY code",
            (max(0, int(min_bars)),),
        ).fetchall()
    return [r["code"] for r in rows]


def latest_date(code: str) -> str | None:
    init_kline_table()
    with _connect() as conn:
        row = conn.execute("SELECT MAX(date) AS d FROM daily_kline WHERE code=?", (code,)).fetchone()
    return row["d"] if row and row["d"] else None


def update_kline(code: str, source: str = "auto", lookback_days: int = 400, full: bool = False) -> int:
    """增量更新单只股票日线，返回新增/更新条数。联网失败返回 0 并告警。

    full=True 时忽略本地最后日期，直接按 lookback_days 整段重拉（会被 UPSERT 覆盖），
    用于"把历史补长"——增量模式只能往后补，补不了更早的年份。
    """
    init_kline_table()
    last = None if full else latest_date(code)
    today = date.today()
    if last:
        try:
            start = (datetime.fromisoformat(last).date() + timedelta(days=1)).isoformat()
        except ValueError:
            start = (today - timedelta(days=lookback_days)).isoformat()
    else:
        start = (today - timedelta(days=lookback_days)).isoformat()
    end = today.isoformat()
    if start > end:
        return 0
    providers = ["akshare", "baostock"] if source == "auto" else [source]
    for provider in providers:
        try:
            raw = fetch_akshare(code, start, end) if provider == "akshare" else fetch_baostock(code, start, end)
            clean = clean_kline(raw, code, today=end)
            if clean:
                return save_kline(clean)
        except Exception as exc:  # noqa: BLE001 - 数据源不稳定，逐源回退
            warnings.warn(f"K线数据源 {provider} 更新 {code} 失败: {exc}", RuntimeWarning)
    return 0


def _is_fresh(last: str | None, today: date | None = None) -> bool:
    """最后一根 K 线距今天是否在 3 个自然日以内（覆盖周末/小长假）。"""
    if not last:
        return False
    try:
        delta = ((today or date.today()) - datetime.fromisoformat(last).date()).days
    except ValueError:
        return False
    return delta <= 3


def get_kline(code: str, *, min_bars: int = 60, allow_network: bool = True,
              force: bool = False, source: str = "auto") -> dict[str, Any]:
    """主入口：先读缓存，不足/过期则联网增量更新，失败仍返回本地数据。

    返回 dict：rows / bars / fresh / source / note / enough
    """
    rows = load_kline(code)
    last = rows[-1]["date"] if rows else None
    note = ""
    updated = False
    if allow_network and (force or not _is_fresh(last) or len(rows) < min_bars):
        added = update_kline(code, source=source)
        if added:
            rows = load_kline(code)
            last = rows[-1]["date"] if rows else None
            note = f"已更新 {added} 根K线"
            updated = True
        else:
            note = "数据源不可用，使用本地缓存"
    elif not allow_network:
        note = "离线模式，使用本地缓存"
    # 更新后再判定新鲜度，避免"刚拉完却仍显示不新鲜"
    fresh = _is_fresh(last)
    return {
        "rows": rows,
        "bars": len(rows),
        "fresh": fresh,
        "source": "updated" if updated else "local-cache",
        "note": note,
        "enough": len(rows) >= min_bars,
    }


def prune_kline(days: int = 400) -> None:
    """清理过期 K 线，避免长期无限增长。"""
    cutoff = (date.today() - timedelta(days=days)).isoformat()
    init_kline_table()
    with _connect() as conn:
        conn.execute("DELETE FROM daily_kline WHERE date < ?", (cutoff,))


def prefetch(codes: list[str], *, limit: int = 30, lookback_days: int = 400,
             source: str = "auto") -> dict[str, Any]:
    """批量预取（关注池/自选股）日线。

    - 顺序拉取：baostock 会话本就串行，并发只会加剧限流风险；
    - 去重 + 截断到 limit（默认 30，上限 50），防止一次打爆数据源；
    - 单只失败不影响其余，失败明细进 failed，便于前端提示。
    """
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in codes or []:
        code = str(raw).strip()
        if len(code) == 6 and code.isdigit() and code not in seen:
            seen.add(code)
            normalized.append(code)
    limit = max(1, min(50, int(limit)))
    truncated = len(normalized) > limit
    targets = normalized[:limit]

    ok, rows_total, failed = 0, 0, []
    for code in targets:
        try:
            n = update_kline(code, source=source, lookback_days=lookback_days)
        except Exception as exc:  # noqa: BLE001 - 单只失败不能拖垮整批
            failed.append({"code": code, "error": str(exc)})
            continue
        if n > 0:
            ok += 1
            rows_total += n
        elif load_kline(code, limit=1):
            ok += 1  # 返回 0 但本地有数据：视为已是最新
        else:
            failed.append({"code": code, "error": "无数据（数据源不可用或代码无日线）"})
    return {
        "requested": len(targets),
        "ok": ok,
        "rows": rows_total,
        "failed": failed,
        "truncated": truncated,
        "codes": targets,
    }
