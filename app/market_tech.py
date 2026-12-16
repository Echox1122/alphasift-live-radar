"""全市场扫描的技术面叠加层：给候选异动股附加技术面分与综合分。

为什么不是"全市场每只都现算"：
- A 股约 5200 只，每只都要 200+ 根日线；baostock 单只约 1.5 秒，冷启动全量要数小时，
  塞进 60 秒一轮的扫描周期不现实，也会把免费数据源打到限流；
- 所以扫描内只对"候选池"（异动分靠前的 scan_tech_top_n 只 + 自选股）用本地已缓存的日线
  打分，扫描链路里零网络等待；没有缓存的股票标为未覆盖，综合分退回异动分，排名不丢；
- 想让更多股票有技术面，用关注池预取、页面"预取自选股K线"，或开启 kline_autofill_enabled
  让后台每轮慢慢补候选池里缺日线的票。

口径与边界：
- 只用"最近一个已完成交易日"的日线（不掺当日未收盘 K 线），盘中技术分不漂移；
- 因此按 (code, 最后日期) 记忆化：同一交易日同一只只算一次，之后每轮扫描只是字典命中；
- 至少 20 根日线才给分（MA20/BOLL 所需），不足视为未覆盖；
- 只输出数值与状态描述，不产生买卖点、目标价或收益结论。
"""
from __future__ import annotations

import threading
from typing import Any

from . import scoring

MIN_BARS = 20
_SHORT = {"ma": "均线", "macd": "MACD", "rsi": "RSI", "boll": "BOLL", "volume": "量能"}

_MEMO_LOCK = threading.Lock()
# code -> {"as_of": 最后K线日期, "result": dict | None}；None 表示当日已判定为数据不足
_TECH_MEMO: dict[str, dict[str, Any]] = {}


def clear_memo() -> None:
    with _MEMO_LOCK:
        _TECH_MEMO.clear()


def _brief(parts: list[dict[str, Any]]) -> str:
    return "；".join(
        f"{_SHORT.get(p.get('key', ''), p.get('key', ''))} {p.get('label', '')}"
        for p in parts if p.get("score") is not None
    )


def tech_for(code: str) -> dict[str, Any] | None:
    """单只股票的技术面快照（只读本地缓存，不联网）。未覆盖返回 None。"""
    from . import indicators, kline

    last = kline.latest_date(code)
    if not last:
        return None
    with _MEMO_LOCK:
        hit = _TECH_MEMO.get(code)
    if hit is not None and hit.get("as_of") == last:
        return hit.get("result")

    rows = kline.load_kline(code)
    result: dict[str, Any] | None = None
    if len(rows) >= MIN_BARS:
        try:
            res = scoring.technical_score(indicators.calculate(rows))
        except Exception:  # noqa: BLE001 - 单只算不出来不能影响扫描
            res = {"score": None}
        if res.get("score") is not None:
            result = {
                "score": res["score"],
                "level": res["level"],
                "as_of": str(rows[-1]["date"]),
                "bars": len(rows),
                "brief": _brief(res.get("parts", [])),
            }
    with _MEMO_LOCK:
        _TECH_MEMO[code] = {"as_of": last, "result": result}
    return result


def annotate(signals: list[dict[str, Any]], cfg: dict[str, Any] | None = None,
             extra_codes: list[str] | None = None) -> dict[str, Any]:
    """就地给 candidates 打上 technical / composite / composite_level，并按综合分重排。

    candidates = 异动分前 scan_tech_top_n 只 + 自选股 + extra_codes（盘中动量信号前 N 只，去重）。
    返回覆盖统计（写入 state["tech_coverage"] 供前端展示）。
    """
    cfg = cfg or {}
    enabled = bool(cfg.get("scan_tech_enabled", True))
    if not signals:
        return {"enabled": enabled, "total": 0, "candidates": 0, "covered": 0, "extra": 0, "note": "本轮无信号"}
    if not enabled:
        return {"enabled": False, "total": len(signals), "candidates": 0, "covered": 0, "extra": 0,
                "note": "已在配置中关闭（scan_tech_enabled=false），排名仅按异动分"}

    top_n = max(1, int(cfg.get("scan_tech_top_n", 60) or 60))
    watch = {str(c) for c in (cfg.get("watchlist") or [])}

    targets: list[dict[str, Any]] = list(signals[:top_n])
    seen = {s["code"] for s in targets}
    for s in signals[top_n:]:
        if s.get("code") in watch and s["code"] not in seen:
            targets.append(s)
            seen.add(s["code"])

    # 动量信号扩容：来自 signals 里的同一条字典引用，后续打分结果会直接反映到动量榜
    extra_added = 0
    extra_wanted = [str(c) for c in (extra_codes or [])]
    if extra_wanted:
        by_code = {s.get("code"): s for s in signals}
        for code in extra_wanted:
            if code and code not in seen and code in by_code:
                targets.append(by_code[code])
                seen.add(code)
                extra_added += 1

    covered = 0
    for s in targets:
        try:
            snap = tech_for(s["code"])
        except Exception:  # noqa: BLE001
            snap = None
        s["technical"] = snap
        base = scoring.composite_of(s.get("score"), snap["score"] if snap else None)
        s["composite"] = base["composite"]
        s["composite_level"] = base["level"]
        if snap:
            covered += 1

    # 未进候选池的股票：只按异动分给综合分位（口径统一，前端可直接展示）
    for s in signals:
        if "composite" not in s:
            s["technical"] = None
            s["composite"] = s.get("score")
            s["composite_level"] = scoring.composite_of(s.get("score"), None)["level"]

    signals.sort(
        key=lambda x: (x.get("composite") if x.get("composite") is not None else -1.0, x.get("score", 0.0)),
        reverse=True,
    )
    return {
        "enabled": True,
        "total": len(signals),
        "candidates": len(targets),
        "covered": covered,
        "extra": extra_added,
        "top_n": top_n,
        "note": f"候选 {len(targets)} 只中 {covered} 只有日线缓存并计入技术面（含动量信号扩容 {extra_added} 只）；未覆盖的按异动分参与排序",
    }
