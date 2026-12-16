from __future__ import annotations

import json
import threading
import time
import urllib.parse
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import store
from .ai import explain_signal
from .config import (
    BASE_DIR,
    is_trading,
    load_config,
    load_env,
    market_status,
    normalize_codes,
    save_config,
)
from .quotes import fetch_all
from .signals import SignalEngine
from .universe import get_universe

HOST = "127.0.0.1"
PORT = 8767
INDEX_PATH = BASE_DIR / "app" / "index.html"

config: dict[str, Any] = load_config()
engine = SignalEngine()
lock = threading.RLock()
stop_event = threading.Event()

state: dict[str, Any] = {
    "status": "启动中",
    "market_status": market_status(),
    "last_scan": None,
    "next_scan": None,
    "scan_seconds": None,
    "universe_count": 0,
    "quote_count": 0,
    "last_error": None,
    "partial_failures": 0,
    "tech_coverage": {},
    "top_signals": [],
    "watchlist": [],
    "alerts": [],
    "ai_configured": False,
}

universe: list[dict[str, Any]] = []
universe_map: dict[str, dict[str, Any]] = {}
latest_quotes: dict[str, dict[str, Any]] = {}
latest_signals: list[dict[str, Any]] = []
last_universe_load: float = 0.0
last_prune: float = 0.0

# 指标接口内存缓存：同一代码+模式在 TTL 内直接复用上次结果，避免重复算 pandas / 重复联网。
# _indicator_locks 做同代码并发去重：慢查询只跑一次，其余请求排队后命中缓存。
INDICATOR_CACHE_SECONDS = 60
_indicator_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_indicator_locks: dict[str, threading.Lock] = {}
_indicator_cache_lock = threading.Lock()


def clear_indicator_cache() -> None:
    """清空指标缓存（测试与配置变更时调用）。"""
    with _indicator_cache_lock:
        _indicator_cache.clear()


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


BREADTH_BUCKETS = (
    ("≥7%", 7.0, None),
    ("3~7%", 3.0, 7.0),
    ("0~3%", 0.0, 3.0),
    ("-3~0%", -3.0, 0.0),
    ("-7~-3%", -7.0, -3.0),
    ("≤-7%", None, -7.0),
)


def _breadth(signals: list[dict[str, Any]]) -> dict[str, Any]:
    """市场宽度：上涨/下跌家数、平均涨跌、7 档涨跌分布（前端实时柱状图用）。"""
    counts = [0] * len(BREADTH_BUCKETS)
    up = down = flat = 0
    total_chg = 0.0
    for s in signals:
        try:
            chg = float(s.get("change_pct") or 0.0)
        except (TypeError, ValueError):
            chg = 0.0
        total_chg += chg
        if chg > 0:
            up += 1
        elif chg < 0:
            down += 1
        else:
            flat += 1
        for i, (_label, lo, hi) in enumerate(BREADTH_BUCKETS):
            if (lo is None or chg >= lo) and (hi is None or chg < hi):
                counts[i] += 1
                break
    n = len(signals)
    return {
        "total": n,
        "up": up,
        "down": down,
        "flat": flat,
        "up_ratio": round(up * 100.0 / n, 1) if n else 0.0,
        "avg_change": round(total_chg / n, 2) if n else 0.0,
        "buckets": [
            {"label": label, "n": counts[i], "pct": round(counts[i] * 100.0 / n, 1) if n else 0.0}
            for i, (label, _lo, _hi) in enumerate(BREADTH_BUCKETS)
        ],
    }


def load_universe_if_needed(force: bool = False) -> None:
    global universe, universe_map, last_universe_load
    with lock:
        cfg = dict(config)
        age = time.time() - last_universe_load
        need = force or not universe or age >= int(cfg.get("universe_refresh_minutes", 30)) * 60
    if not need:
        return
    try:
        rows = get_universe(force=force)
        with lock:
            universe = rows
            universe_map = {row["code"]: row for row in rows}
            last_universe_load = time.time()
            state["universe_count"] = len(rows)
    except Exception as exc:
        with lock:
            state["last_error"] = f"股票池更新失败：{exc}"


