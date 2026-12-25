#!/usr/bin/env python3
"""验证 manifest：电量是真值、且只在变化/慢速兜底时上报。"""
from __future__ import annotations

import sys
import time

import rclpy
from rclpy.node import Node

from etos_interfaces.msg import SkillManifestArray

ROBOTS = ["robot_a", "robot_b", "robot_c"]


class Probe(Node):
    def __init__(self) -> None:
        super().__init__("manifest_probe")
        self.count = {r: 0 for r in ROBOTS}
        self.battery = {}
        self.skills = {}
        for r in ROBOTS:
            self.create_subscription(
                SkillManifestArray, f"/{r}/manifest", self._make_cb(r), 10
            )

    def _make_cb(self, robot: str):
        def cb(msg: SkillManifestArray) -> None:
            self.count[robot] += 1
            self.battery[robot] = msg.battery
            self.skills[robot] = len(msg.skills)
        return cb


def main() -> int:
    rclpy.init()
    n = Probe()
    print("观察 20 秒 ...")
    end = time.time() + 20
    while time.time() < end:
        rclpy.spin_once(n, timeout_sec=0.2)

    print("\n=== 收到的 manifest 条数（20 秒窗口）===")
    total = 0
    for r in ROBOTS:
        print(f"  {r}: {n.count[r]} 条   电量={n.battery.get(r)}   技能数={n.skills.get(r)}")
        total += n.count[r]
    print(f"  合计 {total} 条")

    print("\n=== 判定 ===")
    expected = {"robot_a": 0.95, "robot_b": 0.70, "robot_c": 0.55}
    ok_battery = all(
        abs(n.battery.get(r, -1) - expected[r]) < 0.02 for r in ROBOTS
    )
    # 20 秒内：慢速兜底 10s 一次 ≈ 2～3 条；原来 2s 一次会是 10 条
    ok_rate = total <= 12
    print(f"  电量是真值: {'✓' if ok_battery else '✗'}  （期望 {expected}）")
    print(f"  不再每 2s 重发: {'✓' if ok_rate else '✗'}  （20 秒内 ≤12 条；旧行为约 30 条）")
    rclpy.shutdown()
    return 0 if (ok_battery and ok_rate) else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
