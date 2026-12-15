from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from .config import DATA_DIR

EASTMONEY_URL = "https://data.eastmoney.com/dataapi/xuangu/list"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Referer": "https://data.eastmoney.com/xuangu/",
}
CACHE_PATH = DATA_DIR / "universe.json"


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _to_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def fetch_universe(page_size: int = 2000, max_pages: int = 6) -> list[dict[str, Any]]:
    """Fetch A-share universe and slow-changing fundamentals from EastMoney datacenter."""
    all_items: list[dict[str, Any]] = []
    for page in range(1, max_pages + 1):
        params = {
            "st": "SECURITY_CODE",
            "sr": "1",
            "ps": str(page_size),
            "p": str(page),
            "sty": (
                "SECUCODE,SECURITY_CODE,SECURITY_NAME_ABBR,NEW_PRICE,OPEN_PRICE,"
                "HIGH_PRICE,LOW_PRICE,PRE_CLOSE_PRICE,VOLUME,CHANGE_RATE,"
                "VOLUME_RATIO,DEAL_AMOUNT,TURNOVERRATE,PE9,PBNEWMRQ,"
                "TOTAL_MARKET_CAP,FREE_CAP,INDUSTRY,MAX_TRADE_DATE"
            ),
            "filter": '(MARKET+in+("上交所主板","深交所主板","深交所创业板","上交所科创板","北交所","北京证券交易所"))',
            "source": "SELECT_SECURITIES",
            "client": "WEB",
        }
        url = EASTMONEY_URL + "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers=HEADERS)
        with _opener().open(req, timeout=30) as response:
            payload = json.loads(response.read().decode("utf-8", errors="ignore"))
        if not isinstance(payload, dict) or not payload.get("success"):
            raise RuntimeError(f"universe api error: {payload.get('message', 'unknown')}")
        result = payload.get("result") if isinstance(payload.get("result"), dict) else {}
        items = result.get("data") if isinstance(result.get("data"), list) else []
        all_items.extend(items)
        total = int(result.get("count") or 0)
        if not items or page * page_size >= total:
            break
        time.sleep(0.35)

    cleaned: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in all_items:
        code = str(item.get("SECURITY_CODE") or "").strip().zfill(6)
        if not code.isdigit() or code in seen:
            continue
        seen.add(code)
        cleaned.append(
            {
                "code": code,
                "name": str(item.get("SECURITY_NAME_ABBR") or "").strip(),
                "industry": str(item.get("INDUSTRY") or "").strip(),
                "pe_ratio": _to_float(item.get("PE9")),
                "pb_ratio": _to_float(item.get("PBNEWMRQ")),
                "total_mv": _to_float(item.get("TOTAL_MARKET_CAP")),
                "free_mv": _to_float(item.get("FREE_CAP")),
            }
        )
    if not cleaned:
        raise RuntimeError("universe api returned no rows")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    CACHE_PATH.write_text(json.dumps(cleaned, ensure_ascii=False), encoding="utf-8")
    return cleaned


def load_universe_cache() -> list[dict[str, Any]]:
    if not CACHE_PATH.exists():
        return []
    try:
        data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def get_universe(force: bool = False) -> list[dict[str, Any]]:
    if not force:
        cached = load_universe_cache()
        if cached:
            return cached
    try:
        return fetch_universe()
    except Exception:
        cached = load_universe_cache()
        if cached:
            return cached
        raise


def market_prefix(code: str) -> str:
    """6 位代码 → 市场前缀（sh/sz/bj）。北交所除 4/8 开头外，还有 920 新代码段。"""
    if code.startswith("92"):
        return "bj"
    if code.startswith(("6", "9")):
        return "sh"
    if code.startswith(("0", "3")):
        return "sz"
    if code.startswith(("4", "8")):
        return "bj"
    return "sh"
