#!/bin/bash
# 物体世界状态的服务级验证（可重复执行，不依赖调度器）。
#
# 验证 5 件事：
#   A) 持续续期 -> 一直持有
#   B) 停止续期 -> 到期掉落（位置=fang最后已知坐标）
#   C) 更大的 epoch 可以接管
#   D) 旧 epoch 释放被拒（防旧持有者复活）
#   E) 当前持有者释放 -> 物体停在落点
cd ~/workspace/etos_ws || exit 1
source /opt/ros/humble/setup.bash
source install/setup.bash

pkill -x world_server 2>/dev/null; sleep 1
ros2 run etos_world world_server > /tmp/ow_world.log 2>&1 &
sleep 4

python3 - <<'PY'
import rclpy, time
from rclpy.node import Node
from etos_interfaces.srv import AcquireObject, ReleaseObject, QueryObject

rclpy.init()
n = Node("object_world_test")
acq = n.create_client(AcquireObject, "/acquire_object")
rel = n.create_client(ReleaseObject, "/release_object")
qry = n.create_client(QueryObject, "/query_object")
for c in (acq, rel, qry):
    c.wait_for_service(timeout_sec=5.0)

fails = []
def call(cli, req):
    f = cli.call_async(req)
    rclpy.spin_until_future_complete(n, f, timeout_sec=5.0)
    return f.result()

def q(tag):
    r = call(qry, QueryObject.Request(object_id="box:red"))
    return r

def chk(name, cond, extra=""):
    print(f"  {'✓' if cond else '✗'} {name} {extra}")
    if not cond:
        fails.append(name)

print("A) TTL=3s 且每 1s 续期 -> 应保持持有")
r = call(acq, AcquireObject.Request(object_id="box:red", robot_id="robot_a",
                                    lease_id="a|m|n|1", epoch=1, ttl_sec=3.0,
                                    pose_name="", x=2.0, y=3.0))
chk("首次申请 granted", r.granted, f"reason={r.reason}")
for _ in range(5):
    time.sleep(1)
    call(acq, AcquireObject.Request(object_id="box:red", robot_id="robot_a",
                                    lease_id="a|m|n|1", epoch=1, ttl_sec=3.0,
                                    pose_name="", x=2.0, y=3.0))
st = q("A")
chk("续期后仍持有", st.held and st.holder_robot == "robot_a")

print("F) robot_a 正持有且未到期时，robot_b 用相同 epoch 申请 -> 应被拒（独占）")
r = call(acq, AcquireObject.Request(object_id="box:red", robot_id="robot_b",
                                    lease_id="b|m|n|9", epoch=1, ttl_sec=30.0,
                                    pose_name="", x=5.0, y=0.0))
chk("未到期的持有权不能被别人抢", (not r.granted) and r.reason == "held_by_other",
    f"reason={r.reason} holder={r.holder_robot}")

print("B) 停止续期 4s -> 应掉落")
time.sleep(4)
st = q("B")
chk("到期掉落", (not st.held) and st.holder_robot == "", f"xyz=({st.x:.1f},{st.y:.1f})")

print("C) robot_b 用更大 epoch 接管")
r = call(acq, AcquireObject.Request(object_id="box:red", robot_id="robot_b",
                                    lease_id="b|m|n|2", epoch=2, ttl_sec=30.0,
                                    pose_name="", x=8.0, y=0.0))
chk("接管 granted", r.granted)
st = q("C")
chk("持有者变为 robot_b", st.holder_robot == "robot_b", f"pose={st.pose_name}")

print("D) robot_a 用旧 epoch 释放 -> 应被拒")
r = call(rel, ReleaseObject.Request(object_id="box:red", robot_id="robot_a", epoch=1))
chk("旧持有者释放被拒", (not r.ok) and r.reason == "not_holder", f"reason={r.reason}")

print("E) robot_b 正常释放 -> 物体停在落点 door")
r = call(rel, ReleaseObject.Request(object_id="box:red", robot_id="robot_b",
                                    epoch=2, pose_name="door", x=8.0, y=0.0))
chk("持有者释放成功", r.ok, f"reason={r.reason}")
st = q("E")
chk("落点记录为 door", (not st.held) and st.pose_name == "door",
    f"pose={st.pose_name} ({st.x:.1f},{st.y:.1f})")

rclpy.shutdown()
print(f"\n结果：{'全部通过' if not fails else '失败 ' + ', '.join(fails)}")
raise SystemExit(1 if fails else 0)
PY
RC=$?
echo "--- 世界服务日志 ---"
grep -aE "持有|掉落|放下" /tmp/ow_world.log | sed 's/.*etos_world\]: /  /' | tail -8
pkill -x world_server 2>/dev/null
exit $RC
