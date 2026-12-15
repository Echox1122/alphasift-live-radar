from __future__ import annotations

import json
import urllib.request
from typing import Any

from .config import load_env

SYSTEM_PROMPT = (
    "你是量化盘中异动复核助手。只能使用用户给出的结构化行情和因子数据，不得编造新闻、公告、"
    "财务数据或预测收益。输出严格 JSON，字段为 summary、risk_flags、attention、confidence。"
    "risk_flags 和 attention 为字符串数组。若信息不足，明确写“数据不足”。"
)


def _fallback(signal: dict[str, Any]) -> dict[str, Any]:
    reasons = signal.get("reasons") or []
    summary = (
        f"{signal.get('name', '')}（{signal.get('code', '')}）当前评分 {signal.get('score', 0):.1f}，"
        f"当日涨跌 {signal.get('change_pct', 0):+.2f}%，本轮变化 {signal.get('poll_change_pct', 0):+.2f}%。"
    )
    if reasons:
        summary += "触发条件：" + "；".join(reasons) + "。"
    else:
        summary += "当前未触发明显异动规则。"
    flags: list[str] = []
    if abs(signal.get("change_pct", 0)) >= 5:
        flags.append("当日波动较大，注意流动性和回撤风险")
    if signal.get("volume_ratio", 0) >= 5:
        flags.append("成交量异常放大，价格变化需结合后续成交确认")
    if not signal.get("industry"):
        flags.append("行业信息缺失，暂无法做同业对比")
    return {
        "source": "local-rules",
        "configured": False,
        "summary": summary,
        "risk_flags": flags or ["未发现明显结构化风险信号"],
        "attention": ["本结果仅基于行情结构化数据，未接入新闻或公告原文"],
        "confidence": "中",
    }


def explain_signal(signal: dict[str, Any]) -> dict[str, Any]:
    env = load_env()
    api_key = env.get("OPENAI_API_KEY", "").strip()
    base_url = env.get("LLM_BASE_URL", "https://api.openai.com/v1").strip().rstrip("/")
    model = env.get("LLM_MODEL", "gpt-4o-mini").strip()
    if not api_key:
        result = _fallback(signal)
        result["note"] = "未配置 OPENAI_API_KEY，当前为本地规则解释。"
        return result

    payload = {
        "model": model,
        "temperature": 0.1,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "code": signal.get("code"),
                        "name": signal.get("name"),
                        "industry": signal.get("industry"),
                        "price": signal.get("price"),
                        "change_pct": signal.get("change_pct"),
                        "poll_change_pct": signal.get("poll_change_pct"),
                        "volume_delta": signal.get("volume_delta"),
                        "volume_ratio": signal.get("volume_ratio"),
                        "amount_wan": signal.get("amount_wan"),
                        "pe_ratio": signal.get("pe_ratio"),
                        "pb_ratio": signal.get("pb_ratio"),
                        "score": signal.get("score"),
                        "reasons": signal.get("reasons", []),
                        "quote_time": signal.get("quote_time"),
                    },
                    ensure_ascii=False,
                ),
            },
        ],
    }
    req = urllib.request.Request(
        base_url + "/chat/completions",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        method="POST",
    )
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=45) as response:
            data = json.loads(response.read().decode("utf-8", errors="ignore"))
        content = data["choices"][0]["message"]["content"]
        parsed = json.loads(content)
        parsed["source"] = "llm"
        parsed["configured"] = True
        parsed["model"] = model
        return parsed
    except Exception as exc:
        result = _fallback(signal)
        result["source"] = "local-rules-fallback"
        result["configured"] = True
        result["note"] = f"AI 调用失败，已降级为本地规则解释：{exc}"
        return result
