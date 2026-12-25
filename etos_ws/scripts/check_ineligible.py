#!/usr/bin/env python3
"""验证"资格不足的车会闪黄"。

订阅 /etos/markers，统计车身标记里出现过黄色（r≈0.95,g≈0.85,b≈0.10）的时刻与机器人。
用法：python3 scripts/check_ineligible.py --seconds 30
"""

from __future__ import annotations

import argparse
import sys
import time

import rclpy
from rclpy.node import Node
from visualization_msgs.msg import Marker, MarkerArray


def is_yellow(c) -> bool:
    return c.r > 0.85 and c.g > 0.7 and c.b < 0.3


def is_grey(c) -> bool:
    return abs(c.r - 0.55) < 0.06 and abs(c.g - 0.62) < 0.06


class Probe(Node):
    def __init__(self) -> None:
        super().__init__("ineligible_probe")
        # 车身是 ns="car" 且 id 以 0 结尾（每台车 10 个标记，0 号是车身）
        self.yellow_hits = []
        self.grey_hits = 0
        self.create_subscription(MarkerArray, "/etos/markers", self.cb, 20)

    def cb(self, msg: MarkerArray) -> None:
        for m in msg.markers:
            if m.ns != "car" or m.id % 10 != 0:
                continue
            if is_yellow(m.color):
                self.yellow_hits.append((time.time(), m.id))
            elif is_grey(m.color):
                self.grey_hits += 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=30.0)
    args = ap.parse_args()

    rclpy.init()
    n = Probe()
    end = time.time() + args.seconds
    while time.time() < end:
        rclpy.spin_once(n, timeout_sec=0.2)

    print(f"黄色车身帧 {len(n.yellow_hits)} 个，灰色（空闲）车身帧 {n.grey_hits} 个")
    if not n.yellow_hits:
        print("结论: ✗ 没有黄色闪烁 —— 检查竞标是否真的排除了车（bid_skipped 事件）")
        rclpy.shutdown()
        return 1
    # 闪烁 = 黄和灰交替出现
    flashing = n.grey_hits > 0 and len(n.yellow_hits) > 1
    print(f"结论: {'✓ 出现了黄色闪烁（黄/灰交替）' if flashing else '⚠ 有黄色但没看到交替'}")
    rclpy.shutdown()
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
