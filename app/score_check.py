"""评分分层检验的统计层（纯函数，输入面板 DataFrame，输出结构化统计）。

只做统计描述：按分档看未来收益的均值/中位数/胜率，按日做横截面 Rank IC。
不做显著性宣称（只给 t 值作参考）、不含交易成本/涨跌停/停牌成交约束，
因此**不能**当作策略回测结论，更不构成任何买卖建议。
"""
from __future__ import annotations

from typing import Any, Iterable

from . import scoring

LEVEL_ORDER = ["强", "偏强", "中性", "偏弱", "弱"]
DEFAULT_HORIZONS = (1, 3, 5)


def forward_returns(df: Any, horizons: Iterable[int] = DEFAULT_HORIZONS) -> Any:
    """给单只股票的打分表加上未来 h 个交易日收益（百分比，按该股自身交易日序列 shift）。

    注意：shift(-h) 只用到 t 之后第 h 个交易日的收盘价，停牌缺行时不填补（该行直接 NaN），
    所以不会把"停牌期间的价格"当成收益。
    """
    for h in horizons:
        df[f"fwd{int(h)}"] = (df["close"].shift(-int(h)) / df["close"] - 1.0) * 100.0
    return df


def _clean(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v == v else None  # NaN → None


def level_table(panel: Any, score_col: str, horizon: int = 1, min_n: int = 5) -> list[dict[str, Any]]:
    """按强弱分档汇总未来收益。返回 强→弱 顺序的列表，样本不足的分档不出现。"""
    fwd = f"fwd{int(horizon)}"
    if score_col not in panel.columns or fwd not in panel.columns:
        return []
    data = panel[[score_col, fwd]].dropna()
    if data.empty:
        return []
    data = data.assign(_lv=data[score_col].map(scoring.level_of))
    out: list[dict[str, Any]] = []
    for lv in LEVEL_ORDER:
        sub = data[data["_lv"] == lv][fwd]
        if len(sub) < min_n:
            continue
        mean = float(sub.mean())
        out.append({
            "level": lv,
            "n": int(len(sub)),
            "mean": round(mean, 3),
            "median": round(float(sub.median()), 3),
            "win_rate": round(float((sub > 0).mean() * 100), 1),
            "horizon": int(horizon),
        })
    return out


def monotonicity(table: list[dict[str, Any]]) -> str:
    """看分档均值是否单调：'递减'（强档收益更高）/ '递增' / '非单调'。"""
    means = [row["mean"] for row in table]
    if len(means) < 3:
        return "样本不足"
    if all(means[i] >= means[i + 1] for i in range(len(means) - 1)):
        return "递减"
    if all(means[i] <= means[i + 1] for i in range(len(means) - 1)):
        return "递增"
    return "非单调"


def rank_ic(panel: Any, score_col: str, horizon: int = 1, min_codes: int = 10) -> dict[str, Any]:
    """逐日横截面 Spearman 秩相关（score vs 未来 h 日收益），再对天数求均值。

    某日有效样本 < min_codes 或分数/收益无波动时跳过该日。t 值 = mean/(std/sqrt(n))，仅作参考。
    """
    fwd = f"fwd{int(horizon)}"
    if score_col not in panel.columns or fwd not in panel.columns:
        return {"ic": None, "days": 0}
    rows = panel[["date", score_col, fwd]].dropna()
    if rows.empty:
        return {"ic": None, "days": 0}
    ics: list[float] = []
    for _, group in rows.groupby("date"):
        if len(group) < min_codes:
            continue
        if group[score_col].nunique() < 2 or group[fwd].nunique() < 2:
            continue
        val = group[score_col].corr(group[fwd], method="spearman")
        val = _clean(val)
        if val is not None:
            ics.append(val)
    n = len(ics)
    if n == 0:
        return {"ic": None, "days": 0}
    mean = sum(ics) / n
    var = sum((x - mean) ** 2 for x in ics) / (n - 1) if n > 1 else 0.0
    std = var ** 0.5
    t_stat = mean / (std / (n ** 0.5)) if std > 0 and n > 1 else None
    return {
        "ic": round(mean, 4),
        "ic_std": round(std, 4),
        "t_stat": round(t_stat, 2) if t_stat is not None else None,
        "positive_ratio": round(sum(1 for x in ics if x > 0) / n * 100, 1),
        "days": n,
        "horizon": int(horizon),
    }
