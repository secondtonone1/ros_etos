#!/usr/bin/env python3
"""检查 /etos/markers 里还有没有"车头朝向箭头"。

为什么需要它：箭头是 Marker.ARROW（type=0），ns="car"、id % 10 == 2。
删掉之后**必须程序化确认**——我（助手）看不到 RViz 画面，只能靠数据断言。

用法：python3 tools/check_car_markers.py --seconds 18
"""

import argparse
import collections
import sys

import rclpy
from rclpy.node import Node
from visualization_msgs.msg import Marker, MarkerArray

ARROW = 0


class Checker(Node):
    def __init__(self) -> None:
        super().__init__("check_car_markers")
        self.seen = collections.Counter()
        self.arrows = []
        self.frames = 0
        self.sub = self.create_subscription(MarkerArray, "/etos/markers", self.on_msg, 20)

    def on_msg(self, msg: MarkerArray) -> None:
        self.frames += 1
        for m in msg.markers:
            if m.action == Marker.DELETE:
                continue
            key = (m.ns, m.id % 10, m.type)
            self.seen[key] += 1
            if m.ns == "car" and m.id % 10 == 2 and m.type == ARROW:
                self.arrows.append((m.id, tuple(round(v, 3) for v in (m.points[0].x,)) if m.points else ()))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=18.0)
    args = ap.parse_args()
    rclpy.init()
    node = Checker()
    import time
    end = time.time() + args.seconds
    while rclpy.ok() and time.time() < end:
        rclpy.spin_once(node, timeout_sec=0.2)
    print(f"收到 {node.frames} 帧 marker 数组")
    print("车相关标记（ns=car, id%10, type）出现次数：")
    for key in sorted(node.seen):
        if key[0] == "car":
            print(f"  id%10={key[1]}  type={key[2]}  x{node.seen[key]}")
    arrows = node.seen.get(("car", 2, ARROW), 0)
    print(f"\n朝向箭头（ns=car, id%10=2, ARROW）出现次数: {arrows}")
    print("结论：" + ("✓ 箭头已删除" if arrows == 0 else "✗ 仍有箭头标记"))
    node.destroy_node()
    rclpy.shutdown()
    return 0 if arrows == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
