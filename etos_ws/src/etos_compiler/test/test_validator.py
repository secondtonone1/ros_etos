"""校验器单测。不需要 ROS 环境，pytest 直接跑：
    python3 -m pytest test/ -v
"""

import os

import pytest

from etos_compiler.validator import (
    GraphValidator,
    assign_affinity,
    check_instruction_consistency,
    load_capabilities,
    load_schemas,
)

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(scope="module")
def validator():
    schemas = load_schemas(os.path.join(HERE, "etos_compiler", "schemas"))
    robots = load_capabilities(
        os.path.join(HERE, "etos_compiler", "config", "capabilities.yaml")
    )
    return GraphValidator(schemas, robots)


@pytest.fixture(scope="module")
def multi_validator():
    """多机口径：并列目标允许并行（资源冲突降级为告警）。"""
    schemas = load_schemas(os.path.join(HERE, "etos_compiler", "schemas"))
    robots = load_capabilities(
        os.path.join(HERE, "etos_compiler", "config", "capabilities.yaml")
    )
    return GraphValidator(
        schemas, robots, conflict_policy="warn", robot_policy="any"
    )


def graph(*nodes):
    return {"nodes": list(nodes)}


def test_happy_path(validator):
    g = graph(
        {"node_id": "n1", "skill_name": "detect", "params": {"target_color": "red"}, "depends_on": []},
        {"node_id": "n2", "skill_name": "grasp", "params": {}, "depends_on": ["n1"]},
        {"node_id": "n3", "skill_name": "speak", "params": {"text": "ok"}, "depends_on": ["n2"]},
    )
    assert validator.validate(g, "robot_a").ok


def test_bad_param_enum(validator):
    g = graph(
        {"node_id": "n1", "skill_name": "detect", "params": {"target_color": "purple"}, "depends_on": []}
    )
    report = validator.validate(g, "robot_a")
    assert not report.ok
    assert any(i.code == "BAD_PARAMS" for i in report.issues)


def test_unknown_skill(validator):
    g = graph({"node_id": "n1", "skill_name": "fly", "params": {}, "depends_on": []})
    report = validator.validate(g, "robot_a")
    assert not report.ok
    assert any(i.code == "NO_SKILL" for i in report.issues)


def test_semantic_unknown_pose(validator):
    """类型合法但语义非法：字符串没问题，但机器人不知道 roof 在哪。"""
    g = graph(
        {
            "node_id": "n1",
            "skill_name": "navigate_to",
            "params": {"pose_id": "roof"},
            "depends_on": [],
        }
    )
    report = validator.validate(g, "robot_a")
    assert not report.ok
    assert any(i.code == "SEMANTIC" for i in report.issues)


def test_cycle_detected(validator):
    g = graph(
        {"node_id": "n1", "skill_name": "detect", "params": {"target_color": "red"}, "depends_on": ["n2"]},
        {"node_id": "n2", "skill_name": "speak", "params": {"text": "x"}, "depends_on": ["n1"]},
    )
    report = validator.validate(g, "robot_a")
    assert any(i.code == "CYCLE" for i in report.issues)


def test_precondition_violation(validator):
    # grasp 需要 detected，但前面没有 detect
    g = graph({"node_id": "n1", "skill_name": "grasp", "params": {}, "depends_on": []})
    report = validator.validate(g, "robot_a")
    assert any(i.code == "PRECOND" for i in report.issues)


def test_resource_conflict(validator):
    # detect(camera) 与 grasp(arm) 无先后约束 —— 这里构造两个都用 arm 的场景
    g = graph(
        {"node_id": "n1", "skill_name": "grasp", "params": {}, "depends_on": []},
        {"node_id": "n2", "skill_name": "release", "params": {}, "depends_on": []},
    )
    report = validator.validate(g, "robot_a")
    assert any(i.code == "RESOURCE" for i in report.issues)


def test_color_drift_is_caught_by_consistency_check():
    """指令要紫色，模型把 target_color 悄悄改成 red（因为 red 在 enum 里）。"""
    plan = graph(
        {"node_id": "n1", "skill_name": "detect", "params": {"target_color": "red"},
         "depends_on": []}
    )
    issues = check_instruction_consistency("抓取紫色箱子", plan)
    assert any(i.code == "MISMATCH" for i in issues)


def test_matching_color_passes():
    plan = graph(
        {"node_id": "n1", "skill_name": "detect", "params": {"target_color": "red"},
         "depends_on": []}
    )
    assert check_instruction_consistency("把红色箱子搬到门口", plan) == []


def test_silent_speed_clamp_is_caught():
    """指令要"音速"，模型把 speed 静默钳到 schema 上限 0.6 —— 静默改需求，必须拒绝。"""
    plan = graph(
        {"node_id": "n1", "skill_name": "navigate_to",
         "params": {"pose_id": "door", "speed": 0.6}, "depends_on": []}
    )
    issues = check_instruction_consistency("以音速冲过去", plan)
    assert any(i.code == "MISMATCH" for i in issues)


