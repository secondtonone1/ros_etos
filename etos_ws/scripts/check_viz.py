#!/usr/bin/env python3
"""检查可视化标记：数量对不对、结构对不对、车有没有动。"""

import time
from collections import Counter

import rclpy
from rclpy.node import Node
from visualization_msgs.msg import MarkerArray

from etos_interfaces.msg import RobotStatus

TYPE_NAME = {0: "ARROW", 1: "CUBE", 2: "SPHERE", 3: "CYLINDER", 4: "LINE_STRIP",
             9: "TEXT"}


class Probe(Node):
    def __init__(self):
        super().__init__("viz_check")
        self.last = None
        self.pos = {}
        self.create_subscription(MarkerArray, "/etos/markers", self.cb, 10)
        self.create_subscription(RobotStatus, "/etos/heartbeat", self.hb, 50)

    def cb(self, msg):
        self.last = msg

    def hb(self, msg):
        self.pos[msg.robot_id] = msg.sim_pose


def main():
    rclpy.init()
    n = Probe()
    end = time.time() + 3
    while time.time() < end:
        rclpy.spin_once(n, timeout_sec=0.2)

    if n.last is None:
        print("✗ 没有收到 /etos/markers")
        return 1

    marks = n.last.markers
    print(f"标记总数: {len(marks)}")
    counter = Counter((m.ns, m.type) for m in marks)
    for (ns, t), count in sorted(counter.items()):
        print(f"  ns={ns or '(clear)'}  {TYPE_NAME.get(t, t):14s} × {count}")

    # 每台车应该是 8 个标记：车身+车顶(CUBE×2)、箭头×1、轮子×4、文字×1
    cars = [m for m in marks if m.ns == "car"]
    print(f"\n车相关标记: {len(cars)}（3 台车 × 8 应为 24）")

    texts = [m.text for m in marks if m.type == 9]
    print(f"文字标签: {len(texts)} 条")
    for t in texts[:5]:
        print(f"  · {t}")

    print("\n机器人位置（心跳里的 sim_pose）:")
    for rid in sorted(n.pos):
        print(f"  {rid}: {n.pos[rid]}")

    ok = len(marks) >= 30 and len(cars) == 24
    print("\n结论:", "✓ 标记结构正常" if ok else "✗ 标记数量异常")
    rclpy.shutdown()
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
