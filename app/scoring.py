"""综合评分层（第 3 步）：技术面强弱维度 + 与盘中异动分的合成。

严格约定（与项目合规红线一致）：
- 只做客观状态的数值刻画与分项拆解，输出的是"状态强弱"描述，不是买卖信号；
- 不输出买卖点、目标价、仓位建议，不承诺任何收益；
- 输入为 indicators.calculate() 的返回（纯 dict），不依赖 pandas，方便单测与复现；
- 任一维度数据不足时该维度不计分，按实际可用维度等权折算到 100 分制；
- 权重与分档阈值集中定义在本文件顶部，改口径只改一处，避免散落。

技术面 5 个维度（各 20 分，合计 100）：
  ma      均线排列：收盘价 / MA5 / MA10 / MA20 的相对位置
  macd    MACD 动能：DIF 与 DEA 的上下关系、柱状值符号、DIF 与零轴关系
  rsi     RSI(12) 位置：按区间分档（强势/偏热/超买/中性/偏弱/超卖）
  boll    BOLL 位置：收盘价在上下轨之间的相对位置（%B）
  volume  量能：最新量比所处区间（放量 / 持平 / 缩量）

综合分 = 0.6 × 盘中异动分 + 0.4 × 技术面分；缺任一维则只保留另一维并显式说明。
"""
from __future__ import annotations

from typing import Any

DIM_MAX = 20.0
WEIGHT_ALERT = 0.6
WEIGHT_TECH = 0.4
# 综合分档（从高到低匹配）
LEVELS: tuple[tuple[float, str], ...] = (
    (75.0, "强"),
    (60.0, "偏强"),
    (40.0, "中性"),
    (25.0, "偏弱"),
    (0.0, "弱"),
)

# RSI(12) 区间规则：(下界含, 上界不含, 得分, 标签)
RSI_ZONES: tuple[tuple[float, float, float, str], ...] = (
    (80.0, float("inf"), 8.0, "超买区"),
    (70.0, 80.0, 14.0, "偏热区"),
    (55.0, 70.0, 20.0, "强势区"),
    (45.0, 55.0, 14.0, "中性区"),
    (30.0, 45.0, 10.0, "偏弱区"),
    (20.0, 30.0, 8.0, "超卖区"),
    (float("-inf"), 20.0, 10.0, "深度超卖区"),
)

# BOLL %B 区间规则：(下界含, 上界不含, 得分, 标签)
BOLL_ZONES: tuple[tuple[float, float, float, str], ...] = (
    (1.0, float("inf"), 8.0, "上轨之外"),
    (0.8, 1.0, 14.0, "上轨附近"),
    (0.5, 0.8, 20.0, "中轨上方"),
    (0.2, 0.5, 12.0, "中轨下方"),
    (float("-inf"), 0.2, 8.0, "下轨附近"),
)

# 量比区间规则：(下界含, 上界不含, 得分, 标签)
VOLUME_ZONES: tuple[tuple[float, float, float, str], ...] = (
    (2.0, float("inf"), 20.0, "显著放量"),
    (1.5, 2.0, 18.0, "明显放量"),
    (1.0, 1.5, 16.0, "温和放量"),
    (0.7, 1.0, 12.0, "量能持平"),
    (0.5, 0.7, 8.0, "缩量"),
    (float("-inf"), 0.5, 5.0, "显著缩量"),
)


def _zone(table: tuple[tuple[float, float, float, str], ...], x: float) -> tuple[float, str]:
    for lo, hi, pts, label in table:
        if lo <= x < hi:
            return pts, label
    return table[-1][2], table[-1][3]


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if f == f else None  # 过滤 NaN


def level_of(score: float | int | None) -> str | None:
    """把 0-100 分数映射为强弱描述；None / NaN 返回 None。"""
    value = _num(score)
    if value is None:
        return None
    return next(label for threshold, label in LEVELS if value >= threshold)


def _part(key: str, name: str, pts: float | None, label: str, detail: str) -> dict[str, Any]:
    return {
        "key": key,
        "name": name,
        "score": round(pts, 1) if pts is not None else None,
        "max": DIM_MAX,
        "label": label,
        "detail": detail,
    }


def _ma_part(ind: dict[str, Any], close: float | None) -> dict[str, Any]:
    ma5 = _num((ind.get("ma5") or {}).get("value"))
    ma10 = _num((ind.get("ma10") or {}).get("value"))
    ma20 = _num((ind.get("ma20") or {}).get("value"))
    if None in (close, ma5, ma10, ma20):
        return _part("ma", "均线排列", None, "数据不足", "需要收盘价与 MA5/MA10/MA20")
    checks = [close > ma5, ma5 > ma10, ma10 > ma20, close > ma20]
    pts = 5.0 * sum(1 for c in checks if c)
    label = ("多头排列", "偏多排列", "均线纠缠", "偏空排列", "空头排列")[4 - sum(checks)]
    detail = (f"收盘 {close:.2f}，MA5 {ma5:.2f}，MA10 {ma10:.2f}，MA20 {ma20:.2f}；"
              f"4 项多头条件满足 {sum(checks)} 项")
    return _part("ma", "均线排列", pts, label, detail)


def _macd_part(ind: dict[str, Any]) -> dict[str, Any]:
    macd = (ind.get("macd") or {}).get("value")
    if not isinstance(macd, dict):
        return _part("macd", "MACD 动能", None, "数据不足", "需要至少 35 根 K 线")
    dif, dea, hist = _num(macd.get("dif")), _num(macd.get("dea")), _num(macd.get("hist"))
    if None in (dif, dea, hist):
        return _part("macd", "MACD 动能", None, "数据不足", "MACD 数值异常")
    pts = 0.0
    pts += 8.0 if dif > dea else 0.0
    pts += 6.0 if hist > 0 else 0.0
    pts += 6.0 if dif > 0 else 0.0
    above = "DIF 在 DEA 上方" if dif > dea else "DIF 在 DEA 下方"
    axis = "零轴上方" if dif > 0 else "零轴下方"
    return _part("macd", "MACD 动能", pts, f"{above}、{axis}",
                 f"DIF {dif:.3f}，DEA {dea:.3f}，柱 {hist:.3f}")