def scan_once(force: bool = False) -> None:
    global latest_quotes, latest_signals
    with lock:
        cfg = dict(config)
        status = market_status()
        state["market_status"] = status
        state["status"] = "扫描中"
    if not force and not is_trading() and not cfg.get("scan_outside_hours"):
        with lock:
            state["status"] = "休市，保留最近数据"
            state["last_scan"] = now_text()
            state["next_scan"] = None
        return

    try:
        load_universe_if_needed(force=False)
        with lock:
            codes = [row["code"] for row in universe]
            universe_snapshot = dict(universe_map)
            cfg = dict(config)
        if not codes:
            raise RuntimeError("股票池为空，无法扫描")
        fetch_errors: list[str] = []
        quotes, elapsed = fetch_all(
            codes,
            batch_size=int(cfg.get("quote_batch_size", 500)),
            max_workers=int(cfg.get("max_workers", 2)),
            errors_out=fetch_errors,
        )
        ts = now_text()
        trading_now = is_trading()
        signals, alerts = engine.update(
            quotes,
            universe_snapshot,
            cfg,
            trading=trading_now,
            ts=ts,
        )
        # 盘中动量信号：给全部信号挂上 momentum，命中者取前 momentum_candidate_n 只送入技术面候选池
        try:
            from . import momentum
            mom = momentum.evaluate(signals, cfg)
        except Exception as exc:  # noqa: BLE001
            mom = {"enabled": False, "top": [], "hits": 0, "candidates": [], "error": str(exc)}
        # 候选池叠加技术面分并重排（只读本地 K 线缓存，零网络等待；失败不影响主流程）
        try:
            from . import market_tech  # 延迟导入（依赖 pandas 计算指标）
            tech_coverage = market_tech.annotate(signals, cfg, extra_codes=mom.get("candidates") or [])
        except Exception as exc:  # noqa: BLE001
            tech_coverage = {"enabled": False, "error": str(exc), "note": "技术面叠加不可用，排名仅按异动分"}
        momentum_list = mom.get("top") or []
        breadth = _breadth(signals)
        store.save_snapshot(ts, quotes)
        for alert in alerts:
            store.save_alert(alert)

        # 真实盘中评分留痕：只在交易时段写，每个交易日每只保留当日最后一轮扫描（UPSERT 覆盖）。
        # 非交易时段不写，避免用盘后静默行情把收盘前那一刻的分数冲掉。
        archive_rows = 0
        archive_error = ""
        if trading_now and bool(cfg.get("scan_archive_enabled", True)):
            try:
                archive_rows = store.save_scan_archive(ts[:10], ts, signals)
            except Exception as exc:  # noqa: BLE001 - 留痕失败不能拖垮扫描主流程
                archive_error = str(exc)
        archive_state = state.get("archive")
        if archive_rows:
            archive_state = {"date": ts[:10], "rows": archive_rows, "updated_at": ts, "error": None}
        elif archive_error:
            archive_state = {"date": ts[:10], "rows": 0, "updated_at": ts, "error": archive_error}

        with lock:
            latest_quotes = quotes
            latest_signals = signals
            top_signals = signals[: int(cfg.get("top_signals", 30))]
            watch_rows = [
                next((s for s in signals if s["code"] == code), {"code": code, "name": universe_snapshot.get(code, {}).get("name", "")})
                for code in cfg.get("watchlist", [])
            ]
            # 分时迷你图数据：只给榜单/动量/自选股带最近 30 轮价格，避免 state 过大
            spark_codes = list(dict.fromkeys(
                [s.get("code") for s in top_signals]
                + [s.get("code") for s in momentum_list]
                + [s.get("code") for s in watch_rows]
            ))
            spark_fn = getattr(engine, "spark_map", None)
            try:
                spark = spark_fn([c for c in spark_codes if c]) if callable(spark_fn) else {}
            except Exception:  # noqa: BLE001
                spark = {}
            momentum_meta = {
                "enabled": bool(mom.get("enabled")),
                "hits": int(mom.get("hits") or 0),
                "shown": len(momentum_list),
                "candidates": len(mom.get("candidates") or []),
                "extra_in_pool": int(tech_coverage.get("extra") or 0) if isinstance(tech_coverage, dict) else 0,
                "min_score": mom.get("min_score"),
                "error": mom.get("error"),
            }
            state.update(
                {
                    "status": "运行中",
                    "last_scan": ts,
                    "next_scan": time.strftime("%H:%M:%S", time.localtime(time.time() + int(cfg.get("scan_interval_seconds", 60)))),
                    "scan_seconds": round(elapsed, 2),
                    "quote_count": len(quotes),
                    "last_error": None,
                    "partial_failures": 0,
                    "tech_coverage": tech_coverage,
                    "archive": archive_state,
                    "breadth": breadth,
                    "momentum": momentum_list,
                    "momentum_meta": momentum_meta,
                    "spark": spark,
                    "top_signals": top_signals,
                    "watchlist": watch_rows,
                    "alerts": store.recent_alerts(100),
                    "ai_configured": bool(load_env().get("OPENAI_API_KEY")),
                }
            )
            if fetch_errors:
                # 部分批次失败：保留已取得行情，但显式记录缺失，便于排查 quote_count 偏少
                state["partial_failures"] = len(fetch_errors)
                state["last_error"] = f"部分行情批次失败({len(fetch_errors)})：" + "；".join(fetch_errors[:3])
        global last_prune
        if time.time() - last_prune > 3600:
            store.prune(7)
            try:
                store.prune_scan_archive(int(cfg.get("scan_archive_keep_days", 400)))
            except Exception:
                pass
            try:
                from . import kline  # 延迟导入：未装可选依赖时不影响主流程
                kline.prune_kline(400)
            except Exception:
                pass
            last_prune = time.time()
    except Exception as exc:
        with lock:
            state["status"] = "扫描失败"
            state["last_error"] = str(exc)
            state["last_scan"] = now_text()
            if not state["top_signals"]:
                state["top_signals"] = []
            state["alerts"] = store.recent_alerts(100)


