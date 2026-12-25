"""ETOS 可视化：把三台机器人和任务点画到 RViz 里。

小车是用基本几何体拼的（车身 + 车顶 + 四个轮子 + 朝向箭头），
不依赖任何外部模型文件，改尺寸就改常量。

颜色语义（和演示手册一致）：
    灰蓝  = 空闲
    绿    = 执行中
    橙    = 被抢占
    红    = 失联 / 租约被撤销

它只订阅事件和心跳，不参与任何控制 —— 掉线了也不影响系统运行。
"""

from __future__ import annotations

import math
import json
import time

import rclpy
from rclpy.node import Node
from rclpy.executors import ExternalShutdownException

from geometry_msgs.msg import Point
from visualization_msgs.msg import Marker, MarkerArray

from etos_interfaces.msg import LeaseEvent, MissionEvent, ObjectState, RobotStatus

# ---------------------------------------------------------------- 外观常量
CAR_LEN = 0.62          # 车长
CAR_WID = 0.40          # 车宽
BODY_H = 0.12           # 车身厚度
WHEEL_D = 0.10          # 轮径
WHEEL_W = 0.06          # 轮宽

C_IDLE = (0.55, 0.62, 0.70, 1.0)      # 空闲：灰蓝
C_BUSY = (0.15, 0.75, 0.35, 1.0)      # 执行中：绿
C_PREEMPT = (0.95, 0.60, 0.10, 1.0)   # 被抢占：橙
C_LOST = (0.88, 0.18, 0.18, 1.0)      # 失联：红
# 失联车的车身：半透明暗红。为什么不直接用亮红实心：
# 接管时新车会开到旧车的位置，两台车重叠 —— 实心红会把活车的绿色整个盖住，
# 现场看到的是"绿色没了"，而不是"旧车留在原地"。半透明才不会挡住活车。
C_LOST_FADE = (0.55, 0.12, 0.12, 0.28)
C_INELIGIBLE = (0.95, 0.85, 0.10, 1.0)  # 竞标被排除（能力不足）：黄
C_POSE = (0.35, 0.30, 0.75, 0.55)     # 任务点：半透明紫

# 物体（箱子）：按检测到的颜色上色。默认红 —— 演示里最常搬的是红箱子。
BOX_SIZE = 0.26         # 方块边长
BOX_Z = 0.13            # 方块中心高度（贴地）
# 被车拿着时，箱子要画到**车顶上方** —— 画在地面高度会被车身挡住，
# 现场看起来就是"箱子没了"，看不出它正被搬着走。
CAR_BOX_Z = 0.42
BOX_COLORS = {
    "red": (0.85, 0.15, 0.15, 1.0),
    "green": (0.15, 0.70, 0.25, 1.0),
    "blue": (0.20, 0.40, 0.90, 1.0),
}
C_BOX_DEFAULT = BOX_COLORS["red"]

# 门框：用一个方点表示"门"太抽象了，画成两根立柱 + 横梁更像门
C_DOOR = (0.62, 0.40, 0.18, 1.0)   # 木色
DOOR_OPEN_W = 0.90                  # 门洞宽度
DOOR_POST = 0.08                    # 立柱/横梁截面
DOOR_H = 1.00                       # 门高

# 轮子：圆柱默认绕 Z 轴，转 90° 绕 X 后轴线变成 Y，看起来才像轮子
WHEEL_QUAT = (math.sin(math.pi / 4), 0.0, 0.0, math.cos(math.pi / 4))

# 状态 -> 颜色。抽成表 + 纯函数，是为了能脱离 ROS 单测（见 test/test_viz.py）
STATE_COLORS = {
    "idle": C_IDLE,
    "busy": C_BUSY,
    "preempt": C_PREEMPT,
    "lost": C_LOST,
    "ineligible": C_INELIGIBLE,
}

# "闪一下"的时长与闪烁周期：太短看不见，太长像故障
FLASH_SEC = 1.8
FLASH_PERIOD = 0.25
# "接管中"提示持续时长（秒）：机器人重新拿起别人掉的物体之后
TAKEOVER_SEC = 5.0


def parse_pose_table(text: str) -> dict:
    out = {}
    for item in text.split(";"):
        if ":" not in item:
            continue
        name, xy = item.split(":", 1)
        try:
            x, y = xy.split(",")
            out[name.strip()] = (float(x), float(y))
        except ValueError:
            continue
    return out


def color_for(state: str):
    """状态到颜色。未知状态一律当空闲 —— 可视化宁可画错颜色，也不能崩。"""
    return STATE_COLORS.get(state, C_IDLE)