def _rsi_part(ind: dict[str, Any]) -> dict[str, Any]:
    rsi12 = _num((ind.get("rsi12") or {}).get("value"))
    if rsi12 is None:
        return _part("rsi", "RSI(12) 位置", None, "数据不足", "需要至少 13 根 K 线")
    pts, label = _zone(RSI_ZONES, rsi12)
    return _part("rsi", "RSI(12) 位置", pts, label, f"RSI12 = {rsi12:.2f}")


def _boll_part(ind: dict[str, Any], close: float | None) -> dict[str, Any]:
    boll = (ind.get("boll") or {}).get("value")
    if not isinstance(boll, dict) or close is None:
        return _part("boll", "BOLL 位置", None, "数据不足", "需要至少 20 根 K 线")
    upper, lower, mid = _num(boll.get("upper")), _num(boll.get("lower")), _num(boll.get("mid"))
    if None in (upper, lower, mid) or upper <= lower:
        return _part("boll", "BOLL 位置", None, "数据不足", "通道宽度异常")
    pct_b = (close - lower) / (upper - lower)
    pts, label = _zone(BOLL_ZONES, pct_b)
    return _part("boll", "BOLL 位置", pts, label,
                 f"%B = {pct_b:.2f}（上轨 {upper:.2f} / 中轨 {mid:.2f} / 下轨 {lower:.2f}）")


def _volume_part(ind: dict[str, Any]) -> dict[str, Any]:
    vr = _num((ind.get("vol_ratio") or {}).get("value"))
    if vr is None:
        return _part("volume", "量能", None, "数据不足", "需要至少 6 根 K 线")
    pts, label = _zone(VOLUME_ZONES, vr)
    return _part("volume", "量能", pts, label, f"量比 {vr:.2f}（仅描述活跃度，不含方向）")


def technical_score(tech: dict[str, Any] | None) -> dict[str, Any]:
    """对技术指标做分维度打分。tech 为 indicators.calculate() 的返回。

    返回 {score, level, parts, missing, available, note}
    """
    tech = tech or {}
    ind = tech.get("indicators") or {}
    close = _num(tech.get("close"))
    parts = [
        _ma_part(ind, close),
        _macd_part(ind),
        _rsi_part(ind),
        _boll_part(ind, close),
        _volume_part(ind),
    ]
    valid = [p for p in parts if p["score"] is not None]
    missing = [p["key"] for p in parts if p["score"] is None]
    if not valid:
        return {
            "score": None,
            "level": None,
            "parts": parts,
            "missing": missing,
            "available": 0,
            "note": "K线数据不足，未计算技术面分（至少需要 20 根日线）",
        }
    raw = sum(p["score"] for p in valid) / (DIM_MAX * len(valid)) * 100.0
    score = round(raw, 1)
    level = level_of(score)
    note = "技术面 5 个维度各 20 分，数据不足的维度不计分并按可用维度折算"
    if missing:
        note += f"；本次缺失维度：{', '.join(missing)}"
    return {
        "score": score,
        "level": level,
        "parts": parts,
        "missing": missing,
        "available": len(valid),
        "note": note,
    }


def composite_of(alert_score: float | int | None, tech_score: float | int | None) -> dict[str, Any]:
    """已知两侧分数时直接合成综合分（不再重复算技术分，供扫描主链路使用）。

    返回 {composite, level, weights_used, note}；两侧都缺时 composite/level 为 None。
    """
    alert = _num(alert_score)
    tech_s = _num(tech_score)
    weights = {"alert": WEIGHT_ALERT, "technical": WEIGHT_TECH}
    if alert is None and tech_s is None:
        return {"composite": None, "level": None, "weights_used": weights, "note": "数据不足，无法给出综合分"}
    if alert is None:
        composite = round(tech_s, 1)
        used = {"alert": 0.0, "technical": 1.0}
        note = "缺少盘中异动分，仅展示技术面分"
    elif tech_s is None:
        composite = round(alert, 1)
        used = {"alert": 1.0, "technical": 0.0}
        note = "未覆盖日线技术面分，仅展示盘中异动分"
    else:
        composite = round(WEIGHT_ALERT * alert + WEIGHT_TECH * tech_s, 1)
        used = weights
        note = f"综合分 = {WEIGHT_ALERT}×异动 {alert:.1f} + {WEIGHT_TECH}×技术面 {tech_s:.1f}"
    level = level_of(composite)
    return {"composite": composite, "level": level, "weights_used": used, "note": note}


def evaluate(alert_score: float | int | None, tech: dict[str, Any] | None) -> dict[str, Any]:
    """合成综合分：异动分（盘中量价）+ 技术面分（日线）。

    alert_score 缺失时只用技术面分，技术面缺失时只用异动分，两者都缺返回 None。
    """
    alert = _num(alert_score)
    tech_res = technical_score(tech)
    tech_s = tech_res["score"]
    base = composite_of(alert, tech_s)
    return {
        "composite": base["composite"],
        "level": base["level"],
        "alert": None if alert is None else round(alert, 1),
        "technical": tech_s,
        "technical_level": tech_res["level"],
        "weights_used": base["weights_used"],
        "technical_parts": tech_res["parts"],
        "missing": tech_res["missing"],
        "note": base["note"] + "；仅为数值强弱描述，不构成投资建议",
    }
