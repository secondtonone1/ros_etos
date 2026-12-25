"""指标计算的单测。不需要 ROS —— 这是刻意设计的，方便在任何机器上验口径。

跑：
    cd src/etos_eval && PYTHONPATH=. python3 -m pytest test/ -v
"""

import json
import os

import pytest

from etos_eval.metrics import compute, load_jsonl, percentile, render_markdown


def ev(mission, node, robot, kind, t, detail="{}"):
    return {
        "mission_id": mission,
        "node_id": node,
        "robot_id": robot,
        "event_type": kind,
        "detail_json": detail,
        "stamp": {"sec": int(t), "nanosec": int((t - int(t)) * 1e9)},
    }


@pytest.fixture
def events():
    return [
        # m1：正常完成，两个节点分别由两台车执行
        ev("m1", "", "", "parse_start", 0.0),
        ev("m1", "", "", "parse_ok", 0.5),
        ev("m1", "n1", "robot_a", "started", 0.6),
        ev("m1", "n1", "robot_a", "succeeded", 1.6),
        ev("m1", "n2", "robot_b", "started", 1.7),
        ev("m1", "n2", "robot_b", "succeeded", 2.7),
        ev("m1", "", "", "mission_succeeded", 2.8),
        # m2：被抢占
        ev("m2", "", "", "parse_start", 10.0),
        ev("m2", "", "", "parse_ok", 10.2),
        ev("m2", "n1", "robot_a", "started", 10.3),
        ev("m2", "", "", "mission_preempted", 12.0),
        # m3：节点失败后重分配，且发生了一次重复执行
        ev("m3", "n1", "robot_b", "started", 20.0),
        ev("m3", "n1", "robot_b", "failed", 21.0),
        ev("m3", "n1", "robot_a", "started", 23.0),
        ev("m3", "n1", "robot_a", "succeeded", 25.0),
        ev("m3", "n1", "robot_a", "succeeded", 26.0),   # 重复执行
        ev("m3", "", "", "mission_succeeded", 25.1),
    ]


def test_mission_outcomes(events):
    m = compute(events)["missions"]
    assert m["total"] == 3
    assert m["succeeded"] == 2
    assert m["preempted"] == 1
    assert m["success_rate"] == pytest.approx(2 / 3)


def test_node_counts(events):
    n = compute(events)["nodes"]
    assert n["started"] == 5          # m1:2 + m2:1 + m3:2
    assert n["succeeded"] == 4        # m1:2 + m3:2
    assert n["failed"] == 1


def test_duplicate_execution_is_counted(events):
    n = compute(events)["nodes"]
    assert n["duplicate_executions"] == 1
    assert n["duplicated_nodes"] == 1
    # 节点总数 4（m1.n1 / m1.n2 / m2.n1 / m3.n1），其中 1 个发生重复
    assert n["duplicate_rate"] == pytest.approx(1 / 4)


def test_cross_robot_duplicate_is_detected(events):
    """m3.n1 先由 robot_b 执行（失败），再由 robot_a 执行成功 —— 两台车都动过手。
    只在"成功次数"上看是 1 次，看不出跨机重复；这条指标专门抓它。"""
    n = compute(events)["nodes"]
    assert n["cross_robot_nodes"] == 1
    # 但只有 robot_a 报过成功，所以"跨机重复完成"仍是 0 —— 两个口径要分开
    assert n["cross_robot_completed"] == 0


def test_no_cross_robot_when_same_robot_repeats():
    """同一台车重复执行不算跨机重复。"""
    evs = [
        ev("m", "n1", "robot_a", "started", 0.0),
        ev("m", "n1", "robot_a", "succeeded", 1.0),
        ev("m", "n1", "robot_a", "succeeded", 2.0),
        ev("m", "", "", "mission_succeeded", 2.1),
    ]
    n = compute(evs)["nodes"]
    assert n["cross_robot_nodes"] == 0
    assert n["duplicate_executions"] == 1


def test_queue_time_is_aggregated():
    """技能侧上报的 queued 事件要能算出排队时长分布。"""
    evs = [
        ev("m", "n1", "robot_a", "queued", 0.0, '{"skill":"navigate_to","waited_ms":10}'),
        ev("m", "n2", "robot_a", "queued", 1.0, '{"skill":"grasp","waited_ms":1200}'),
        ev("m", "n3", "robot_b", "queued", 2.0, '{"skill":"grasp","waited_ms":300}'),
        ev("m", "", "", "mission_succeeded", 3.0),
    ]
    q = compute(evs)["queue"]
    assert q["samples"] == 3
    assert q["max_ms"] == pytest.approx(1200)
    assert q["waited_events"] == 2          # 超过 50ms 的两条
    assert q["top_skill"] == "grasp"        # 累计等待最久
    assert q["p50_ms"] == pytest.approx(300)


def test_reassignment_latency(events):
    r = compute(events)["reassign"]
    assert r["nodes_with_retry"] == 1
    assert r["avg_latency_s"] == pytest.approx(2.0)   # 21.0 -> 23.0
    assert r["measured_from_revocation"] == 0          # 没给租约事件，只能从失败算起


def test_reassignment_latency_uses_revocation(events):
    """有租约撤销事件时，应以"系统确认失联"为起点，而不是"技能超时失败"。"""
    leases = [{
        "event": "revoked",
        "mission_id": "m3",
        "node_id": "n1",
        "robot_id": "robot_b",
        "reason": "robot_lost",
        "stamp": {"sec": 22, "nanosec": 0},
    }]
    r = compute(events, leases)["reassign"]
    assert r["measured_from_revocation"] == 1
    assert r["avg_latency_s"] == pytest.approx(1.0)    # 22.0 -> 23.0


def test_parse_latency(events):
    lat = compute(events)["latency"]
    # m1: 0.5, m2: 0.2  -> 中位数 0.35
    assert lat["parse_p50_s"] == pytest.approx(0.35)


def test_robot_execution_counts(events):
    robots = compute(events)["robots"]["executed_per_robot"]
    assert robots["robot_a"] == 3     # m1.n1 + m3.n1 (成功两次)
    assert robots["robot_b"] == 1


def test_lease_counts():
    leases = [
        {"event": "granted"}, {"event": "granted"},
        {"event": "released"}, {"event": "revoked"},
    ]
    # 传空事件也要能算租约
    result = compute([], leases)
    assert result["leases"]["granted"] == 2
    assert result["leases"]["revoked"] == 1


def test_empty_input_does_not_invent_numbers():
    result = compute([])
    assert result["missions"]["success_rate"] is None
    assert result["latency"]["mission_p50_s"] is None


def test_percentile():
    assert percentile([], 0.5) is None
    assert percentile([1.0], 0.95) == 1.0
    assert percentile([1, 2, 3, 4], 0.5) == pytest.approx(2.5)


def test_corrupt_line_is_skipped():
    # 不用 pytest 的 tmp_path：部分沙箱环境下临时目录不可写。
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_bad.jsonl")
    try:
        with open(path, "w", encoding="utf-8") as fp:
            fp.write('{"a":1}\nnot json\n{"a":2}\n')
        assert len(load_jsonl(path)) == 2
    finally:
        if os.path.exists(path):
            os.remove(path)


def test_markdown_contains_key_numbers(events):
    md = render_markdown(compute(events))
    assert "任务成功率" in md
    assert "重复执行次数" in md
    assert "66.7%" in md          # 2/3
    assert "✅ 重复执行 0 次" not in md   # 本轮有 1 次重复，不应给出正向结论