def test_unknown_object_is_rejected_by_param_domain(validator):
    """模型编造 object="coffee" —— 参数类型合法，但机器人不认识这个物体。"""
    g = graph(
        {"node_id": "n1", "skill_name": "detect", "params": {"target_color": "red"},
         "depends_on": []},
        {"node_id": "n2", "skill_name": "grasp", "params": {"object": "coffee"},
         "depends_on": ["n1"]},
    )
    report = validator.validate(g, "robot_a")
    assert not report.ok
    assert any(i.code == "SEMANTIC" for i in report.issues)


def test_fabricated_actions_are_rejected():
    """"帮我倒杯咖啡"里没有任何抓取/检测/导航的依据，模型却编了一整套。"""
    plan = graph(
        {"node_id": "n1", "skill_name": "navigate_to", "params": {"pose_id": "table"},
         "depends_on": []},
        {"node_id": "n2", "skill_name": "detect", "params": {"target_color": "red"},
         "depends_on": ["n1"]},
        {"node_id": "n3", "skill_name": "grasp", "params": {"object": "red"},
         "depends_on": ["n2"]},
    )
    issues = check_instruction_consistency("帮我倒杯咖啡", plan)
    codes = {i.code for i in issues}
    assert "NO_EVIDENCE" in codes
    # detect 已豁免（纯感知、无副作用），所以只有 navigate_to 和 grasp 会被判无依据
    assert len([i for i in issues if i.code == "NO_EVIDENCE"]) == 2


def test_pose_substitution_is_detected():
    """"导航到楼顶"：楼顶不是已知点位，模型悄悄改成 home。"""
    robots = load_capabilities(
        os.path.join(HERE, "etos_compiler", "config", "capabilities.yaml")
    )
    plan = graph(
        {"node_id": "n1", "skill_name": "navigate_to", "params": {"pose_id": "home"},
         "depends_on": []}
    )
    issues = check_instruction_consistency("导航到楼顶", plan, robots["robot_a"])
    assert any(i.code == "POSE_SUBSTITUTED" for i in issues)


def test_legit_instruction_has_no_evidence_issues():
    """正常指令不应被证据检查误伤。"""
    plan = graph(
        {"node_id": "n1", "skill_name": "detect", "params": {"target_color": "red"},
         "depends_on": []},
        {"node_id": "n2", "skill_name": "grasp", "params": {"object": "red"},
         "depends_on": ["n1"]},
        {"node_id": "n3", "skill_name": "navigate_to", "params": {"pose_id": "door"},
         "depends_on": ["n2"]},
    )
    issues = check_instruction_consistency("把红色箱子搬到门口", plan)
    assert [i for i in issues if i.code == "NO_EVIDENCE"] == []


def test_resource_conflict_becomes_warning_in_multi_robot():
    """多机模式下同样的图不应被拒 —— 分给不同机器人就没有冲突。"""
    schemas = load_schemas(os.path.join(HERE, "etos_compiler", "schemas"))
    robots = load_capabilities(
        os.path.join(HERE, "etos_compiler", "config", "capabilities.yaml")
    )
    lenient = GraphValidator(schemas, robots, conflict_policy="warn")
    g = graph(
        {"node_id": "n1", "skill_name": "navigate_to", "params": {"pose_id": "room_a"}, "depends_on": []},
        {"node_id": "n2", "skill_name": "navigate_to", "params": {"pose_id": "room_b"}, "depends_on": []},
        {"node_id": "n3", "skill_name": "navigate_to", "params": {"pose_id": "room_c"}, "depends_on": []},
    )
    report = lenient.validate(g, "robot_a")
    assert report.ok, report.to_json()
    assert any(w.code == "RESOURCE" for w in report.warnings)


def test_non_enum_color_is_caught():
    """指令说"彩虹色"（非枚举），模型却挑了 red —— 必须判为漂移。
    漏网过一次：早先颜色词表里没有"彩虹"，mentioned 为空就跳过了检查。"""
    plan = graph(
        {"node_id": "n1", "skill_name": "detect", "params": {"target_color": "red"},
         "depends_on": []}
    )
    issues = check_instruction_consistency("抓取彩虹色箱子", plan)
    assert any(i.code == "MISMATCH" for i in issues)


def test_colloquial_return_has_evidence():
    """"回起点再播报"里没有"回到"，触发词必须覆盖口语的"回"。"""
    plan = graph(
        {"node_id": "n1", "skill_name": "navigate_to", "params": {"pose_id": "home"},
         "depends_on": []}
    )
    issues = check_instruction_consistency("回起点再播报", plan)
    assert [i for i in issues if i.code == "NO_EVIDENCE"] == []


