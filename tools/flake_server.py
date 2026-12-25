#!/usr/bin/env python3
"""偶发丢 action 结果——对照实验用的"哑"动作服务端。

只用仓库里已有的 `etos_interfaces/action/ExecuteSkill` 类型，不引入新接口。
行为：任何 goal 都立即 ACCEPT + SUCCEED（不等任何真实技能），
这样客户端层面的"收到/没收到结果"就能干净地暴露出来。

用法：python3 tools/flake_server.py [--action /flake_test]
"""

import argparse
import sys
import time

import rclpy
from rclpy.action import ActionServer
from rclpy.executors import MultiThreadedExecutor
from rclpy.node import Node

from etos_interfaces.action import ExecuteSkill


class FlakeServer(Node):
    def __init__(self, name: str) -> None:
        super().__init__("flake_server")
        self.count = 0
        self.names = []
        self.srv = ActionServer(self, ExecuteSkill, name, self.on_goal)
        self.get_logger().info(f"哑动作服务端已就绪: {name}")

    async def on_goal(self, goal_handle):
        self.count += 1
        n = self.count
        self.names.append(n)
        self.get_logger().info(f"goal #{n} 收到 {goal_handle.request.skill_name}")
        result = ExecuteSkill.Result()
        result.success = True
        result.error_code = 0
        result.error_detail = ""
        result.effects_json = '{"noop": true}'
        goal_handle.succeed()
        return result


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--action", default="/flake_test")
    args = ap.parse_args()
    rclpy.init()
    node = FlakeServer(args.action)
    ex = MultiThreadedExecutor()
    ex.add_node(node)
    try:
        ex.spin()
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        rclpy.shutdown()
    print(f"server 共收到 {node.count} 个 goal", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
