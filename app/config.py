from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
CONFIG_PATH = BASE_DIR / "config.json"
ENV_PATH = BASE_DIR / ".env"

DEFAULT_CONFIG: dict[str, Any] = {
    "scan_interval_seconds": 60,
    "universe_refresh_minutes": 30,
    "quote_batch_size": 500,
    "max_workers": 2,
    "scan_outside_hours": False,
    "watchlist": ["601997", "601117", "600741", "002466", "601233"],
    "alert_daily_change_pct": 3.0,
    "alert_poll_change_pct": 0.8,
    "alert_volume_multiplier": 3.0,
    "min_volume_delta": 1000,
    "alert_cooldown_minutes": 15,
    "top_signals": 30,
    "ai_explain_top_n": 5,
    "holidays": [],            # 追加休市日 YYYY-MM-DD，内置表之外的
    "extra_trading_days": [],  # 调休开市日 YYYY-MM-DD，优先级高于 holidays
    "indicator_cache_seconds": 60,   # /api/indicators 内存缓存秒数，0 表示不缓存
    "kline_prefetch_on_start": False,  # 启动时是否预取自选股日线
    "kline_prefetch_limit": 30,        # 单次预取最多几只
    "kline_prefetch_source": "auto",   # 预取数据源：auto / akshare / baostock
    "scan_tech_enabled": True,         # 扫描时给候选池叠加技术面分与综合分
    "scan_tech_top_n": 60,             # 候选池大小（异动分前 N 只 + 自选股）
    "kline_autofill_enabled": False,   # 后台渐进补候选池日线（默认关闭）
    "kline_autofill_batch": 3,         # 每轮补几只
    "kline_autofill_interval_seconds": 30,  # 每轮间隔（最小 5 秒）
    "scan_archive_enabled": True,      # 交易时段把每轮扫描的 异动分/技术分/综合分 归档到 scan_archive
    "scan_archive_keep_days": 400,     # 评分留痕保留天数（每日每只一行，量很小）
    "momentum_enabled": True,          # 盘中动量信号监测（涨速+日内位置+量能，命中者进入候选池）
    "momentum_min_score": 55.0,        # 动量分达到该值且本轮/当日均上涨才算信号
    "momentum_top_n": 30,              # 动量信号榜最多展示几只
    "momentum_candidate_n": 15,        # 动量信号前 N 只额外进入技术面候选池
}


# A 股法定休市日（含节假日，排除周末；周末由 weekday 单独判断）。
# 内置到 2027 年底；之后可通过 config.json 的 holidays 增量维护，无需改代码。
# 来源：国务院办公厅节假日通知，均经官方原文核验：
#   2025 — 国办发明电〔2024〕12号（2024-11-12）
#   2026 — 国务院办公厅通知（2025-11-04）
#   2027 — 国务院办公厅通知（2026-11-05）
# 注意：只收录"工作日"法定假日；周末由 weekday 判断；调休上班的周末 A 股本就休市，无需加入。
_BUILTIN_HOLIDAYS: frozenset[str] = frozenset({
    # 2025（国办发明电〔2024〕12号；仅工作日）
    # 元旦 1/1(周三)；春节 1/28~2/4 工作日 1/28~1/31、2/3、2/4；清明 4/4(周五)
    "2025-01-01", "2025-01-28", "2025-01-29", "2025-01-30", "2025-01-31",
    "2025-02-03", "2025-02-04", "2025-04-04",
    # 劳动节 5/1~5/5 工作日 5/1、5/2、5/5；端午 5/31~6/2 工作日 6/2
    "2025-05-01", "2025-05-02", "2025-05-05", "2025-06-02",
    # 国庆+中秋 10/1~10/8 工作日 10/1、10/2、10/3、10/6、10/7、10/8
    "2025-10-01", "2025-10-02", "2025-10-03", "2025-10-06", "2025-10-07",
    "2025-10-08",
    # 2026（国务院办公厅 2025-11-04 通知；仅工作日）
    # 元旦 1/1~1/3 工作日 1/1、1/2；春节 2/15~2/23 工作日 2/16~2/20、2/23
    "2026-01-01", "2026-01-02", "2026-02-16", "2026-02-17", "2026-02-18",
    "2026-02-19", "2026-02-20", "2026-02-23",
    # 清明 4/6(周一)；劳动节 5/1~5/5 工作日 5/1、5/4、5/5
    "2026-04-06", "2026-05-01", "2026-05-04", "2026-05-05",
    # 端午 6/19(周五)、中秋 9/25(周五)
    "2026-06-19", "2026-09-25",
    # 国庆 10/1~10/7 工作日 10/1、10/2、10/5、10/6、10/7
    "2026-10-01", "2026-10-02", "2026-10-05", "2026-10-06", "2026-10-07",
    # 2027（国务院办公厅 2026-11-05 通知；仅工作日，周末由 weekday 判断）
    # 元旦 1/1(周五)；1/2、1/3 为周末
    "2027-01-01",
    # 春节 2/5~2/13；其中工作日 2/5、2/8~2/12
    "2027-02-05", "2027-02-08", "2027-02-09", "2027-02-10", "2027-02-11", "2027-02-12",
    # 清明 4/5(周一)；4/3、4/4 为周末
    "2027-04-05",
    # 劳动节 5/1~5/5；其中工作日 5/3~5/5
    "2027-05-03", "2027-05-04", "2027-05-05",
    # 端午 6/9(周三)、中秋 9/15(周三)
    "2027-06-09", "2027-09-15",
    # 国庆 10/1~10/7；其中工作日 10/1、10/4~10/7
    "2027-10-01", "2027-10-04", "2027-10-05", "2027-10-06", "2027-10-07",
})

