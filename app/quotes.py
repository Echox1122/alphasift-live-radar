from __future__ import annotations

import re
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from .universe import market_prefix

TENCENT_URL = "https://qt.gtimg.cn/q="
HEADERS = {"User-Agent": "Mozilla/5.0 AlphaSift-Live-Radar/0.1"}
LINE_RE = re.compile(r'^v_(\w+)="(.*)";?$')


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _float(fields: list[str], index: int) -> float:
    try:
        return float(fields[index])
    except (ValueError, IndexError):
        return 0.0


def parse_quote_line(line: str) -> dict[str, Any] | None:
    match = LINE_RE.match(line.strip())
    if not match:
        return None
    fields = match.group(2).split("~")
    if len(fields) < 38:
        return None
    raw_time = fields[30] if len(fields) > 30 else ""
    quote_time = (
        f"{raw_time[0:4]}-{raw_time[4:6]}-{raw_time[6:8]} "
        f"{raw_time[8:10]}:{raw_time[10:12]}:{raw_time[12:14]}"
        if len(raw_time) >= 14
        else ""
    )
    return {
        "code": fields[2],
        "name": fields[1],
        "price": _float(fields, 3),
        "prev_close": _float(fields, 4),
        "open": _float(fields, 5),
        "volume": _float(fields, 6),
        "time": quote_time,
        "change": _float(fields, 31),
        "change_pct": _float(fields, 32),
        "high": _float(fields, 33),
        "low": _float(fields, 34),
        "amount_wan": _float(fields, 37),
    }


def fetch_batch(codes: list[str]) -> dict[str, dict[str, Any]]:
    if not codes:
        return {}
    symbols = [market_prefix(code) + code for code in codes]
    req = urllib.request.Request(TENCENT_URL + ",".join(symbols), headers=HEADERS)
    with _opener().open(req, timeout=15) as response:
        text = response.read().decode("gbk", errors="ignore")
    result: dict[str, dict[str, Any]] = {}
    for line in text.splitlines():
        quote = parse_quote_line(line)
        if quote and quote.get("code"):
            result[quote["code"]] = quote
    return result


def fetch_all(
    codes: list[str],
    *,
    batch_size: int = 500,
    max_workers: int = 2,
    delay_between_batches: float = 0.12,
    errors_out: list[str] | None = None,
) -> tuple[dict[str, dict[str, Any]], float]:
    """批量拉取全市场行情。

    errors_out: 可选列表，回填失败批次信息。部分批次失败时不再静默——
    调用方可据此上报 state，避免 quote_count 偏少却无从排查。
    """
    started = time.time()
    batches = [codes[i : i + batch_size] for i in range(0, len(codes), batch_size)]
    quotes: dict[str, dict[str, Any]] = {}
    errors: list[str] = []

    def run(batch: list[str]) -> dict[str, dict[str, Any]]:
        try:
            return fetch_batch(batch)
        except Exception as exc:
            errors.append(f"{len(batch)} codes: {exc}")
            return {}

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = []
        for batch in batches:
            futures.append(executor.submit(run, batch))
            time.sleep(delay_between_batches)
        for future in as_completed(futures):
            quotes.update(future.result())

    if errors_out is not None:
        errors_out.clear()
        errors_out.extend(errors)
    if not quotes:
        raise RuntimeError("all quote batches failed: " + "; ".join(errors[:3]))
    return quotes, time.time() - started