def scan_loop() -> None:
    scan_once(force=True)
    while not stop_event.wait(2):
        with lock:
            interval = int(config.get("scan_interval_seconds", 60))
            last = state.get("last_scan")
        elapsed = 999
        if last:
            try:
                elapsed = (datetime.now() - datetime.strptime(last, "%Y-%m-%d %H:%M:%S")).total_seconds()
            except Exception:
                elapsed = 999
        if elapsed >= interval:
            scan_once(force=False)


def prefetch_watchlist() -> dict[str, Any] | None:
    """预取自选股日线（启动时按需触发，也可由 /api/kline/prefetch 主动调用）。"""
    try:
        from . import kline  # 延迟导入
        with lock:
            codes = list(config.get("watchlist", []))
            limit = int(config.get("kline_prefetch_limit", 30))
            source = str(config.get("kline_prefetch_source", "auto"))
        return kline.prefetch(codes, limit=limit, source=source)
    except Exception as exc:  # noqa: BLE001 - 预取失败不影响主流程
        with lock:
            state["last_error"] = f"K线预取失败：{exc}"
        return None


_AUTOFILL_TRIED: set[str] = set()


def autofill_loop() -> None:
    """后台渐进补数据：把异动候选里缺日线的票按小批量补齐，逐步提高技术面覆盖。

    默认关闭（kline_autofill_enabled=false）；开启后每轮只补 kline_autofill_batch 只，
    同一只在一个进程生命周期内只尝试一次，避免对无效代码反复打数据源。
    """
    while not stop_event.wait(max(5, int(config.get("kline_autofill_interval_seconds", 30)))):
        if not config.get("kline_autofill_enabled", False):
            continue
        if not is_trading() and not config.get("scan_outside_hours"):
            continue
        with lock:
            top_n = int(config.get("scan_tech_top_n", 60))
            batch_n = max(1, int(config.get("kline_autofill_batch", 3)))
            pending = [s["code"] for s in latest_signals[:top_n]
                       if not s.get("technical") and s["code"] not in _AUTOFILL_TRIED][:batch_n]
        if not pending:
            continue
        _AUTOFILL_TRIED.update(pending)
        try:
            from . import kline
            kline.prefetch(pending, limit=len(pending))
        except Exception:  # noqa: BLE001 - 补数据失败不影响主流程
            pass


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def send_json(self, data: Any, status: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_html(self) -> None:
        body = INDEX_PATH.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _cached_indicator(self, key: str, ttl: int) -> dict[str, Any] | None:
        if ttl <= 0:
            return None
        with _indicator_cache_lock:
            hit = _indicator_cache.get(key)
        if not hit:
            return None
        stored_at, payload = hit
        if time.time() - stored_at > ttl:
            return None
        return payload

    def _serve_indicators(self, query: dict[str, list[str]]) -> None:
        """个股技术指标（可选增强）。只输出客观数值与观察提示，不给买卖结论。"""
        from . import indicators, kline, scoring  # 延迟导入：pandas/数据源缺失不影响主程序

        code = (query.get("code") or [""])[0].strip()
        code = "".join(ch for ch in code if ch.isdigit())[:6]
        if len(code) != 6:
            self.send_json({"error": "invalid_code", "note": "需要6位股票代码"}, 400)
            return
        offline = (query.get("offline") or [""])[0] == "1"
        force = (query.get("refresh") or [""])[0] == "1"
        ttl = int(config.get("indicator_cache_seconds", INDICATOR_CACHE_SECONDS) or 0)
        key = f"{code}:{1 if offline else 0}"

        if not force:
            cached = self._cached_indicator(key, ttl)
            if cached is not None:
                self.send_json({**cached, "cached": True})
                return
        with _indicator_cache_lock:
            code_lock = _indicator_locks.setdefault(code, threading.Lock())
        with code_lock:
            # 拿到锁后再查一次：可能刚才排在别的请求后面，缓存已被填好
            if not force:
                cached = self._cached_indicator(key, ttl)
                if cached is not None:
                    self.send_json({**cached, "cached": True})
                    return
            try:
                kd = kline.get_kline(code, min_bars=35, allow_network=not offline, force=force)
                tech = indicators.calculate(kd["rows"])
                with lock:
                    meta = universe_map.get(code, {})
                    sig = next((s for s in latest_signals if s.get("code") == code), None)
                alert_score = (sig or {}).get("score")
                payload = {
                    "code": code,
                    "name": meta.get("name", "") or (sig or {}).get("name", ""),
                    "industry": meta.get("industry", ""),
                    "price": (sig or {}).get("price", 0.0),
                    "change_pct": (sig or {}).get("change_pct", 0.0),
                    "alert_score": alert_score,
                    "kline": {k: v for k, v in kd.items() if k != "rows"},
                    "technical": tech,
                    "chart": indicators.chart_series(kd["rows"], 90),
                    "scoring": scoring.evaluate(alert_score, tech),
                    "disclaimer": "仅客观技术数值与异动提示，不构成投资建议；不提供买卖点、目标价或收益承诺。",
                }
                if ttl > 0:
                    with _indicator_cache_lock:
                        _indicator_cache[key] = (time.time(), payload)
                self.send_json({**payload, "cached": False})
            except Exception as exc:
                self.send_json({"error": "indicators_failed", "note": str(exc)}, 500)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        if path in ("/", "/index.html"):
            self.send_html()
        elif path == "/api/state":
            with lock:
                self.send_json({**state})
        elif path == "/api/config":
            with lock:
                self.send_json({**config, "ai_configured": bool(load_env().get("OPENAI_API_KEY"))})
        elif path == "/api/search":
            term = (query.get("q") or [""])[0].strip().upper()
            with lock:
                rows = universe
            rows = [row for row in rows if term in row.get("code", "") or term in row.get("name", "").upper()]
            self.send_json(rows[:30])
        elif path == "/api/indicators":
            self._serve_indicators(query)
        elif path == "/api/ai/explain":
            code = (query.get("code") or [""])[0].strip()
            cached = store.get_explanation(code) if code else None
            if cached:
                self.send_json(cached)
                return
            with lock:
                signal = next((s for s in latest_signals if s.get("code") == code), None)
            if not signal:
                self.send_json({"error": "signal_not_found"}, 404)
                return
            result = explain_signal(signal)
            store.save_explanation(code, result)
            self.send_json(result)
        elif path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
        else:
            self.send_json({"error": "not_found"}, 404)

    def do_POST(self) -> None:
        global config, latest_quotes, latest_signals
        path = self.path.split("?", 1)[0]
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception:
            self.send_json({"error": "invalid_json"}, 400)
            return

        if path in ("/api/config", "/api/watchlist"):
            with lock:
                merged = dict(config)
                if path == "/api/watchlist":
                    merged["watchlist"] = normalize_codes(payload.get("watchlist"))
                else:
                    merged.update(payload)
                config = save_config(merged)
                engine.reset()
                state["ai_configured"] = bool(load_env().get("OPENAI_API_KEY"))
            scan_once(force=True)
            self.send_json({"ok": True, "config": config})
        elif path == "/api/refresh":
            scan_once(force=True)
            self.send_json({"ok": True})
        elif path == "/api/alerts/clear":
            store.clear_alerts()
            with lock:
                state["alerts"] = []
            self.send_json({"ok": True})
        elif path == "/api/kline/prefetch":
            from . import kline  # 延迟导入

            codes = payload.get("codes")
            if not codes:
                with lock:
                    codes = list(config.get("watchlist", []))
            elif isinstance(codes, str):
                codes = normalize_codes(codes)
            limit = int(payload.get("limit") or 30)
            source = str(payload.get("source") or "auto")
            try:
                result = kline.prefetch(codes, limit=limit, source=source)
            except Exception as exc:
                self.send_json({"error": "prefetch_failed", "note": str(exc)}, 500)
                return
            self.send_json({"ok": True, **result})
        else:
            self.send_json({"error": "not_found"}, 404)


def main() -> None:
    store.init_db()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    worker = threading.Thread(target=scan_loop, name="full-market-scanner", daemon=True)
    worker.start()
    if config.get("kline_prefetch_on_start"):
        threading.Thread(target=prefetch_watchlist, name="kline-prefetch", daemon=True).start()
    if config.get("kline_autofill_enabled"):
        threading.Thread(target=autofill_loop, name="kline-autofill", daemon=True).start()
    print(f"AlphaSift Live Radar started: http://{HOST}:{PORT}/")
    print(f"Config: {BASE_DIR / 'config.json'}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        server.server_close()
        try:
            from . import kline
            kline.close_baostock()
        except Exception:
            pass


if __name__ == "__main__":
    main()
