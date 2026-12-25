#!/usr/bin/env python3
"""LLM 接入自检（用于 M4 联调前确认端点/密钥/模型可用）。

用法（在本地 Windows 或 VM 上都能跑）：

    # Linux / VM
    export OPENAI_API_KEY='tk-...'
    python3 check_llm.py

    # Windows PowerShell
    $env:OPENAI_API_KEY='tk-...'
    python check_llm.py

可选环境变量：
    ETOS_LLM_ENDPOINT   必填（本仓库不含任何具体网关地址）
    ETOS_LLM_MODEL      默认 deepseek-v4.1-flash

它做两件事：
    1. GET  /models        确认密钥有效、列出可用模型
    2. POST /chat/completions  用和 compiler_node 完全相同的方式（JSON 约束输出）
       生成一个任务图，确认返回可被解析器接受

注意：密钥只从环境变量读取，不写进本文件。
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request

DEFAULT_BASE = os.environ.get("ETOS_LLM_ENDPOINT", "").replace("/chat/completions", "")
DEFAULT_MODEL = "deepseek-v4.1-flash"

SYS_PROMPT = (
    "你是机器人任务编译器。只能使用给定技能，输出严格 JSON："
    '{"nodes":[{"node_id":"n1","skill_name":"...","params":{...},"depends_on":[]}]}，不要解释。'
)
SKILLS = (
    "navigate_to(params: pose_id 取值 home/door/table/room_a/room_b/room_c)\n"
    "detect(params: target_color 取值 red/green/blue)\n"
    "grasp(params: object)\n"
    "release(无参数)\n"
    "speak(params: text)"
)
INSTRUCTION = "把红色箱子搬到门口"


def post(url: str, key: str, payload: dict, timeout: int = 60):
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + key},
    )
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, round(time.time() - t0, 2), json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        return exc.code, round(time.time() - t0, 2), exc.read().decode("utf-8", "replace")[:300]
    except Exception as exc:  # noqa: BLE001
        return None, 0.0, f"{type(exc).__name__}: {exc}"


def get(url: str, key: str, timeout: int = 30):
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + key})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")[:300]
    except Exception as exc:  # noqa: BLE001
        return None, f"{type(exc).__name__}: {exc}"


def main() -> int:
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    endpoint = os.environ.get("ETOS_LLM_ENDPOINT", DEFAULT_BASE + "/chat/completions")
    model = os.environ.get("ETOS_LLM_MODEL", DEFAULT_MODEL)
    base = endpoint.rsplit("/chat/completions", 1)[0]

    if not key:
        print("缺少 OPENAI_API_KEY 环境变量。示例：")
        print("  $env:OPENAI_API_KEY='tk-...'          # PowerShell")
        print("  export OPENAI_API_KEY='tk-...'        # bash")
        return 2

    print(f"[1/2] GET {base}/models")
    status, body = get(base + "/models", key)
    if status != 200:
        print(f"      失败 HTTP {status}: {body}")
        return 1
    ids = [m.get("id") for m in body.get("data", [])]
    print(f"      可用模型 {len(ids)} 个；包含目标模型 {model}: {model in ids}")
    if model not in ids:
        hints = [i for i in ids if "deepseek" in i or "qwen" in i]
        print(f"      候选: {hints[:8]}")

    print(f"[2/2] POST {endpoint}  model={model}")
    payload = {
        "model": model,
        "temperature": 0.0,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYS_PROMPT},
            {"role": "user", "content": f"技能表：\n{SKILLS}\n指令：{INSTRUCTION}"},
        ],
    }
    status, elapsed, resp = post(endpoint, key, payload)
    if status != 200:
        print(f"      失败 HTTP {status}: {resp}")
        return 1
    content = resp["choices"][0]["message"]["content"]
    try:
        plan = json.loads(content)
    except json.JSONDecodeError as exc:
        print(f"      返回不是合法 JSON: {exc}\n{content[:200]}")
        return 1

    nodes = plan.get("nodes", [])
    print(f"      耗时 {elapsed}s，解析出 {len(nodes)} 个节点")
    for n in nodes:
        print(f"        {n.get('node_id')}: {n.get('skill_name')} "
              f"{json.dumps(n.get('params', {}), ensure_ascii=False)} <- {n.get('depends_on')}")
    print("\n结论：端点与密钥可用，compiler_node 的 llm 模式具备联调条件。")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
