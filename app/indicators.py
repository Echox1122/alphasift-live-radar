"""技术指标层（可选增强模块，纯 pandas）。

严格约定：
- 所有指标只用截至最新一根 K 线的数据（iloc[-1]），不使用未来数据，杜绝前视偏差；
- 每个指标标注最少所需根数与计算口径，数据不足时 value=None，不硬算；
- pandas 在函数内延迟导入，未安装时本项目其余功能不受影响；
- 仅输出客观技术数值，不产生买卖点、目标价或收益结论。
"""
from __future__ import annotations

from typing import Any

MIN_BARS = {
    "ma5": 5, "ma10": 10, "ma20": 20,
    "ema12": 12, "ema26": 26,
    "macd": 35,           # EMA26 + DEA9 稳定所需
    "rsi6": 7, "rsi12": 13, "rsi24": 25,
    "kdj": 9, "boll": 20, "vol_ratio": 6,
}


def _entry(value: float | None, key: str, formula: str) -> dict[str, Any]:
    return {
        "value": round(float(value), 4) if value is not None and value == value else None,
        "min_bars": MIN_BARS[key],
        "formula": formula,
    }


def _rsi(close: Any, period: int) -> Any:
    """Wilder RSI（alpha=1/period 的指数平滑）。

    边界：全上涨(avg_loss=0)→100，全下跌(avg_gain=0)→0，完全持平→50。
    避免 0/0 得到 NaN。
    """
    import pandas as pd  # type: ignore

    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / period, adjust=False).mean()
    out = pd.Series(index=close.index, dtype=float)
    both_zero = (avg_gain == 0) & (avg_loss == 0)
    loss_zero = (avg_loss == 0) & (avg_gain > 0)
    gain_zero = (avg_gain == 0) & (avg_loss > 0)
    normal = ~(both_zero | loss_zero | gain_zero)
    out[normal] = 100 - 100 / (1 + avg_gain[normal] / avg_loss[normal])
    out[loss_zero] = 100.0
    out[gain_zero] = 0.0
    out[both_zero] = 50.0
    return out


