"""历史技术面分序列（向量化回溯），与实时评分（scoring + indicators）同源同口径。

为什么单独一份向量化实现：分层检验要算"每个交易日"的分数（100 只 × 240 天 ≈ 2.4 万次），
逐日调用 scoring.technical_score 每次新建 DataFrame 太慢；这里用 pandas 序列运算一次算完。

防止两处口径漂移的三条约束：
1. 分档表、维度上限、权重全部直接 import scoring 的常量，不复制数值；
2. 可用性阈值复用 indicators.MIN_BARS，且按"第 i 行即前 i+1 根"判定；
3. 单测做"末行 = 实时评分"对拍（见 tests/test_score_history.py）。

无未来函数：rolling / ewm / shift(1) 全部因果，第 i 行的分数只依赖 [0..i] 的数据。

另外给出一个"日线代理异动分"（proxy_alert）：真实异动分需要盘中轮询数据，历史无法还原，
这里用日线可得的三项近似（当日涨跌幅、量比、成交额），仅用于检验"异动维度是否有增量信息"，
不能等同于线上 alert_score。公式：代理异动分 = min(|涨跌幅|/8%,1)×40 + min(量比/8,1)×40 + min(成交额万/5000,1)×20。
综合分代理 = 0.6×代理异动分 + 0.4×技术面分（与线上权重一致）。
"""
from __future__ import annotations

from typing import Any

from . import scoring
from .indicators import MIN_BARS, _rsi

_COLUMNS = [
    "date", "close", "tech", "level", "proxy_alert", "composite",
    "d_ma", "d_macd", "d_rsi", "d_boll", "d_volume",
]


def _zone_points(series: Any, table: tuple[tuple[float, float, float, str], ...]) -> Any:
    """按 scoring 的区间表把连续值映射为得分（区间互斥，NaN 保持 NaN）。"""
    import numpy as np
    import pandas as pd

    out = pd.Series(np.nan, index=series.index, dtype=float)
    for lo, hi, pts, _label in table:
        mask = (series >= lo) & (series < hi)
        out = out.mask(mask, pts)
    return out


def score_series(rows: list[dict[str, Any]]) -> Any:
    """把一只股票的日线转成逐日打分表（pandas.DataFrame）。

    列：date, close, tech, level, proxy_alert, composite, d_ma, d_macd, d_rsi, d_boll, d_volume
    行数与输入一致；数据不足的位置 tech / 维度分为 NaN。
    """
    import numpy as np  # noqa: F401 - 仅用于类型/数值保底，pandas 依赖 numpy
    import pandas as pd

    if not rows:
        return pd.DataFrame(columns=_COLUMNS)
    frame = pd.DataFrame(rows).reset_index(drop=True)
    close = pd.to_numeric(frame.get("close"), errors="coerce")
    volume = pd.to_numeric(frame.get("volume"), errors="coerce")
    if "amount" in frame.columns:
        amount = pd.to_numeric(frame.get("amount"), errors="coerce")
    else:
        amount = pd.Series(0.0, index=close.index)
    n = len(close)
    idx = pd.Series(range(n), index=close.index)
    close_r = close.round(4)

    # 1) 均线排列
    ma5 = close.rolling(5).mean().round(4)
    ma10 = close.rolling(10).mean().round(4)
    ma20_raw = close.rolling(20).mean()
    ma20 = ma20_raw.round(4)
    valid_ma = idx >= MIN_BARS["ma20"] - 1
    d_ma = (5.0 * (
        (close_r > ma5).astype(int) + (ma5 > ma10).astype(int)
        + (ma10 > ma20).astype(int) + (close_r > ma20).astype(int)
    )).where(valid_ma)

    # 2) MACD 动能（与 indicators 一致：DIF/DEA/柱 各自四舍五入到 4 位后再比较）
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    dif = ema12 - ema26
    dea = dif.ewm(span=9, adjust=False).mean()
    dif_r, dea_r, hist_r = dif.round(4), dea.round(4), (2 * (dif - dea)).round(4)
    valid_macd = idx >= MIN_BARS["macd"] - 1
    d_macd = (
        8.0 * (dif_r > dea_r).astype(int)
        + 6.0 * (hist_r > 0).astype(int)
        + 6.0 * (dif_r > 0).astype(int)
    ).where(valid_macd)

    # 3) RSI12 区间
    rsi12 = pd.Series(_rsi(close, 12), index=close.index).round(4)
    valid_rsi = idx >= MIN_BARS["rsi12"] - 1
    d_rsi = _zone_points(rsi12, scoring.RSI_ZONES).where(valid_rsi)

    # 4) BOLL %B（同 indicators：mid 未四舍五入参与上下轨计算，最后整体 round 4）
    std20 = close.rolling(20).std(ddof=1)
    upper = (ma20_raw + 2 * std20).round(4)
    lower = (ma20_raw - 2 * std20).round(4)
    width = upper - lower
    pct_b = (close_r - lower) / width.where(width > 0)
    valid_boll = (idx >= MIN_BARS["boll"] - 1) & (width > 0)
    d_boll = _zone_points(pct_b, scoring.BOLL_ZONES).where(valid_boll)

    # 5) 量比 = 当日量 / 前 5 日均量（不含当日）
    avg5 = volume.shift(1).rolling(5).mean()
    vol_ratio = (volume / avg5).round(4)
    valid_vol = (idx >= MIN_BARS["vol_ratio"] - 1) & (avg5 > 0)
    d_volume = _zone_points(vol_ratio, scoring.VOLUME_ZONES).where(valid_vol)

    dims = pd.DataFrame({
        "d_ma": d_ma, "d_macd": d_macd, "d_rsi": d_rsi, "d_boll": d_boll, "d_volume": d_volume,
    })
    count = dims.notna().sum(axis=1)
    total = dims.fillna(0.0).sum(axis=1)
    tech = (total / (scoring.DIM_MAX * count.where(count > 0)) * 100).round(1)
    level = tech.map(scoring.level_of)

    # 日线代理异动分（仅研究用）
    chg = close / close.shift(1) - 1
    day_pts = (chg.abs() / 0.08).clip(upper=1.0) * 40.0
    vol_pts = (vol_ratio / 8.0).clip(upper=1.0) * 40.0
    liq_pts = ((amount / 10000.0) / 5000.0).clip(lower=0.0, upper=1.0) * 20.0
    proxy_alert = (day_pts.fillna(0.0) + vol_pts.fillna(0.0) + liq_pts.fillna(0.0)).round(1)
    proxy_alert = proxy_alert.where(idx >= 1)
    composite = (scoring.WEIGHT_ALERT * proxy_alert + scoring.WEIGHT_TECH * tech).round(1)
    composite = composite.where(proxy_alert.notna() & tech.notna())

    out = pd.DataFrame({
        "date": frame["date"].astype(str) if "date" in frame.columns else pd.Series([""] * n),
        "close": close,
        "tech": tech,
        "level": level,
        "proxy_alert": proxy_alert,
        "composite": composite,
    })
    out = pd.concat([out, dims], axis=1)
    return out[_COLUMNS]
