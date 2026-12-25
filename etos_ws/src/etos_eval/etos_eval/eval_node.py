"""把 ROS 事件落到 JSON Lines，供离线指标工具消费。

刻意做薄：只做"消息 -> JSON 行"的搬运，任何计算都在 metrics.py 里，
这样指标口径可以在没有 ROS 的环境里单测。
"""

from __future__ import annotations

import json
import os

import rclpy
from rclpy.node import Node
from rclpy.executors import ExternalShutdownException

from etos_interfaces.msg import (
    LeaseEvent,
    MissionEvent,
    ObjectState,
    RobotStatus,
)


class EvalRecorder(Node):
    def __init__(self) -> None:
        super().__init__("etos_eval")

        self.events_file = self.declare_parameter(
            "events_file", "/tmp/etos_events.jsonl").value
        self.leases_file = self.declare_parameter(
            "leases_file", "/tmp/etos_leases.jsonl").value
        # 位姿采样：离线做动图要用"某个时刻车在哪"，事件流里只有"谁在干什么"。
        self.poses_file = self.declare_parameter(
            "poses_file", "/tmp/etos_poses.jsonl").value
        # 物体世界状态：箱子在哪、谁拿着。GIF 与报告都要用它画箱子；
        # 只记位姿/事件/租约的话，箱子只会出现在 RViz，录屏里看不到。
        self.objects_file = self.declare_parameter(
            "objects_file", "/tmp/etos_objects.jsonl").value

        for path in (self.events_file, self.leases_file, self.poses_file,
                     self.objects_file):
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            if os.path.exists(path):
                os.remove(path)   # 每次启动清空，避免多轮数据混在一起

        self._events_fp = open(self.events_file, "a", encoding="utf-8")
        self._leases_fp = open(self.leases_file, "a", encoding="utf-8")
        self._poses_fp = open(self.poses_file, "a", encoding="utf-8")
        self._objects_fp = open(self.objects_file, "a", encoding="utf-8")

        self.create_subscription(MissionEvent, "/etos/events", self.on_event, 200)
        self.create_subscription(LeaseEvent, "/etos/lease_events", self.on_lease, 200)
        self.create_subscription(RobotStatus, "/etos/heartbeat", self.on_pose, 100)
        self.create_subscription(ObjectState, "/etos/objects", self.on_object, 50)

        self.get_logger().info(
            f"记录中: {self.events_file} / {self.leases_file} / {self.poses_file}")

    # ---------------------------------------------------------------- 回调
    def on_event(self, msg: MissionEvent) -> None:
        self._write(self._events_fp, {
            "mission_id": msg.mission_id,
            "node_id": msg.node_id,
            "robot_id": msg.robot_id,
            "event_type": msg.event_type,
            "detail_json": msg.detail_json,
            "stamp": {"sec": msg.stamp.sec, "nanosec": msg.stamp.nanosec},
        })

    def on_lease(self, msg: LeaseEvent) -> None:
        self._write(self._leases_fp, {
            "lease_id": msg.lease_id,
            "robot_id": msg.robot_id,
            "mission_id": msg.mission_id,
            "node_id": msg.node_id,
            "event": msg.event,
            "epoch": msg.epoch,
            "reason": msg.reason,
            "stamp": {"sec": msg.stamp.sec, "nanosec": msg.stamp.nanosec},
        })

    def on_object(self, msg: ObjectState) -> None:
        """记录物体状态：位置 + 持有者。"""
        self._write(self._objects_fp, {
            "object_id": msg.object_id,
            "held": msg.held,
            "holder_robot": msg.holder_robot,
            "pose_name": msg.pose_name,
            "x": msg.x,
            "y": msg.y,
            "epoch": msg.epoch,
            "stamp": {"sec": msg.stamp.sec, "nanosec": msg.stamp.nanosec},
        })

    @staticmethod
    def _write(fp, payload: dict) -> None:
        fp.write(json.dumps(payload, ensure_ascii=False) + "\n")
        fp.flush()   # 随时可看，进程被杀也不丢已写入的部分

    def on_pose(self, msg: RobotStatus) -> None:
        x = y = 0.0
        try:
            sx, sy = msg.sim_pose.split(",")
            x, y = float(sx), float(sy)
        except (ValueError, AttributeError):
            pass
        self._write(self._poses_fp, {
            "robot_id": msg.robot_id,
            "x": x,
            "y": y,
            "battery": msg.battery,
            "alive": msg.alive,
            "stamp": {"sec": msg.stamp.sec, "nanosec": msg.stamp.nanosec},
        })

    def destroy_node(self) -> bool:
        for fp in (self._events_fp, self._leases_fp, self._poses_fp):
            try:
                fp.close()
            except Exception:  # noqa: BLE001
                pass
        return super().destroy_node()


def main(args=None) -> None:
    rclpy.init(args=args)
    node = EvalRecorder()
    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, ExternalShutdownException):
        # Ctrl-C / SIGINT 时 rclpy 会抛 ExternalShutdownException，
        # 不接会打一整段 traceback，看起来像崩溃（真实发生过，误导排查）。
        pass
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()


if __name__ == "__main__":
    main()
