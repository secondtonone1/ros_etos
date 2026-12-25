#!/usr/bin/env python3
"""验证 /etos/markers 里出现了"物体"方块，并且是红色、会跟着车走。

用法（配合一个已在运行的栈）：
    python3 scripts/check_box_marker.py --seconds 25
"""

from __future__ import annotations

import argparse
import sys
import time

import rclpy
from rclpy.node import Node
from visualization_msgs.msg import Marker, MarkerArray


class BoxProbe(Node):
    def __init__(self) -> None:
        super().__init__("box_probe")
        self.samples = []          # (t, r, g, b, x, y)
        self.frames = 0
        self.create_subscription(MarkerArray, "/etos/markers", self.cb, 20)

    def cb(self, msg: MarkerArray) -> None:
        self.frames += 1
        for m in msg.markers:
            if m.ns == "box":
                self.samples.append(
                    (time.time(), m.color.r, m.color.g, m.color.b,
                     m.pose.position.x, m.pose.position.y)
                )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=25.0)
    args = ap.parse_args()

    rclpy.init()
    n = BoxProbe()
    end = time.time() + args.seconds
    while time.time() < end:
        rclpy.spin_once(n, timeout_sec=0.2)

    print(f"收到 MarkerArray {n.frames} 帧，其中物体方块样本 {len(n.samples)} 个")
    if not n.samples:
        print("结论: ✗ 没有物体方块 —— 检查 viz 是否在跑、detect 是否成功")
        rclpy.shutdown()
        return 1

    # 去重后看轨迹（同一位置会重复很多帧）
    seen = []
    for s in n.samples:
        key = (round(s[4], 1), round(s[5], 1))
        if not seen or seen[-1][0] != key:
            seen.append((key, s))
    print("轨迹（去重）：")
    for (x, y), s in seen[:12]:
        r, g, b = s[1], s[2], s[3]
        tag = "红" if r > 0.7 and g < 0.4 else ("绿" if g > 0.5 else ("蓝" if b > 0.7 else "其它"))
        print(f"  ({x:5.1f}, {y:5.1f})  rgb=({r:.2f},{g:.2f},{b:.2f})  颜色={tag}")

    r, g, b = n.samples[0][1], n.samples[0][2], n.samples[0][3]
    red = r > 0.7 and g < 0.4 and b < 0.4
    moved = len(seen) > 1
    print(f"\n判定：是红色 = {'✓' if red else '✗'}   位置有变化(说明跟着车动) = {'✓' if moved else '✗'}")
    rclpy.shutdown()
    return 0 if red else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
