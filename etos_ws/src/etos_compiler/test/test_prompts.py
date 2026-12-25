"""提示词单测：依赖规则必须随执行模式变化。

为什么值得测：
  同一句"巡检实验室"，多机下应该并行（分给三台车），单机下应该串行
  （一个底盘一次只能做一件事，并行会被资源检查拦掉）。
  如果 prompt 两边一样，要么多机退化、要么单机编译不过。

这段不依赖网络，所以 LLM 网关挂掉时也能验证。
"""

import os
import sys

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

from etos_compiler.prompts import build_llm_prompts  # noqa: E402


SPECS = {
    "navigate_to": {"resource_locks": ["chassis"], "preconditions": [],
                    "effects": ["at(pose_id)"]},
    "grasp": {"resource_locks": ["arm"], "preconditions": ["detected"],
              "effects": ["holding"]},
}


def test_multi_robot_prompt_asks_for_parallel_targets():
    sys_p, _ = build_llm_prompts("巡检实验室", SPECS, {}, multi_robot=True)
    assert "互不依赖" in sys_p
    assert "并行分给多台机器人" in sys_p
    # 不能同时出现单机口径的"必须串起来"
    assert "也要串起来" not in sys_p


def test_single_robot_prompt_asks_for_chaining():
    sys_p, _ = build_llm_prompts("巡检实验室", SPECS, {}, multi_robot=False)
    assert "也要串起来" in sys_p
    assert "资源冲突" in sys_p
    assert "互不依赖" not in sys_p


def test_prompts_differ_between_modes():
    multi, _ = build_llm_prompts("巡检实验室", SPECS, {}, multi_robot=True)
    single, _ = build_llm_prompts("巡检实验室", SPECS, {}, multi_robot=False)
    assert multi != single, "两种模式的提示词必须不同，否则必然有一边被牺牲"


def test_causal_precondition_is_always_required():
    """无论什么模式，因果前置都必须写依赖（detect 才能 grasp）。"""
    for mode in (True, False):
        sys_p, _ = build_llm_prompts("抓取红色箱子", SPECS, {}, multi_robot=mode)
        assert "因果前置" in sys_p


def test_prompt_declares_schema_constraints():
    """参数约束（必填/枚举/范围）必须写进提示词，否则模型只能靠猜。"""
    schemas = {"navigate_to": {"type": "object", "required": ["pose_id"],
                "properties": {"pose_id": {"type": "string"},
                               "speed": {"type": "number", "minimum": 0.05,
                                         "maximum": 0.6}}}}
    _, user_p = build_llm_prompts("去门口", SPECS, schemas, multi_robot=True)
    assert "required" in user_p and "max" in user_p


def test_提示词包含已知点位():
    _, user_p = build_llm_prompts("去门口", SPECS, {}, multi_robot=True)
    for pose in ("home", "door", "room_a"):
        assert pose in user_p


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