def apply_heartbeat(info: dict, sim_pose: str, battery: float, alive: bool) -> None:
    """心跳更新位置/电量；从"失联"恢复说明重新上线。"""
    try:
        x, y = sim_pose.split(",")
        info["x"], info["y"] = float(x), float(y)
    except ValueError:
        info.setdefault("x", 0.0)
        info.setdefault("y", 0.0)
    info["battery"] = battery
    info["alive"] = alive
    if alive and info.get("state") == "lost":
        info["state"] = "idle"


def apply_mission_event(info: dict, event_type: str, node_id: str = "") -> bool:
    """把任务事件映射成机器人状态。返回是否识别了该事件。"""
    # 失联是**粘性**状态：只有真的收到心跳（apply_heartbeat）才能恢复。
    # 为什么：机器人被杀之后，调度器还会补发 failed / stop_wait 之类的事件，
    # 如果让这些事件改状态，失联车会立刻"复活"成灰色 —— 现场看不到是谁死了。
    # 实测：revoked 之后紧跟一条 failed，幽灵标记就被覆盖掉了。
    if info.get("state") == "lost":
        return False
    if event_type == "started":
        info["state"] = "busy"
        info["node"] = node_id
    elif event_type in ("succeeded", "failed"):
        info["state"] = "idle"
        info["node"] = ""
    elif event_type in ("mission_preempted", "mission_canceled"):
        info["state"] = "preempt"
        info["node"] = ""
    elif event_type == "mission_succeeded":
        info["state"] = "idle"
        info["node"] = ""
    elif event_type == "bid_skipped":
        # 能力不足被排除出竞标：闪黄提示（由 viz 在 FLASH_SEC 内清除）
        info["state"] = "ineligible"
        info["node"] = node_id
    else:
        return False
    return True


def flash_color(now: float, flash_until: float, state: str):
    """在闪烁窗口内交替黄/灰，制造"闪一下"的效果。窗口外按状态正常着色。"""
    if state != "ineligible" or now >= flash_until:
        return color_for(state)
    on = int(now / FLASH_PERIOD) % 2 == 0
    return C_INELIGIBLE if on else C_IDLE


def car_style(state: str) -> dict:
    """车的外观策略。把"失联车怎么画"从绘制函数里拆出来，方便单测。

    失联车：半透明 + 不画箭头/轮子，只留车身和 ✗ 标签。
    以前整台车（含细箭头）实心变红：箭头细得像一根红线，而且和接管的活车
    重叠时会把绿色完全盖住。
    """
    if state == "lost":
        return {
            "color": C_LOST_FADE,
            "draw_arrow": False,
            "draw_wheels": False,
            "label_suffix": "  ✗ 失联",
        }
    return {"color": None, "draw_arrow": True, "draw_wheels": True, "label_suffix": ""}


def world_boxes(world_objects: dict) -> list:
    """把世界服务发布的物体状态转成绘制参数（纯函数，便于单测）。

    为什么需要它：箱子的权威状态来自 etos_world（谁拿着、掉在哪），
    而不是从事件流里猜 —— 猜法在"carrier 丢失"时会给出错误位置。
    """
    out = []
    for oid in sorted(world_objects):
        o = world_objects[oid]
        # 颜色：优先用消息里的字段；缺了就从 object_id 推（"box:blue" -> blue）。
        # 推不出再回落红色默认值。可视化宁可颜色不对，也不能因为缺字段崩掉。
        color_name = o.get("color") or (oid.split(":")[-1] if ":" in oid else "") or "red"
        color = BOX_COLORS.get(str(color_name).lower(), C_BOX_DEFAULT)
        out.append({
            "id": len(out),
            "object_id": oid,
            "color": color,
            "x": o.get("x", 0.0),
            "y": o.get("y", 0.0),
            "z": CAR_BOX_Z if o.get("held") else BOX_Z,
            "held": bool(o.get("held")),
            "holder": o.get("holder", ""),
        })
    return out


def apply_lease_event(info: dict, event: str) -> bool:
    """租约事件：撤销 = 当场变红；新授权 = 变绿（失联状态不被覆盖）。"""
    if event == "revoked":
        info["state"] = "lost"
        info["node"] = ""
    elif event == "granted" and info.get("state") != "lost":
        info["state"] = "busy"
    else:
        return False
    return True


