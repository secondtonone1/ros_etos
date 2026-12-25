"""LLM 提示词构造。刻意不引入 rclpy，这样离线测试集也能复用同一份 prompt。"""

from __future__ import annotations

import json
from typing import Any, Dict, Optional, Tuple


def _params_brief(schema: Optional[dict]) -> dict:
    """把 JSON Schema 压成紧凑的参数说明。

    这一条是实测踩出来的：早先技能表里只写了资源锁和前置条件，
    没告诉模型参数名、必填项和取值范围，模型只能靠猜 ——
    结果就是把 detect 的必填 target_color 漏掉，校验器直接拒。
    """
    if not schema:
        return {}
    required = set(schema.get("required", []))
    brief: Dict[str, Any] = {}
    for name, spec in (schema.get("properties") or {}).items():
        item: Dict[str, Any] = {"type": spec.get("type", "any")}
        if "enum" in spec:
            item["enum"] = spec["enum"]
        if "minimum" in spec:
            item["min"] = spec["minimum"]
        if "maximum" in spec:
            item["max"] = spec["maximum"]
        if name in required:
            item["required"] = True
        brief[name] = item
    return brief


def build_llm_prompts(instruction: str, skill_specs: Dict[str, Any],
                      schemas: Optional[Dict[str, dict]] = None,
                      multi_robot: bool = False) -> Tuple[str, str]:
    """构造 LLM 提示词。编译器节点与离线测试集共用这一份，避免两边 prompt 漂移。

    multi_robot 决定"并列目标该不该并行"，必须和校验器口径一致：
      - 多机（robot_policy=any, conflict_policy=warn）：并列目标**并行**，才能分给多台车
      - 单机（robot_policy=single, conflict_policy=error）：并列目标**串行**，
        否则多个节点抢同一个底盘，会被资源检查拦掉

    返回 (system_prompt, user_prompt)。
    """
    schemas = schemas or {}
    skill_desc = json.dumps(
        {
            name: {
                "params": _params_brief(schemas.get(name)),
                "resource_locks": spec.get("resource_locks", []),
                "preconditions": spec.get("preconditions", []),
                "effects": spec.get("effects", []),
            }
            for name, spec in skill_specs.items()
        },
        ensure_ascii=False,
    )
    if multi_robot:
        dep_rule = (
            "depends_on 只在这些情况填写："
            "① 有因果前置（必须先 detect 才能 grasp，先 grasp 才能 release）；"
            "② 指令里明确说了先后（出现「先/然后/再/接着/最后/依次」这类词）。"
            "如果只是多个并列的目标（例如巡检多个房间），"
            "必须让它们互不依赖，depends_on 留空 —— 并列任务会被并行分给多台机器人。"
        )
    else:
        dep_rule = (
            "depends_on 在这些情况填写："
            "① 有因果前置（必须先 detect 才能 grasp，先 grasp 才能 release）；"
            "② 指令里说了先后；"
            "③ **单机执行时，并列的多个目标也要串起来**："
            "底盘一次只能做一件事，巡检房间 1/2/3 这类必须写成 n1→n2→n3，"
            "否则多个节点会同时抢底盘而被判定资源冲突。"
        )
    sys_prompt = (
        "你是机器人任务编译器。只能使用给定的技能，输出严格 JSON，"
        '格式：{"nodes":[{"node_id":"n1","skill_name":"...","params":{...},'
        '"depends_on":[]}]}。不要输出解释。'
        "params 必须满足各技能标注的 required 与取值范围；"
        "没有参数的技能 params 写 {}；每步只做一件事，不要添加未要求的步骤。"
        # 依赖关系的判据必须写死，否则模型习惯性把一切排成一条链。
        # 实测（多机模式）：指令"巡检实验室"（三个房间本可并行）被排成 n1→n2→n3，
        # 三台车只剩一台在用，端到端从约 3 秒变成约 10 秒。
        + dep_rule
    )
    user_prompt = (
        f"技能表（含参数约束）：{skill_desc}\n"
        f"已知点位：home/door/table/room_a/room_b/room_c\n"
        f"指令：{instruction}"
    )
    return sys_prompt, user_prompt
