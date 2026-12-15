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
}


def market_status(now: datetime | None = None) -> str:
    now = now or datetime.now()
    if now.weekday() >= 5:
        return "休市（周末）"
    t = now.time()
    minute = t.hour * 60 + t.minute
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
    CONFIG_PATH.write_text(json.dumps(clean, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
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