def calculate(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """计算全部技术指标。rows 为 K 线列表（含 date/open/high/low/close/volume）。

    返回 {bars, as_of, close, indicators:{name:{value,min_bars,formula}}, note}
    """
    try:
        import pandas as pd  # type: ignore
    except ImportError as exc:
        raise RuntimeError("技术指标需要 pandas（可选）：pip install pandas") from exc
    if not rows:
        return {"bars": 0, "as_of": None, "close": None, "indicators": {}, "note": "无K线数据"}
    frame = pd.DataFrame(rows)
    for col in ("open", "high", "low", "close", "volume"):
        frame[col] = pd.to_numeric(frame.get(col), errors="coerce")
    frame = frame.dropna(subset=["close"]).reset_index(drop=True)
    n = len(frame)
    close, high, low, volume = frame["close"], frame["high"], frame["low"], frame["volume"]
    ind: dict[str, Any] = {}

    # 均线
    for win in (5, 10, 20):
        key = f"ma{win}"
        ind[key] = _entry(
            close.rolling(win).mean().iloc[-1] if n >= MIN_BARS[key] else None,
            key, f"{win}日简单移动平均",
        )
    # EMA
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    ind["ema12"] = _entry(ema12.iloc[-1] if n >= MIN_BARS["ema12"] else None, "ema12", "12日指数移动平均")
    ind["ema26"] = _entry(ema26.iloc[-1] if n >= MIN_BARS["ema26"] else None, "ema26", "26日指数移动平均")
    # MACD：DIF=EMA12-EMA26, DEA=EMA(DIF,9), 柱=2*(DIF-DEA)
    if n >= MIN_BARS["macd"]:
        dif = ema12 - ema26
        dea = dif.ewm(span=9, adjust=False).mean()
        macd_val = {"dif": float(dif.iloc[-1]), "dea": float(dea.iloc[-1]),
                    "hist": float(2 * (dif.iloc[-1] - dea.iloc[-1]))}
        macd_val = {k: round(v, 4) for k, v in macd_val.items()}
    else:
        macd_val = None
    ind["macd"] = {
        "value": macd_val, "min_bars": MIN_BARS["macd"],
        "formula": "DIF=EMA12-EMA26; DEA=EMA(DIF,9); 柱=2*(DIF-DEA)",
    }
    # RSI
    for period in (6, 12, 24):
        key = f"rsi{period}"
        ind[key] = _entry(
            _rsi(close, period).iloc[-1] if n >= MIN_BARS[key] else None,
            key, f"Wilder RSI({period})",
        )
    # KDJ：RSV=(C-L9)/(H9-L9)*100, K=EMA(RSV,3), D=EMA(K,3), J=3K-2D
    if n >= MIN_BARS["kdj"]:
        low9 = low.rolling(9).min()
        high9 = high.rolling(9).max()
        rsv = (close - low9) / (high9 - low9).replace(0, float("nan")) * 100
        k = rsv.ewm(alpha=1 / 3, adjust=False).mean()
        d = k.ewm(alpha=1 / 3, adjust=False).mean()
        j = 3 * k - 2 * d
        kdj_val = {"k": round(float(k.iloc[-1]), 4), "d": round(float(d.iloc[-1]), 4),
                   "j": round(float(j.iloc[-1]), 4)}
    else:
        kdj_val = None
    ind["kdj"] = {
        "value": kdj_val, "min_bars": MIN_BARS["kdj"],
        "formula": "RSV=(C-L9)/(H9-L9)*100; K/D=EMA3; J=3K-2D",
    }
    # BOLL(20,2)
    if n >= MIN_BARS["boll"]:
        mid = close.rolling(20).mean()
        std = close.rolling(20).std(ddof=1)
        boll_val = {
            "mid": round(float(mid.iloc[-1]), 4),
            "upper": round(float((mid + 2 * std).iloc[-1]), 4),
            "lower": round(float((mid - 2 * std).iloc[-1]), 4),
        }
    else:
        boll_val = None
    ind["boll"] = {
        "value": boll_val, "min_bars": MIN_BARS["boll"], "formula": "MA20 ± 2×标准差(ddof=1)",
    }
    # 量比：最新成交量 / 前5日均量（不含当日）
    if n >= MIN_BARS["vol_ratio"]:
        avg5 = volume.iloc[-6:-1].mean()
        vr = float(volume.iloc[-1]) / avg5 if avg5 and avg5 > 0 else None
    else:
        vr = None
    ind["vol_ratio"] = _entry(vr, "vol_ratio", "最新成交量 / 前5日均量(不含当日)")

    return {
        "bars": n,
        "as_of": str(frame["date"].iloc[-1]) if "date" in frame.columns else None,
        "close": round(float(close.iloc[-1]), 4) if n else None,
        "indicators": ind,
        "note": "仅客观技术数值，不构成投资建议；数据不足的指标 value=null",
    }


def chart_series(rows: list[dict[str, Any]], bars: int = 90) -> dict[str, Any]:
    """给前端迷你图画序列：尾部 bars 根的收盘 / MA20 / BOLL 上下轨。

    口径与 calculate() 完全一致（MA20 用简单均线、BOLL 用 ddof=1 的 2 倍标准差），
    所以图上最后一点必然等于指标表里的 MA20 / BOLL 数值，方便核对。
    数据不足的位置返回 None（JSON null），前端按可用点绘制。
    """
    try:
        import pandas as pd  # type: ignore
    except ImportError as exc:
        raise RuntimeError("技术指标需要 pandas（可选）：pip install pandas") from exc
    bars = max(2, min(240, int(bars)))
    if not rows:
        return {"bars": 0, "dates": [], "close": [], "ma20": [], "boll_upper": [], "boll_lower": []}
    frame = pd.DataFrame(rows)
    frame["close"] = pd.to_numeric(frame.get("close"), errors="coerce")
    frame = frame.dropna(subset=["close"]).reset_index(drop=True)
    close = frame["close"]
    ma20 = close.rolling(20).mean()
    std = close.rolling(20).std(ddof=1)
    upper = ma20 + 2 * std
    lower = ma20 - 2 * std

    def tail(series: Any) -> list[float | None]:
        return [None if pd.isna(v) else round(float(v), 3) for v in series.iloc[-bars:]]

    dates = [str(d) for d in frame["date"].iloc[-bars:]] if "date" in frame.columns else []
    return {
        "bars": int(min(bars, len(frame))),
        "dates": dates,
        "close": tail(close),
        "ma20": tail(ma20),
        "boll_upper": tail(upper),
        "boll_lower": tail(lower),
    }