def test_multi_robot_accepts_skill_only_one_robot_has():
    """多机模式：只要有一台车会做，节点就可行（不再按 robot_a 的超集）。"""
    schemas = load_schemas(os.path.join(HERE, "etos_compiler", "schemas"))
    robots = {
        "robot_z": {"poses": ["door"], "skills": {
            "grasp": {"resource_locks": ["arm"], "param_domain": {}}}},
        "robot_y": {"poses": ["door"], "skills": {
            "navigate_to": {"resource_locks": ["chassis"],
                            "param_domain": {"pose_id": "poses"}}}},
    }
    multi = GraphValidator(schemas, robots, conflict_policy="warn", robot_policy="any")
    g = graph({"node_id": "n1", "skill_name": "grasp",
               "params": {"object": "box"}, "depends_on": []})
    assert multi.validate(g, "robot_z").ok


def test_multi_robot_rejects_skill_nobody_has():
    """没有任何机器人会的技能，多机模式也必须拒。"""
    schemas = load_schemas(os.path.join(HERE, "etos_compiler", "schemas"))
    robots = {"robot_z": {"poses": ["door"], "skills": {
        "navigate_to": {"resource_locks": ["chassis"],
                        "param_domain": {"pose_id": "poses"}}}}
    }
    multi = GraphValidator(schemas, robots, conflict_policy="warn", robot_policy="any")
    g = graph({"node_id": "n1", "skill_name": "grasp", "params": {}, "depends_on": []})
    report = multi.validate(g, "robot_z")
    assert not report.ok
    assert any(i.code == "NO_SKILL" for i in report.issues)


def _patrol_chain():
    """三个房间串行的巡逻（LLM 实测会这么编）。"""
    return graph(
        {"node_id": "n1", "skill_name": "navigate_to",
         "params": {"pose_id": "room_a"}, "depends_on": []},
        {"node_id": "n2", "skill_name": "navigate_to",
         "params": {"pose_id": "room_b"}, "depends_on": ["n1"]},
        {"node_id": "n3", "skill_name": "navigate_to",
         "params": {"pose_id": "room_c"}, "depends_on": ["n2"]},
    )


def _patrol_parallel():
    """同样三个房间，但互不依赖（模板编译器的产物）。"""
    return graph(
        {"node_id": "n1", "skill_name": "navigate_to",
         "params": {"pose_id": "room_a"}, "depends_on": []},
        {"node_id": "n2", "skill_name": "navigate_to",
         "params": {"pose_id": "room_b"}, "depends_on": []},
        {"node_id": "n3", "skill_name": "navigate_to",
         "params": {"pose_id": "room_c"}, "depends_on": []},
    )


def test_over_serialized_warns_when_instruction_has_no_order(multi_validator):
    """指令没要求顺序，却把同技能不同目标串起来 -> 告警（不拦执行）。"""
    report = multi_validator.validate_with_instruction(_patrol_chain(), "robot_a", "巡检实验室")
    assert report.ok, report.to_json()
    assert any(w.code == "OVER_SERIALIZED" for w in report.warnings)


def test_parallel_patrol_has_no_warning(multi_validator):
    report = multi_validator.validate_with_instruction(_patrol_parallel(), "robot_a", "巡检实验室")
    assert not any(w.code == "OVER_SERIALIZED" for w in report.warnings)


def test_explicit_order_suppresses_warning(multi_validator):
    """指令明说了先后（先…再…），串行就是用户要的，不该告警。"""
    report = multi_validator.validate_with_instruction(
        _patrol_chain(), "robot_a", "先去房间1再去房间2"
    )
    assert not any(w.code == "OVER_SERIALIZED" for w in report.warnings)


def test_causal_chain_is_not_over_serialized(multi_validator):
    """有因果前置的链（detect->grasp->release）不算"过度串行"。"""
    g = graph(
        {"node_id": "n1", "skill_name": "detect",
         "params": {"target_color": "red"}, "depends_on": []},
        {"node_id": "n2", "skill_name": "grasp",
         "params": {"object": "red_box"}, "depends_on": ["n1"]},
        {"node_id": "n3", "skill_name": "release",
         "params": {}, "depends_on": ["n2"]},
    )
    report = multi_validator.validate_with_instruction(g, "robot_a", "把红色箱子搬到门口")
    assert not any(w.code == "OVER_SERIALIZED" for w in report.warnings)


def test_single_robot_mode_does_not_warn_about_chaining(validator):
    """单机模式下串行是正确做法（底盘独占），不该报 OR 告警刷屏。"""
    report = validator.validate_with_instruction(_patrol_chain(), "robot_a", "巡检实验室")
    assert not any(w.code == "OVER_SERIALIZED" for w in report.warnings)


