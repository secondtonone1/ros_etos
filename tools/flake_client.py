#!/usr/bin/env python3
"""偶发丢 action 结果——对照实验的 rclpy 客户端。

对同一动作服务端顺序发 N 个 goal，**每个都带结果超时**，统计：
    收到结果 / 结果超时 / goal 未被接受
并打印延迟。

可选 --load：本进程里再起一个 10Hz 大消息发布者，模拟演示时的真实负载
（多机心跳 + 位姿 + 大 JSON 落盘带来的 DDS 压力）。

用法：
    python3 tools/flake_client.py --n 30 --timeout 10 [--load]
"""

import argparse
import statistics
import sys
import time

import rclpy
from rclpy.action import ActionClient
from rclpy.node import Node

from etos_interfaces.action import ExecuteSkill
from etos_interfaces.msg import RobotStatus


class FlakeClient(Node):
    def __init__(self, action: str, load: bool) -> None:
        super().__init__("flake_client")
        self.client = ActionClient(self, ExecuteSkill, action)
        self.pub = None
        if load:
            self.pub = self.create_publisher(RobotStatus, "/flake_load", 10)
            self.create_timer(0.1, self._tick)
            self._msg = RobotStatus()
            self._msg.robot_id = "robot_load"
            self._msg.alive = True
            self._msg.sim_pose = "0.00,0.00"
            self._msg.skills = [f"skill_{i}" for i in range(80)]  # 让消息变大

    def _tick(self) -> None:
        self._msg.stamp = self.get_clock().now().to_msg()
        self.pub.publish(self._msg)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--action", default="/flake_test")
    ap.add_argument("--n", type=int, default=30)
    ap.add_argument("--timeout", type=float, default=10.0)
    ap.add_argument("--load", action="store_true")
    args = ap.parse_args()

    rclpy.init()
    node = FlakeClient(args.action, args.load)
    if not node.client.wait_for_server(timeout_sec=10.0):
        print("✗ 找不到动作服务端", file=sys.stderr)
        node.destroy_node()
        rclpy.shutdown()
        return 2

    ok = timeout = rejected = 0
    lat = []
    for i in range(args.n):
        goal = ExecuteSkill.Goal()
        goal.robot_id = "robot_x"
        goal.skill_name = "noop"
        goal.params_json = "{}"
        t0 = time.time()
        gh = node.client.send_goal_async(goal)
        rclpy.spin_until_future_complete(node, gh, timeout_sec=args.timeout)
        handle = gh.result() if gh.done() else None
        if handle is None or not handle.accepted:
            rejected += 1
            print(f"  [{i:02d}] goal 未被接受/无响应")
            continue
        rf = handle.get_result_async()
        rclpy.spin_until_future_complete(node, rf, timeout_sec=args.timeout)
        if not rf.done():
            timeout += 1
            print(f"  [{i:02d}] ✗ 结果超时（{args.timeout}s 内没收到）")
            continue
        res = rf.result().result
        lat.append((time.time() - t0) * 1000)
        if not res.success:
            rejected += 1
            print(f"  [{i:02d}] 结果 success=False")
        else:
            ok += 1

    print(f"\n=== rclpy 客户端（load={'on' if args.load else 'off'}）===")
    print(f"  N={args.n}  收到结果={ok}  结果超时={timeout}  其他失败={rejected}")
    if lat:
        print(f"  延迟: P50={statistics.median(lat):.0f}ms  max={max(lat):.0f}ms")
    node.destroy_node()
    rclpy.shutdown()
    return 0 if (timeout == 0 and rejected == 0) else 1


if __name__ == "__main__":
    raise SystemExit(main())
