"""盘中动量信号：从实时扫描快照里识别"正在加速上攻"的个股，并送入技术面候选池。

口径（0-100 分，只用到当前快照与本轮变化，不含未来数据，也不构成买卖建议）：
- 本轮涨速 poll_change_pct：+1.5% 及以上给满 25 分（下跌 / 不涨为 0）；
- 当日涨幅 change_pct：+6% 及以上给满 20 分（只取正值）；
- 日内位置 pos = (price - low) / (high - low)：越贴近当日高点越强，0~20 分（一字板按中间值 10 分）；
- 量能 volume_ratio：放大 5 倍及以上给满 20 分；
- 活跃度 amount_wan：成交额 3000 万及以上给满 5 分；
- 形态确认：本轮上涨 + 当日上涨 + 贴近日内高点(>=0.8)，再加 10 分。

信号触发（hit）：动量分 >= momentum_min_score（默认 55），且本轮上涨、当日上涨。
触发信号按动量分取前 momentum_top_n（默认 30）只展示，其中前 momentum_candidate_n（默认 15）只
额外进入技术面候选池（market_tech.annotate 的 extra_codes），让它们也能被算技术面/综合分。
"""
from __future__ import annotations

from typing import Any

THRESHOLDS = ((70.0, "强"), (55.0, "中"), (0.0, "弱"))


def _num(value: Any, default: float = 0.0) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    return v if v == v else default


def _clamp(value: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, value))


def _level(score: float) -> str:
    return next(label for threshold, label in THRESHOLDS if score >= threshold)


def momentum_for(signal: dict[str, Any], min_score: float = 55.0) -> dict[str, Any]:
    """单只股票的盘中动量快照：score/level/pos/reasons/hit。"""
    price = _num(signal.get("price"))
    high = _num(signal.get("high"))
    low = _num(signal.get("low"))
    poll = _num(signal.get("poll_change_pct"))
    chg = _num(signal.get("change_pct"))
    vr = _num(signal.get("volume_ratio"))
    amount = _num(signal.get("amount_wan"))

    pos = (price - low) / (high - low) if high > low else 0.5
    pos = _clamp(pos)
    confirm = poll > 0 and chg > 0 and pos >= 0.8

    score = (
        25.0 * _clamp(poll / 1.5)
        + 20.0 * _clamp(chg / 6.0)
        + 20.0 * pos
        + 20.0 * _clamp(vr / 5.0)
        + 5.0 * _clamp(amount / 3000.0)
        + (10.0 if confirm else 0.0)
    )
    score = round(min(100.0, score), 1)

    reasons: list[str] = []
    if poll >= 1.5:
        reasons.append(f"本轮加速 +{poll:.2f}%")
    elif poll > 0.8:
        reasons.append(f"本轮走强 +{poll:.2f}%")
    if chg >= 6.0:
        reasons.append(f"当日大涨 {chg:+.2f}%")
    elif chg > 0:
        reasons.append(f"当日上涨 {chg:+.2f}%")
    if pos >= 0.85:
        reasons.append("贴近日内高点")
    if vr >= 3.0:
        reasons.append(f"放量 {vr:.1f}x")
    if amount >= 3000.0 and len(reasons) < 4:
        reasons.append("成交活跃")

    hit = score >= min_score and poll > 0 and chg > 0
    return {
        "score": score,
        "level": _level(score),
        "pos": round(pos, 3),
        "confirm": confirm,
        "hit": hit,
        "reasons": reasons[:4],
    }


def evaluate(signals: list[dict[str, Any]], cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """给全部信号挂上 s["momentum"]，返回 {enabled, top, hits, candidates, ...}。

    top：命中信号按动量分降序的前 momentum_top_n 只（引用原 signal 字典，后续 annotate 会就地补
    technical/composite）；candidates：其中前 momentum_candidate_n 只的代码，交给候选池扩容。
    """
    cfg = cfg or {}
    enabled = bool(cfg.get("momentum_enabled", True))
    min_score = _num(cfg.get("momentum_min_score", 55), 55.0)
    top_n = max(1, int(_num(cfg.get("momentum_top_n", 30), 30)))
    cand_n = max(0, int(_num(cfg.get("momentum_candidate_n", 15), 15)))
    if not enabled or not signals:
        return {"enabled": enabled, "top": [], "hits": 0, "candidates": [],
                "candidate_n": cand_n, "min_score": min_score, "total": len(signals)}

    for s in signals:
        s["momentum"] = momentum_for(s, min_score=min_score)
    hits = [s for s in signals if s["momentum"]["hit"]]
    hits.sort(key=lambda x: (x["momentum"]["score"], _num(x.get("score"))), reverse=True)
    top = hits[:top_n]
    candidates = [s["code"] for s in top[:cand_n]] if cand_n else []
    return {
        "enabled": True,
        "top": top,
        "hits": len(hits),
        "candidates": candidates,
        "candidate_n": cand_n,
        "min_score": min_score,
        "total": len(signals),
    }