def test_single_robot_patrol_stays_chained():
    """单机模式下模板编译器必须产出串行巡检图，否则会被校验器拦。"""
    import sys
    import types

    rcl = types.ModuleType("rclpy")
    node_mod = types.ModuleType("rclpy.node")

    class _Node:  # noqa: D401
        pass

    node_mod.Node = _Node
    sys.modules.setdefault("rclpy", rcl)
    sys.modules.setdefault("rclpy.node", node_mod)
    interfaces = types.ModuleType("etos_interfaces")
    msg = types.ModuleType("etos_interfaces.msg")
    srv = types.ModuleType("etos_interfaces.srv")

    class _Msg:
        pass

    msg.TaskGraph = _Msg
    msg.TaskNode = _Msg
    srv.CompileMission = _Msg
    sys.modules.setdefault("etos_interfaces", interfaces)
    sys.modules.setdefault("etos_interfaces.msg", msg)
    sys.modules.setdefault("etos_interfaces.srv", srv)

    from etos_compiler.compiler_node import template_compile

    single = template_compile("巡检实验室", multi_robot=False)
    assert single is not None
    assert [n["depends_on"] for n in single["nodes"][:3]] == [[], ["n1"], ["n2"]]

    multi = template_compile("巡检实验室", multi_robot=True)
    assert multi is not None
    assert [n["depends_on"] for n in multi["nodes"][:3]] == [[], [], []]


class TestAffinity:
    """物体操作链必须绑定同一台车，否则会出现「没拿箱子的车跑到门口」。"""

    def test_grasp_chain_is_bound(self):
        plan = graph(
            {"node_id": "n1", "skill_name": "navigate_to",
             "params": {"pose_id": "table"}, "depends_on": []},
            {"node_id": "n2", "skill_name": "detect",
             "params": {"target_color": "red"}, "depends_on": ["n1"]},
            {"node_id": "n3", "skill_name": "grasp",
             "params": {"object": "red_box"}, "depends_on": ["n2"]},
            {"node_id": "n4", "skill_name": "navigate_to",
             "params": {"pose_id": "door"}, "depends_on": ["n3"]},
            {"node_id": "n5", "skill_name": "release",
             "params": {}, "depends_on": ["n4"]},
        )
        out = assign_affinity(plan)
        tags = {n["node_id"]: n.get("affinity", "") for n in out["nodes"]}
        assert len(set(tags.values())) == 1, tags
        assert list(tags.values())[0], "搬运链必须有亲和标记"

    def test_patrol_is_not_bound(self):
        plan = graph(
            {"node_id": "n1", "skill_name": "navigate_to",
             "params": {"pose_id": "room_a"}, "depends_on": []},
            {"node_id": "n2", "skill_name": "navigate_to",
             "params": {"pose_id": "room_b"}, "depends_on": []},
            {"node_id": "n3", "skill_name": "speak",
             "params": {"text": "ok"}, "depends_on": ["n1"]},
        )
        out = assign_affinity(plan)
        assert all(not n.get("affinity") for n in out["nodes"]), \
            "巡检/播报不该绑定同一台车"

    def test_two_objects_get_different_tags(self):
        plan = graph(
            {"node_id": "a1", "skill_name": "grasp",
             "params": {"object": "red_box"}, "depends_on": []},
            {"node_id": "b1", "skill_name": "grasp",
             "params": {"object": "blue_box"}, "depends_on": []},
        )
        out = assign_affinity(plan)
        tags = [n.get("affinity") for n in out["nodes"]]
        assert tags[0] and tags[1] and tags[0] != tags[1]


class TestObjectId:
    """物体要有跨任务稳定的 id（box:red），世界服务才能跨任务记住它在哪。"""

    def test_object_id_comes_from_color(self):
        plan = graph(
            {"node_id": "n1", "skill_name": "detect",
             "params": {"target_color": "red"}, "depends_on": []},
            {"node_id": "n2", "skill_name": "grasp",
             "params": {"object": "red_box"}, "depends_on": ["n1"]},
        )
        out = assign_affinity(plan)
        ids = {n["node_id"]: n.get("object_id", "") for n in out["nodes"]}
        assert ids["n1"] == "box:red" and ids["n2"] == "box:red"

    def test_object_id_falls_back_to_group_number(self):
        plan = graph(
            {"node_id": "n1", "skill_name": "grasp",
             "params": {"object": "box"}, "depends_on": []},
        )
        out = assign_affinity(plan)
        assert out["nodes"][0].get("object_id"), "取不到颜色也要有 id"

    def test_blue_object_gets_blue_id(self):
        plan = graph(
            {"node_id": "n1", "skill_name": "detect",
             "params": {"target_color": "blue"}, "depends_on": []},
        )
        assert assign_affinity(plan)["nodes"][0]["object_id"] == "box:blue"
