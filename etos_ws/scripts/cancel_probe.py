#!/usr/bin/env python3
"""取消透传验证：发一个长技能，中途取消，量它多久真的停下。

为什么单独写节点：`ros2 action` CLI 没有 cancel 子命令，
只有 rclpy 的客户端才能发真正的 Action cancel（也就是链路里那一条）。
"""

from __future__ import annotations

import sys
import time

import os

import rclpy
from rclpy.action import ActionClient
from rclpy.node import Node

from etos_interfaces.action import ExecuteSkill
from etos_interfaces.srv import AcquireLease


class CancelProbe(Node):
    def __init__(self) -> None:
        super().__init__("cancel_probe")
        self.client = ActionClient(self, ExecuteSkill, "/robot_a/execute_skill")
        self.lease_client = self.create_client(AcquireLease, "/acquire_lease")

    def acquire(self, node_id: str, ttl: float = 60.0):
        if not self.lease_client.wait_for_service(timeout_sec=5.0):
            return None
        req = AcquireLease.Request()
        # 鉴权：launch 默认开令牌（etos-demo-token-2026），不带 token 会被直接拒绝
        # —— 曾经因此 "✗ 拿不到租约"（test_reliability 第 1 节）。
        req.token = os.environ.get("ETOS_TOKEN", "etos-demo-token-2026")
        req.mission_id = "probe"
        req.node_id = node_id
        req.robot_id = "robot_a"
        req.ttl_sec = ttl
        fut = self.lease_client.call_async(req)
        rclpy.spin_until_future_complete(self, fut, timeout_sec=5.0)
        return fut.result()


def main() -> int:
    rclpy.init()
    n = CancelProbe()

    if not n.client.wait_for_server(timeout_sec=10.0):
        print("✗ 找不到技能 action 服务")
        return 1

    res = n.acquire("cancel_probe")
    if res is None or not res.granted:
        print("✗ 拿不到租约")
        return 1

    goal = ExecuteSkill.Goal()
    goal.robot_id = "robot_a"
    goal.skill_name = "navigate_to"
    goal.params_json = '{"pose_id": "room_c"}'
    goal.lease_id = res.lease_id
    goal.epoch = res.epoch
    goal.priority = 100
    goal.target_pose = "room_c"

    t0 = time.time()
    send = n.client.send_goal_async(goal)
    rclpy.spin_until_future_complete(n, send, timeout_sec=10.0)
    handle = send.result()
    if handle is None or not handle.accepted:
        print("✗ goal 未被接受")
        return 1
    print(f"  goal 已接受（技能会跑约 3.7s）")

    time.sleep(0.8)
    t_cancel = time.time()
    cancel_fut = handle.cancel_goal_async()
    rclpy.spin_until_future_complete(n, cancel_fut, timeout_sec=5.0)

    result_fut = handle.get_result_async()
    rclpy.spin_until_future_complete(n, result_fut, timeout_sec=15.0)
    t_done = time.time()
    wrapped = result_fut.result()

    status = getattr(wrapped, "status", None)
    elapsed_total = t_done - t0
    elapsed_after_cancel = t_done - t_cancel
    print(f"  总耗时 {elapsed_total:.2f}s；取消后 {elapsed_after_cancel:.2f}s 才结束")
    print(f"  结果码 status={status}（4=CANCELED）")
    ok = elapsed_after_cancel < 1.2
    print("  结论: " + ("✓ 取消被及时透传（<1.2s 停下）" if ok else "✗ 取消响应过慢"))
    rclpy.shutdown()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
