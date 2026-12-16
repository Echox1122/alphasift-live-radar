from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta
from typing import Any


class SignalEngine:
    def __init__(self) -> None:
        self.history: dict[str, dict[str, Any]] = {}
        self.cooldown: dict[str, datetime] = {}

    def reset(self) -> None:
        self.history.clear()
        self.cooldown.clear()

    def spark_map(self, codes: list[str], n: int = 30) -> dict[str, list[float]]:
        """取若干股票最近 n 轮扫描的价格序列（分时迷你图用，空则不带该键）。"""
        out: dict[str, list[float]] = {}
        for code in codes:
            item = self.history.get(code)
            if not item:
                continue
            prices = list(item.get("prices") or [])[-n:]
            if prices:
                out[code] = [round(float(p), 2) for p in prices]
        return out

    def _item(self, code: str) -> dict[str, Any]:
        if code not in self.history:
            self.history[code] = {
                "last_price": None,
                "last_volume": None,
                "volume_deltas": deque(maxlen=10),
                "prices": deque(maxlen=30),
            }
        return self.history[code]

    def _allowed(self, key: str, cooldown_minutes: int) -> bool:
        now = datetime.now()
        last = self.cooldown.get(key)
        if last and now - last < timedelta(minutes=cooldown_minutes):
            return False
        self.cooldown[key] = now
        if len(self.cooldown) > 3000:
            cutoff = now - timedelta(minutes=cooldown_minutes + 1)
            self.cooldown = {k: v for k, v in self.cooldown.items() if v >= cutoff}
        return True

    def update(
        self,
        quotes: dict[str, dict[str, Any]],
        universe: dict[str, dict[str, Any]],
        cfg: dict[str, Any],
        *,
        trading: bool,
        ts: str,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        signals: list[dict[str, Any]] = []
        new_alerts: list[dict[str, Any]] = []

        for code, quote in quotes.items():
            item = self._item(code)
            last_price = item["last_price"]
            last_volume = item["last_volume"]
            poll_change_pct = 0.0
            volume_delta = 0.0
            volume_ratio = 0.0

            if last_price:
                poll_change_pct = (quote["price"] - last_price) / last_price * 100
            if last_volume is not None:
                volume_delta = max(0.0, quote["volume"] - last_volume)
                item["volume_deltas"].append(volume_delta)
                previous = list(item["volume_deltas"])[:-1]
                if previous:
                    average = sum(previous) / len(previous)
                    if average > 0:
                        volume_ratio = volume_delta / average

            item["last_price"] = quote["price"]
            item["last_volume"] = quote["volume"]
            item["prices"].append(quote["price"])

            meta = universe.get(code, {})
            amount_wan = quote.get("amount_wan", 0.0)
            poll_component = min(abs(poll_change_pct) / 2.0, 1.0) * 30
            day_component = min(abs(quote.get("change_pct", 0.0)) / 8.0, 1.0) * 20
            volume_component = min(volume_ratio / 8.0, 1.0) * 25
            liquidity_component = min(amount_wan / 5000.0, 1.0) * 10
            combined_bonus = 15 if abs(poll_change_pct) >= float(cfg["alert_poll_change_pct"]) and volume_ratio >= float(cfg["alert_volume_multiplier"]) else 0
            score = round(min(100.0, poll_component + day_component + volume_component + liquidity_component + combined_bonus), 1)

            reasons: list[str] = []
            if abs(quote.get("change_pct", 0.0)) >= float(cfg["alert_daily_change_pct"]):
                reasons.append(f"当日涨跌幅 {quote['change_pct']:+.2f}%")
            if abs(poll_change_pct) >= float(cfg["alert_poll_change_pct"]):
                reasons.append(f"较上次扫描 {poll_change_pct:+.2f}%")
            if volume_ratio >= float(cfg["alert_volume_multiplier"]) and volume_delta >= float(cfg["min_volume_delta"]):
                reasons.append(f"成交量放大 {volume_ratio:.1f} 倍（本轮 {volume_delta:.0f} 手）")

            severity = "提示"
            if score >= 65 or len(reasons) >= 2:
                severity = "高"
            elif score >= 45 or reasons:
                severity = "中"

            signal = {
                "code": code,
                "name": quote.get("name", meta.get("name", "")),
                "industry": meta.get("industry", ""),
                "price": quote.get("price", 0.0),
                "change_pct": quote.get("change_pct", 0.0),
                "poll_change_pct": poll_change_pct,
                "volume": quote.get("volume", 0.0),
                "volume_delta": volume_delta,
                "volume_ratio": volume_ratio,
                "amount_wan": amount_wan,
                "pe_ratio": meta.get("pe_ratio", 0.0),
                "pb_ratio": meta.get("pb_ratio", 0.0),
                "high": quote.get("high", 0.0),
                "low": quote.get("low", 0.0),
                "quote_time": quote.get("time", ""),
                "score": score,
                "severity": severity,
                "reasons": reasons,
            }
            signals.append(signal)

            if trading and reasons:
                key = f"{code}|composite"
                if self._allowed(key, int(cfg.get("alert_cooldown_minutes", 15))):
                    alert = dict(signal)
                    alert.update(
                        {
                            "ts": ts,
                            "type": "综合盘中异动",
                            "message": "；".join(reasons),
                        }
                    )
                    new_alerts.append(alert)

        signals.sort(key=lambda x: x["score"], reverse=True)
        return signals, new_alerts