# 调休工作日：本应周末但 A 股开市（A 股周末通常不开市，此集合一般为空，
# 仅用于兼容极端安排；保留接口便于配置覆盖）。
_BUILTIN_EXTRA_TRADING_DAYS: frozenset[str] = frozenset()


def _holiday_sets() -> tuple[frozenset[str], frozenset[str]]:
    """合并内置节假日与配置覆盖，返回 (休市日, 额外交易日)。结果带缓存。"""
    cached = getattr(_holiday_sets, "_cache", None)
    if cached is not None:
        return cached
    holidays = set(_BUILTIN_HOLIDAYS)
    extra_days = set(_BUILTIN_EXTRA_TRADING_DAYS)
    try:
        cfg = load_config()
        holidays.update(normalize_date_strings(cfg.get("holidays")))
        extra_days.update(normalize_date_strings(cfg.get("extra_trading_days")))
    except Exception:
        pass
    holidays -= extra_days  # 额外交易日优先级高于节假日
    result = (frozenset(holidays), frozenset(extra_days))
    _holiday_sets._cache = result  # type: ignore[attr-defined]
    return result


def invalidate_calendar_cache() -> None:
    """配置变更后调用，使节假日缓存失效（供 save_config 使用）。"""
    if hasattr(_holiday_sets, "_cache"):
        del _holiday_sets._cache  # type: ignore[attr-defined]


def normalize_date_strings(value: Any) -> list[str]:
    """把配置的日期列表规范成 YYYY-MM-DD 字符串。"""
    if isinstance(value, str):
        parts = [value]
    elif isinstance(value, list):
        parts = [str(item) for item in value]
    else:
        return []
    result: list[str] = []
    for part in parts:
        for token in re.split(r"[,，\s;；]+", str(part).strip()):
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", token):
                result.append(token)
    return result


def is_closed_day(day: datetime | None = None) -> tuple[bool, str]:
    """判断是否为休市日，返回 (是否休市, 原因)。"""
    day = day or datetime.now()
    holidays, extra_days = _holiday_sets()
    key = day.strftime("%Y-%m-%d")
    if key in extra_days:
        return False, ""
    if key in holidays:
        return True, "休市（法定节假日）"
    if day.weekday() >= 5:
        return True, "休市（周末）"
    return False, ""


def market_status(now: datetime | None = None) -> str:
    now = now or datetime.now()
    closed, reason = is_closed_day(now)
    if closed:
        return reason
    minute = now.hour * 60 + now.minute
    if 9 * 60 + 15 <= minute < 9 * 60 + 30:
        return "集合竞价"
    if 9 * 60 + 30 <= minute < 11 * 60 + 30:
        return "盘中"
    if 11 * 60 + 30 <= minute < 13 * 60:
        return "午间休市"
    if 13 * 60 <= minute < 15 * 60:
        return "盘中"
    return "休市"


def is_trading(now: datetime | None = None) -> bool:
    return market_status(now) in ("集合竞价", "盘中")


def normalize_codes(value: Any) -> list[str]:
    if isinstance(value, str):
        parts = re.split(r"[,，\s;；]+", value)
    elif isinstance(value, list):
        parts = []
        for item in value:
            parts.extend(re.split(r"[,，\s;；]+", str(item)))
    else:
        parts = []
    result: list[str] = []
    for part in parts:
        code = str(part).strip()
        code = re.sub(r"^(sh|sz|bj)", "", code, flags=re.IGNORECASE)
        if re.fullmatch(r"\d{6}", code) and code not in result:
            result.append(code)
    return result


def load_config() -> dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        try:
            cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
        except Exception:
            pass
    cfg["watchlist"] = normalize_codes(cfg.get("watchlist")) or list(DEFAULT_CONFIG["watchlist"])
    cfg["quote_batch_size"] = max(100, min(500, int(cfg.get("quote_batch_size", 500))))
    cfg["max_workers"] = max(1, min(4, int(cfg.get("max_workers", 2))))
    cfg["scan_interval_seconds"] = max(10, int(cfg.get("scan_interval_seconds", 60)))
    return cfg


def save_config(cfg: dict[str, Any]) -> dict[str, Any]:
    clean = dict(DEFAULT_CONFIG)
    clean.update(cfg)
    clean["watchlist"] = normalize_codes(clean.get("watchlist"))
    clean["quote_batch_size"] = max(100, min(500, int(clean.get("quote_batch_size", 500))))
    clean["max_workers"] = max(1, min(4, int(clean.get("max_workers", 2))))
    clean["scan_interval_seconds"] = max(10, int(clean.get("scan_interval_seconds", 60)))
    clean["top_signals"] = max(1, min(200, int(clean.get("top_signals", 30))))
    clean["holidays"] = normalize_date_strings(clean.get("holidays"))
    clean["extra_trading_days"] = normalize_date_strings(clean.get("extra_trading_days"))
    CONFIG_PATH.write_text(json.dumps(clean, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    invalidate_calendar_cache()
    return clean


def load_env() -> dict[str, str]:
    values: dict[str, str] = {}
    if ENV_PATH.exists():
        for raw in ENV_PATH.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip().strip('"').strip("'")
    for key in ("OPENAI_API_KEY", "LLM_BASE_URL", "LLM_MODEL"):
        if os.environ.get(key):
            values[key] = os.environ[key]
    return values
