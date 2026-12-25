"""etos_viz 的纯逻辑单测。

三个刻意的选择：
1. **不 import rclpy** —— 可视化掉线不影响系统，它的逻辑也不该因为起不了 ROS 就测不了。
2. **用 unittest.TestCase 写** —— pytest 与 unittest 两种运行器都能收集，换谁来跑都不会 0 tests。
3. **由 pytest 执行**（setup.py 里声明 tests_require）—— unittest 的汇总输出走 stderr，
   会被 colcon 标成 "had stderr output"，看着像报错；pytest 走 stdout 就干净。

被测的三件事：任务点解析、状态着色、事件 -> 状态映射。
"""

import math
import unittest

from etos_viz.viz_node import (
    BOX_COLORS,
    C_IDLE,
    C_INELIGIBLE,
    C_LOST,
    STATE_COLORS,
    WHEEL_QUAT,
    apply_heartbeat,
    apply_lease_event,
    apply_mission_event,
    car_style,
    world_boxes,
    color_for,
    flash_color,
    parse_pose_table,
)


class TestPoseTable(unittest.TestCase):
    def test_normal(self):
        table = parse_pose_table("home:0,0; door:8,0; table:2,3")
        self.assertEqual(
            table, {"home": (0.0, 0.0), "door": (8.0, 0.0), "table": (2.0, 3.0)}
        )

    def test_skips_garbage(self):
        # 坏条目跳过而不是抛异常：一个手滑的配置不该让可视化起不来
        table = parse_pose_table("home:0,0; broken; no_comma:1; ok:1,2")
        self.assertEqual(table, {"home": (0.0, 0.0), "ok": (1.0, 2.0)})

    def test_empty(self):
        self.assertEqual(parse_pose_table(""), {})


class TestColors(unittest.TestCase):
    def test_states_are_distinct(self):
        # 所有状态必须肉眼可分，否则现场看 RViz 认不出"失联/能力不足"
        values = [tuple(v) for v in STATE_COLORS.values()]
        self.assertEqual(len(values), len(set(values)))
        # idle / busy / preempt / lost / ineligible
        self.assertGreaterEqual(len(values), 5)

    def test_unknown_state_falls_back_to_idle(self):
        self.assertEqual(color_for("something_new"), C_IDLE)

    def test_wheel_quaternion_is_90deg_about_x(self):
        # 轮子靠这个旋转才"立起来"：sin(45°)=cos(45°)=√2/2
        s, x, y, w = WHEEL_QUAT
        self.assertEqual((x, y), (0.0, 0.0))
        self.assertAlmostEqual(s, math.sin(math.pi / 4), places=9)
        self.assertAlmostEqual(w, math.cos(math.pi / 4), places=9)
        self.assertAlmostEqual(s * s + w * w, 1.0, places=9)   # 单位四元数


class TestMissionEvents(unittest.TestCase):
    def test_transitions(self):
        info = {"state": "idle", "node": ""}
        self.assertTrue(apply_mission_event(info, "started", "n3"))
        self.assertEqual((info["state"], info["node"]), ("busy", "n3"))

        self.assertTrue(apply_mission_event(info, "succeeded"))
        self.assertEqual((info["state"], info["node"]), ("idle", ""))

        self.assertTrue(apply_mission_event(info, "mission_preempted"))
        self.assertEqual(info["state"], "preempt")

    def test_unknown_event_is_ignored(self):
        info = {"state": "busy", "node": "n1"}
        self.assertFalse(apply_mission_event(info, "queued"))
        self.assertEqual(info["state"], "busy")   # 不该被无关事件改状态


class TestLeaseEvents(unittest.TestCase):
    def test_revoked_turns_red(self):
        info = {"state": "busy", "node": "n2"}
        self.assertTrue(apply_lease_event(info, "revoked"))
        self.assertEqual(info["state"], "lost")
        self.assertEqual(info["node"], "")
        self.assertEqual(color_for(info["state"]), C_LOST)

    def test_granted_does_not_revive_lost_robot(self):
        # 失联的车必须先收到心跳才会重新上线，不能靠一纸租约"复活"
        info = {"state": "lost", "node": ""}
        apply_lease_event(info, "granted")
        self.assertEqual(info["state"], "lost")


class TestHeartbeat(unittest.TestCase):
    def test_revives_lost_robot(self):
        info = {"state": "lost", "node": ""}
        apply_heartbeat(info, "1.5,2.5", 0.42, True)
        self.assertEqual(info["state"], "idle")
        self.assertEqual((info["x"], info["y"]), (1.5, 2.5))
        self.assertAlmostEqual(info["battery"], 0.42)
        self.assertTrue(info["alive"])

    def test_bad_pose_keeps_position(self):
        info = {"state": "busy", "x": 3.0, "y": 4.0}
        apply_heartbeat(info, "not,a,pose", 0.5, True)
        # 保留上一帧位置，不跳回原点
        self.assertEqual((info["x"], info["y"]), (3.0, 4.0))
        self.assertAlmostEqual(info["battery"], 0.5)


