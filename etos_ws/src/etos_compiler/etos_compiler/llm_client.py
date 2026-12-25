"""LLM HTTP 调用。抽成独立模块，让编译器节点与离线测试集共用同一份请求构造，防止漂移。

关于 reasoning_effort（实测结论，别删注释）：

    deepseek-v4.1-flash 是**推理型模型**，响应里除了 content 还有 reasoning_content。
    默认情况下思维链会吃满 max_tokens：实测 max_tokens=512 时 reasoning_tokens=512、
    finish_reason=length、**content 为空字符串** —— 表现为随机空响应。

    探测结果（同一指令各 3 次）：
        baseline max_tokens=512        空响应 3/3   reasoning=512
        reasoning_effort="none"        空响应 0/3   reasoning=0    completion=149   ← 采用
        reasoning_effort="minimal"     空响应 3/3   reasoning=512  （网关忽略该值）
        thinking={"type":"disabled"}   空响应 3/3   reasoning=512  （网关忽略）
        enable_thinking=false          空响应 3/3   reasoning=512  （网关忽略）
        baseline max_tokens=2048       空响应 0/3   reasoning=789  （能跑但更慢）

    编译器只需要把一句话翻译成 JSON，不需要思维链，所以关闭推理既更稳也更快。
    换端点时若对方不认这个字段，把它置空字符串即可不发送。
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Optional, Tuple


def chat_completion(endpoint: str, api_key: str, model: str, system_prompt: str,
                    user_prompt: str, timeout: int = 60,
                    max_tokens: int = 512,
                    reasoning_effort: str = "none") -> Tuple[float, str, Optional[str]]:
    """返回 (耗时秒, 内容, 错误信息)。错误信息非空表示调用失败，调用方应重试。"""
    payload = {
        "model": model,
        "temperature": 0.0,
        # 任务图很短，限制输出长度能显著压低延迟
        "max_tokens": max_tokens,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    if reasoning_effort:
        # 关闭思维链。空的 reasoning_effort 表示不发送该字段（兼容不认这个参数端点）
        payload["reasoning_effort"] = reasoning_effort

    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + api_key},
    )
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        choice = data["choices"][0]
        content = choice.get("message", {}).get("content") or ""
        if not content.strip():
            # 空内容几乎都是推理 token 吃满预算导致的截断，属于可重试的瞬时失败，
            # 不能当"模型返回了空计划"处理，否则会把重试机会浪费在错误方向上。
            return (round(time.time() - t0, 2), "",
                    f"empty_content (finish_reason={choice.get('finish_reason')}, "
                    f"usage={data.get('usage', {})})")
        return round(time.time() - t0, 2), content, None
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")[:200]
        return round(time.time() - t0, 2), "", f"HTTP {exc.code}: {body}"
    except Exception as exc:  # noqa: BLE001
        return round(time.time() - t0, 2), "", f"{type(exc).__name__}: {exc}"