class VizNode(Node):
    def __init__(self) -> None:
        super().__init__("etos_viz")
        self.frame_id = self.declare_parameter("frame_id", "map").value
        table = self.declare_parameter(
            "pose_table",
            "home:0,0;door:8,0;table:2,3;room_a:2,2;room_b:6,2;room_c:4,6",
        ).value
        self.poses = parse_pose_table(table)

        # robot_id -> {"x","y","battery","alive","state","node"}
        self.robots: dict = {}

        self.pub = self.create_publisher(MarkerArray, "/etos/markers", 10)
        self._cleared_once = False   # 只在首帧清场，之后不再每帧 DELETEALL
        # 物体（箱子）由 etos_world 的 /etos/objects 驱动，这里只记已发过多少个标记，
        # 用于在物体变少时按 id 精确回收（不再维护一份本地的箱子列表）。
        self._box_count = 0
        # 竞标被排除的闪烁截止时刻：{robot_id: monotonic+FLASH_SEC}
        self.flash_until: dict = {}
        # 接管提示：{robot_id: monotonic 截止时刻}
        self.takeover_until: dict = {}
        self.create_subscription(RobotStatus, "/etos/heartbeat", self.on_heartbeat, 50)
        self.create_subscription(MissionEvent, "/etos/events", self.on_event, 200)
        self.create_subscription(LeaseEvent, "/etos/lease_events", self.on_lease, 50)
        # 物体世界状态：由 etos_world 发布（谁拿着、掉在哪）。
        # 有它之后箱子不必再从事件里"猜" —— 猜法在 carrier 丢失时会错。
        self.create_subscription(ObjectState, "/etos/objects", self.on_object, 20)
        self.world_objects: dict = {}
        self.timer = self.create_timer(0.1, self.publish_markers)

        self.get_logger().info(
            f"可视化就绪：{len(self.poses)} 个任务点，发布 /etos/markers")

    # ------------------------------------------------------------ 回调
    def on_heartbeat(self, msg: RobotStatus) -> None:
        info = self.robots.setdefault(
            msg.robot_id, {"state": "idle", "node": "", "battery": 0.0})
        apply_heartbeat(info, msg.sim_pose, msg.battery, msg.alive)

    def on_event(self, msg: MissionEvent) -> None:
        # 接管提示：机器人把别人掉的物体重新拿起来后，5 秒内标签显示"← 接管中"。
        # 现场最常被问的就是"这台车为什么突然开过来"——给一句提示省很多解说。
        if msg.event_type == "object_recovered" and msg.robot_id:
            self.takeover_until[msg.robot_id] = time.monotonic() + TAKEOVER_SEC
        info = self.robots.get(msg.robot_id) or {}
        if msg.event_type == "bid_skipped" and msg.robot_id:
            # 资格不足：让这台车闪一下黄，比"什么都不显示"明确得多
            self.flash_until[msg.robot_id] = time.monotonic() + FLASH_SEC
        rid = msg.robot_id
        if not rid or rid not in self.robots:
            return
        apply_mission_event(self.robots[rid], msg.event_type, msg.node_id)

    def on_object(self, msg: ObjectState) -> None:
        """世界服务的物体状态是权威的：覆盖"从事件里猜"出来的箱子位置。"""
        self.world_objects[msg.object_id] = {
            "held": msg.held,
            "holder": msg.holder_robot,
            "pose_name": msg.pose_name,
            "x": msg.x,
            "y": msg.y,
            "color": (msg.object_id.split(":")[-1] or "red"),
        }

    def on_lease(self, msg: LeaseEvent) -> None:
        info = self.robots.get(msg.robot_id)
        if info is None:
            return
        apply_lease_event(info, msg.event)
    # ------------------------------------------------------------ 画图
    def _marker(self, ns: str, mid: int, mtype: int, scale=(1.0, 1.0, 1.0),
                color=(1.0, 1.0, 1.0, 1.0), pos=(0.0, 0.0, 0.0), text: str = "") -> Marker:
        m = Marker()
        m.header.frame_id = self.frame_id
        m.header.stamp = self.get_clock().now().to_msg()
        m.ns = ns
        m.id = mid
        m.type = mtype
        m.action = Marker.ADD
        m.pose.position.x, m.pose.position.y, m.pose.position.z = pos
        m.pose.orientation.w = 1.0
        m.scale.x, m.scale.y, m.scale.z = scale
        m.color.r, m.color.g, m.color.b, m.color.a = color
        if text:
            m.text = text
        return m

    def _car(self, rid: str, info: dict, base_id: int) -> list:
        x = info.get("x", 0.0)
        y = info.get("y", 0.0)
        state = info.get("state", "idle")
        now = time.monotonic()
        until = self.flash_until.get(rid, 0.0)
        if state == "ineligible" and now >= until:
            info["state"] = "idle"
            info["node"] = ""
            state = "idle"
        style = car_style(state)
        color = style["color"] if style["color"] is not None \
            else flash_color(now, until, state)

        ms = [
            # 车身
            self._marker("car", base_id + 0, Marker.CUBE,
                         (CAR_LEN, CAR_WID, BODY_H), color, (x, y, BODY_H / 2)),
            # 车顶（稍微靠后，看起来像驾驶舱）
            self._marker("car", base_id + 1, Marker.CUBE,
                         (CAR_LEN * 0.48, CAR_WID * 0.86, BODY_H * 0.9),
                         tuple(c * 1.15 for c in color[:3]) + (color[3],),
                         (x - CAR_LEN * 0.05, y, BODY_H * 1.75)),
        ]

        def drop(mid: int) -> None:
            """不再绘制的标记要显式删除 —— 取消 DELETEALL 后不会自动消失。"""
            dm = Marker()
            dm.ns = "car"
            dm.id = mid
            dm.action = Marker.DELETE
            ms.append(dm)

        if style["draw_arrow"]:
            arrow = self._marker("car", base_id + 2, Marker.ARROW,
                                 (0.05, 0.10, 0.06), color, (x, y, BODY_H * 2.2))
            arrow.points = [
                Point(x=x, y=y, z=BODY_H * 2.2),
                Point(x=x + CAR_LEN * 0.55, y=y, z=BODY_H * 2.2),
            ]
            ms.append(arrow)
        else:
            drop(base_id + 2)

        if style["draw_wheels"]:
            for k, (dx, dy) in enumerate([
                (CAR_LEN * 0.32, CAR_WID / 2), (CAR_LEN * 0.32, -CAR_WID / 2),
                (-CAR_LEN * 0.32, CAR_WID / 2), (-CAR_LEN * 0.32, -CAR_WID / 2),
            ]):
                wheel = self._marker("car", base_id + 3 + k, Marker.CYLINDER,
                                     (WHEEL_D, WHEEL_D, WHEEL_W),
                                     (0.12, 0.12, 0.12, 1.0),
                                     (x + dx, y + dy, WHEEL_D / 2))
                wheel.pose.orientation.x = WHEEL_QUAT[0]
                wheel.pose.orientation.y = WHEEL_QUAT[1]
                wheel.pose.orientation.z = WHEEL_QUAT[2]
                wheel.pose.orientation.w = WHEEL_QUAT[3]
                ms.append(wheel)
        else:
            for k in range(4):
                drop(base_id + 3 + k)

        # 标签：名字 + 电量 + 当前节点 / 状态后缀
        label = f"{rid}  {info.get('battery', 0.0):.2f}"
        if state == "ineligible" and now < until:
            label += "  不具备该能力"
        if state == "busy" and info.get("node"):
            label += f"  →  {info['node']}"
        if now < self.takeover_until.get(rid, 0.0):
            label += "  ← 接管中"
        label += style["label_suffix"]
        ms.append(self._marker("car", base_id + 7, Marker.TEXT_VIEW_FACING,
                               (0.0, 0.0, 0.18), color, (x, y, 0.75), label))
        return ms

    def _poses(self) -> list:
        ms = []
        for i, (name, (x, y)) in enumerate(sorted(self.poses.items())):
            if name == "door":
                # 门画成门框：两根立柱 + 横梁。用圆点表示"门"太抽象，
                # 现场看不出"箱子搬到门口"是搬到了哪里。
                ms.append(self._marker("scene", 0, Marker.CUBE,
                                       (DOOR_POST, DOOR_POST, DOOR_H), C_DOOR,
                                       (x, y - DOOR_OPEN_W / 2, DOOR_H / 2)))
                ms.append(self._marker("scene", 1, Marker.CUBE,
                                       (DOOR_POST, DOOR_POST, DOOR_H), C_DOOR,
                                       (x, y + DOOR_OPEN_W / 2, DOOR_H / 2)))
                ms.append(self._marker("scene", 2, Marker.CUBE,
                                       (DOOR_POST, DOOR_OPEN_W + DOOR_POST, DOOR_POST),
                                       C_DOOR, (x, y, DOOR_H)))
                ms.append(self._marker("scene", 100, Marker.TEXT_VIEW_FACING,
                                       (0.0, 0.0, 0.24), C_DOOR,
                                       (x, y, DOOR_H + 0.28), "门 (door)"))
                continue
            ms.append(self._marker("poses", i, Marker.CYLINDER,
                                   (0.30, 0.30, 0.03), C_POSE, (x, y, 0.015)))
            ms.append(self._marker("poses", 100 + i, Marker.TEXT_VIEW_FACING,
                                   (0.0, 0.0, 0.16), (0.30, 0.25, 0.65, 1.0),
                                   (x, y, 0.22), name))
        return ms

    def _boxes(self) -> list:
        """画物体（箱子）。状态唯一来源：etos_world 的 /etos/objects。

        早先还有一条"从事件流猜箱子"的管线（detect 出现 / grasp 跟随 / release 落地），
        它与世界状态并存，出现过"两个红箱子""箱子挂在幽灵车上"等问题 —— 已删除。
        """
        ms = []
        for b in world_boxes(self.world_objects):
            # 被拿着的箱子：画在**持有车此刻被画的位置**上（同一个 info["x"/"y"]）。
            # 为什么：箱子位置来自 10Hz 推送、车来自心跳，两股流存在采样相位差；
            # 即使同为 10Hz，某个瞬间也可能差一个 nav 步（实测最大 0.67m），
            # 肉眼就是"车和滑块位置对不上"。既然"held=某车拿着"是权威状态，
            # 那一帧的箱子就应当和那台车重合 —— 这样任何一帧都不会错位。
            if b["held"] and b.get("holder") in self.robots:
                info = self.robots[b["holder"]]
                b["x"] = info.get("x", b["x"])
                b["y"] = info.get("y", b["y"])
            ms.append(self._marker("box", b["id"], Marker.CUBE,
                                   (BOX_SIZE, BOX_SIZE, BOX_SIZE),
                                   b["color"], (b["x"], b["y"], b["z"])))
        # 记住"上次画了几个"：物体数量变少时要按 id 精确回收多出来的标记。
        # RViz 不会因为某帧没发某个 id 就自动清掉它，必须显式 DELETE。
        self._box_prev = getattr(self, "_box_count", 0)
        self._box_count = len(ms)
        return ms

    def publish_markers(self) -> None:
        # 定时器回调必须兜住异常：节点被 SIGINT 关闭时，context 先失效、
        # 定时器可能还会再跳一次，publish 会抛 "context is invalid"。
        # 不接住的话进程带着 Traceback 退出（exit 1），日志里看着像崩了。
        if not rclpy.ok():
            return
        try:
            self._publish_markers()
        except Exception as exc:  # noqa: BLE001
            self.get_logger().debug(f"发布标记失败（多半是正在关闭）: {exc}")

    def _publish_markers(self) -> None:
        arr = MarkerArray()
        # 清场只在第一帧做一次。
        #
        # 以前是**每帧**都发 DELETEALL 再重画全部标记：在 RViz 里表现为
        # 所有标记周期性消失一瞬（10Hz 下肉眼就是"闪"），细长的箭头最明显 ——
        # 失联车的红色朝向箭头看起来就像"一根小红线在闪"。
        # 标记本身用固定 (ns,id)，不需要每帧清场；只需按 id 回收变少的那些。
        if not self._cleared_once:
            clear = Marker()
            clear.action = Marker.DELETEALL
            arr.markers.append(clear)
            self._cleared_once = True

        arr.markers.extend(self._poses())
        arr.markers.extend(self._boxes())
        # 物体数量可能减少（比如物体被搬出场景），把多出来的 id 精确删掉。
        # 用"上一次画了多少个"而不是固定上限：上限常量已随旧管线删除。
        for stale in range(self._box_count, getattr(self, "_box_prev", 0)):
            del_m = Marker()
            del_m.ns = "box"
            del_m.id = stale
            del_m.action = Marker.DELETE
            arr.markers.append(del_m)
        for idx, (rid, info) in enumerate(sorted(self.robots.items())):
            arr.markers.extend(self._car(rid, info, idx * 10))

        # 图例
        arr.markers.append(self._marker(
            "legend", 0, Marker.TEXT_VIEW_FACING, (0.0, 0.0, 0.20),
            (0.25, 0.25, 0.25, 1.0), (0.0, -1.4, 0.3),
            "灰=空闲  绿=执行中  橙=被抢占  红=失联  黄闪=能力不足  方块=物体"))
        self.pub.publish(arr)


def main(args=None) -> None:
    rclpy.init(args=args)
    node = VizNode()
    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, ExternalShutdownException):
        # Ctrl-C 时 rclpy 抛的是 ExternalShutdownException，不是 KeyboardInterrupt。
        # 只捕 KeyboardInterrupt 会让节点带着 Traceback 退出（exit 1），
        # 在 launch 输出里看着像"可视化崩了"，其实只是正常关闭。
        pass
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()


if __name__ == "__main__":
    main()