class TestIneligibleFlash(unittest.TestCase):
    """没有抓手的车去竞标被排除时，要闪黄 —— 否则现场看不出"它为什么不动"。"""

    def test_bid_skipped_marks_robot_ineligible(self):
        info = {"state": "idle", "node": ""}
        self.assertTrue(apply_mission_event(info, "bid_skipped", "n3"))
        self.assertEqual(info["state"], "ineligible")
        self.assertEqual(info["node"], "n3")

    def test_color_is_yellow_when_ineligible(self):
        self.assertEqual(color_for("ineligible"), C_INELIGIBLE)
        # 黄色必须和"失联红""执行中绿"明显不同
        self.assertNotEqual(C_INELIGIBLE, C_LOST)
        self.assertNotEqual(C_INELIGIBLE[:3], (0.15, 0.75, 0.35))

    def test_flash_alternates_within_window(self):
        """闪烁窗口内黄/灰交替；窗口外恢复正常着色。"""
        colors = {flash_color(0.00, 1.8, "ineligible")[:3],
                  flash_color(0.30, 1.8, "ineligible")[:3]}
        self.assertEqual(len(colors), 2, "必须在两种颜色之间交替才叫闪")
        self.assertIn(C_INELIGIBLE[:3], colors)

    def test_flash_expires(self):
        # 窗口结束后不再闪，回到空闲色（否则标签会一直挂着"能力不足"）
        self.assertEqual(flash_color(5.0, 1.8, "ineligible"), color_for("ineligible"))
        # 非 ineligible 状态不受闪烁逻辑影响
        self.assertEqual(flash_color(0.3, 1.8, "busy"), color_for("busy"))

    def test_other_states_are_not_affected(self):
        info = {"state": "busy", "node": "n1"}
        apply_mission_event(info, "succeeded")
        self.assertEqual(info["state"], "idle")


class TestLostCarStyle(unittest.TestCase):
    """失联车画成半透明幽灵、不画箭头 —— 否则会和接管的活车重叠成\"绿色没了\"。"""

    def test_lost_is_translucent_and_hides_arrow(self):
        st = car_style("lost")
        self.assertLess(st["color"][3], 0.5, "失联车必须半透明，不能盖住活车")
        self.assertFalse(st["draw_arrow"], "失联车不要再画细箭头（会被当成红线）")
        self.assertFalse(st["draw_wheels"])
        self.assertIn("失联", st["label_suffix"])

    def test_alive_cars_keep_arrow_and_wheels(self):
        for state in ("idle", "busy", "ineligible", "preempt"):
            st = car_style(state)
            self.assertTrue(st["draw_arrow"], state)
            self.assertTrue(st["draw_wheels"], state)
            self.assertEqual(st["label_suffix"], "")

    def test_lost_color_does_not_hide_active_green(self):
        """失联车透明度足够低，活车的绿才能透出来。"""
        self.assertGreaterEqual(1.0 - car_style("lost")["color"][3], 0.6)


    def test_lost_is_sticky(self):
        """失联后补发的 failed/stop_wait 不能让车"复活"，只有心跳可以。"""
        info = {"state": "busy", "node": "n1"}
        apply_lease_event(info, "revoked")
        self.assertEqual(info["state"], "lost")
        # 调度器在撤销之后还会补发任务事件
        for ev in ("failed", "succeeded", "started", "mission_succeeded"):
            apply_mission_event(info, ev, "n1")
            self.assertEqual(info["state"], "lost", f"{ev} 不该复活失联车")
        # 心跳恢复才回到空闲
        apply_heartbeat(info, "1.0,2.0", 0.8, True)
        self.assertEqual(info["state"], "idle")


class TestWorldDrivenBoxes(unittest.TestCase):
    """箱子位置由世界服务决定（谁拿着/掉在哪），而不是从事件里猜。"""

    def test_held_box_rides_on_the_car(self):
        from etos_viz.viz_node import CAR_BOX_Z
        boxes = world_boxes({"box:red": {"held": True, "holder": "robot_b",
                                            "x": 4.0, "y": 1.0, "color": "red"}})
        self.assertEqual(len(boxes), 1)
        self.assertAlmostEqual(boxes[0]["z"], CAR_BOX_Z)
        self.assertEqual((boxes[0]["x"], boxes[0]["y"]), (4.0, 1.0))

    def test_dropped_box_lies_on_the_ground(self):
        from etos_viz.viz_node import BOX_Z
        boxes = world_boxes({"box:red": {"held": False, "holder": "",
                                            "x": 6.0, "y": 0.8, "color": "red"}})
        self.assertAlmostEqual(boxes[0]["z"], BOX_Z)

    def test_color_comes_from_object_id(self):
        boxes = world_boxes({"box:blue": {"held": False, "x": 0.0, "y": 0.0}})
        from etos_viz.viz_node import BOX_COLORS
        self.assertEqual(boxes[0]["color"], BOX_COLORS["blue"])

    def test_multiple_objects_get_distinct_ids(self):
        boxes = world_boxes({"box:red": {"x": 1.0, "y": 1.0},
                            "box:blue": {"x": 2.0, "y": 2.0}})
        self.assertEqual([b["id"] for b in boxes], [0, 1])


if __name__ == "__main__":
    unittest.main()
