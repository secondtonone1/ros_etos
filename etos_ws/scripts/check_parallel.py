#!/usr/bin/env python3
"""检查"并列目标有没有被过度串行化"。

用法（可离线，不需要 ROS）：
    export OPENAI_API_KEY=...
    python3 scripts/check_parallel.py                    # 多机口径（默认）
    python3 scripts/check_parallel.py --single           # 单机口径（应串行）

判断依据：
  同一个指令在两种模式下应该产出**不同形状**的依赖图 ——
  多机并行、单机串行。如果多机下也是一条链，说明模型又擅自加了依赖。
"""

from __future__ import annotations

import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "src", "etos_compiler"))

from etos_compiler.llm_client import chat_completion          # noqa: E402
from etos_compiler.prompts import build_llm_prompts            # noqa: E402
from etos_compiler.validator import (                          # noqa: E402
    GraphValidator,
    load_capabilities,
    load_schemas,
)

CASES = [
    "巡检实验室",
    "去房间里看看",
    "把红色箱子搬到门口",
]

SPECS = {
    "navigate_to": {"resource_locks": ["chassis"], "preconditions": [],
                    "effects": ["at(pose_id)", "not_holding"]},
    "detect": {"resource_locks": ["camera"], "preconditions": [], "effects": ["detected"]},
    "grasp": {"resource_locks": ["arm", "chassis"], "preconditions": ["detected"],
              "effects": ["holding"]},
    "release": {"resource_locks": ["arm", "chassis"], "preconditions": ["holding"],
                "effects": ["not_holding"]},
    "speak": {"resource_locks": ["audio"], "preconditions": [], "effects": ["spoken"]},
}


def shape(nodes) -> str:
    """把依赖图压成一眼能看懂的形状：并行用 ||、串行用 ->。"""
    parallel = [n["node_id"] for n in nodes if not n.get("depends_on")]
    chained = [n for n in nodes if n.get("depends_on")]
    if not chained:
        return "并行：" + " || ".join(parallel)
    order = []
    for n in nodes:
        order.append(n["node_id"])
    return "串行/链式：" + " -> ".join(order)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--single", action="store_true", help="单机口径（应产出串行）")
    args = ap.parse_args()
    multi = not args.single

    comp_dir = os.path.join(os.path.dirname(HERE), "src", "etos_compiler")
    schemas = load_schemas(os.path.join(comp_dir, "etos_compiler", "schemas"))
    robots = load_capabilities(
        os.path.join(comp_dir, "etos_compiler", "config", "capabilities.yaml")
    )
    validator = GraphValidator(
        schemas, robots,
        conflict_policy="warn" if multi else "error",
        robot_policy="any" if multi else "single",
    )

    print(f"模式：{'多机（期望并行）' if multi else '单机（期望串行）'}")
    for ins in CASES:
        sys_p, user_p = build_llm_prompts(ins, SPECS, schemas, multi_robot=multi)
        # 端点必须和编译器用的一致。踩过一次坑：这里默认写成公网 DeepSeek 地址，
        # 却把公司网关的 key 发过去，结果 401 —— 看着像密钥失效，其实是端点错。
        endpoint = os.environ.get(
            "OPENAI_BASE_URL", "https://tokenhub.itcast.cn/v1/chat/completions"
        )
        model = os.environ.get("ETOS_LLM_MODEL", "deepseek-v4.1-flash")
        api_key = os.environ.get("OPENAI_API_KEY", "")
        _, content, err = chat_completion(endpoint, api_key, model, sys_p, user_p)
        if err:
            print(f"\n[{ins}] LLM 调用失败: {err}")
            continue
        import json
        try:
            plan = json.loads(content)
        except json.JSONDecodeError as exc:
            print(f"\n[{ins}] JSON 解析失败: {exc}")
            continue
        for n in plan.get("nodes", []):
            n.setdefault("depends_on", [])
            n.setdefault("params", {})
        report = validator.validate_with_instruction(plan, "robot_a", ins)
        nodes = plan.get("nodes", [])
        print(f"\n[{ins}]  校验={'通过' if report.ok else '拒绝'}  节点 {len(nodes)} 个")
        print(f"    {shape(nodes)}")
        for n in nodes:
            print(f"      {n['node_id']:4s} {n['skill_name']:12s} "
                  f"deps={n.get('depends_on')}  {n.get('params')}")
        for w in report.warnings:
            print(f"    ⚠ {w.code}: {w.message[:96]}")
        for i in report.issues:
            print(f"    ✗ {i.code}: {i.message[:96]}")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
