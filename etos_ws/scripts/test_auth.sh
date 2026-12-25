#!/bin/bash
# 鉴权（共享令牌）验收：
#   1) 服务端配了令牌时 —— 不带令牌 / 带错令牌 一律拒绝（unauthorized）
#   2) 带对令牌 —— 正常放行
#   3) 租约、续租、复核、释放、物体申请/释放 **六个入口**都要挡住
#
# 为什么要单独验：鉴权最容易"看起来生效其实漏了某个入口"——
# 少保护一个服务，就等于没保护。
cd ~/workspace/etos_ws || exit 1
source /opt/ros/humble/setup.bash
source install/setup.bash

TOKEN="s3cret-token-test"
# 隔离：先清一遍环境（残留的无令牌服务端会让"无令牌应被拒"用例假通过/假失败）
. "$(dirname "${BASH_SOURCE[0]}")/lib_clean.sh"
clean_env
for n in lease_server world_server; do pkill -9 -x "$n" 2>/dev/null; done
sleep 1
ros2 run etos_lease lease_server --ros-args -p auth_token:="$TOKEN" > /tmp/auth_lease.log 2>&1 &
ros2 run etos_world world_server --ros-args -p auth_token:="$TOKEN" > /tmp/auth_world.log 2>&1 &
sleep 5

echo "=== 服务端是否报告鉴权已启用 ==="
grep -aE "鉴权" /tmp/auth_lease.log /tmp/auth_world.log | sed 's/^/  /' | head -4

python3 - "$TOKEN" <<'PY'
import sys, time
import rclpy
from rclpy.node import Node
from etos_interfaces.msg import RobotStatus
from etos_interfaces.srv import (AcquireLease, ReleaseLease, RenewLease,
                                 ValidateLease, AcquireObject, ReleaseObject)

GOOD = sys.argv[1]
rclpy.init()
n = Node("auth_test")
# 先给 robot_x 发心跳：租约服务端只给"活着的车"发租约（robot_not_alive 是设计如此）。
# 早先漏了这一步，导致"令牌正确"那三条被误判为鉴权失败（实测踩过）。
hb = n.create_publisher(RobotStatus, "/etos/heartbeat", 10)
msg = RobotStatus()
msg.robot_id = "robot_x"
msg.sim_pose = "1.0,1.0"
msg.battery = 0.9
msg.alive = True
msg.skills = ["navigate_to", "grasp", "release", "detect"]
# 心跳要发够久：负载下 DDS 发现可能慢，只发 1 秒的话服务端可能还没认到这台车，
# 于是"令牌正确"那条会拿到 robot_not_alive（实测在回归里偶发）。
for _ in range(120):          # ≈ 3 秒 @ 40Hz
    hb.publish(msg)
    rclpy.spin_once(n, timeout_sec=0.025)
time.sleep(0.5)
cli = {}
for name, typ in (("acquire", AcquireLease), ("release", ReleaseLease),
                  ("renew", RenewLease), ("validate", ValidateLease),
                  ("obj_acq", AcquireObject), ("obj_rel", ReleaseObject)):
    c = n.create_client(typ, "/" + {"acquire": "acquire_lease",
                                    "release": "release_lease",
                                    "renew": "renew_lease",
                                    "validate": "validate_lease",
                                    "obj_acq": "acquire_object",
                                    "obj_rel": "release_object"}[name])
    c.wait_for_service(timeout_sec=5.0)
    cli[name] = c

fails = []
def call(key, req):
    f = cli[key].call_async(req)
    rclpy.spin_until_future_complete(n, f, timeout_sec=5.0)
    return f.result()

def chk(tag, cond, extra=""):
    print(f"  {'✓' if cond else '✗'} {tag} {extra}")
    if not cond:
        fails.append(tag)

# ---- 1) 租约申请：无令牌 / 错令牌 / 对令牌
r = call("acquire", AcquireLease.Request(mission_id="m", node_id="n1",
                                         robot_id="robot_x", ttl_sec=30.0, token=""))
chk("acquire_lease 不带令牌 -> 拒绝", (not r.granted) and r.reason == "unauthorized",
    f"reason={r.reason}")
r = call("acquire", AcquireLease.Request(mission_id="m", node_id="n1",
                                         robot_id="robot_x", ttl_sec=30.0,
                                         token="wrong-token"))
chk("acquire_lease 令牌错误 -> 拒绝", (not r.granted) and r.reason == "unauthorized",
    f"reason={r.reason}")
# 心跳可能还没被服务端认到：重试几次并补发心跳，避免把"发现延迟"误报成鉴权失败
r = None
for _ in range(5):
    r = call("acquire", AcquireLease.Request(mission_id="m", node_id="n1",
                                             robot_id="robot_x", ttl_sec=30.0, token=GOOD))
    if r.granted:
        break
    for _ in range(20):
        hb.publish(msg)
        rclpy.spin_once(n, timeout_sec=0.025)
    time.sleep(0.5)
chk("acquire_lease 令牌正确 -> 放行", r.granted, f"reason={r.reason} lease={r.lease_id}")
lease, epoch = r.lease_id, r.epoch

# ---- 2) 续租 / 复核 / 释放
r = call("renew", RenewLease.Request(lease_id=lease, epoch=epoch, ttl_sec=30.0, token=""))
chk("renew_lease 不带令牌 -> 拒绝", (not r.ok) and r.reason == "unauthorized", f"reason={r.reason}")
r = call("renew", RenewLease.Request(lease_id=lease, epoch=epoch, ttl_sec=30.0, token=GOOD))
chk("renew_lease 令牌正确 -> 放行", r.ok, f"reason={r.reason}")

r = call("validate", ValidateLease.Request(lease_id=lease, epoch=epoch, token=""))
chk("validate_lease 不带令牌 -> 拒绝", (not r.valid) and r.reason == "unauthorized", f"reason={r.reason}")
r = call("validate", ValidateLease.Request(lease_id=lease, epoch=epoch, token=GOOD))
chk("validate_lease 令牌正确 -> 放行", r.valid, f"reason={r.reason}")

# ---- 3) 物体申请 / 释放
r = call("obj_acq", AcquireObject.Request(object_id="box:red", robot_id="robot_x",
                                          lease_id=lease, epoch=epoch, ttl_sec=30.0,
                                          pose_name="", x=2.0, y=3.0, token=""))
chk("acquire_object 不带令牌 -> 拒绝", (not r.granted) and r.reason == "unauthorized",
    f"reason={r.reason}")
r = call("obj_acq", AcquireObject.Request(object_id="box:red", robot_id="robot_x",
                                          lease_id=lease, epoch=epoch, ttl_sec=30.0,
                                          pose_name="", x=2.0, y=3.0, token=GOOD))
chk("acquire_object 令牌正确 -> 放行", r.granted, f"reason={r.reason}")
r = call("obj_rel", ReleaseObject.Request(object_id="box:red", robot_id="robot_x",
                                          epoch=epoch, pose_name="table", x=2.0, y=3.0,
                                          token=""))
chk("release_object 不带令牌 -> 拒绝", (not r.ok) and r.reason == "unauthorized",
    f"reason={r.reason}")
r = call("obj_rel", ReleaseObject.Request(object_id="box:red", robot_id="robot_x",
                                          epoch=epoch, pose_name="table", x=2.0, y=3.0,
                                          token=GOOD))
chk("release_object 令牌正确 -> 放行", r.ok, f"reason={r.reason}")

r = call("release", ReleaseLease.Request(lease_id=lease, token=""))
chk("release_lease 不带令牌 -> 拒绝", (not r.ok) and r.reason == "unauthorized",
    f"reason={r.reason}")

rclpy.shutdown()
print(f"\n结果：{'全部通过' if not fails else '失败 ' + ', '.join(fails)}")
raise SystemExit(1 if fails else 0)
PY
RC=$?
pkill -9 -x lease_server 2>/dev/null; pkill -9 -x world_server 2>/dev/null
echo "--- 拒绝日志（服务端应有告警）---"
grep -aE "拒绝未授权" /tmp/auth_lease.log /tmp/auth_world.log | sed 's/^/  /' | head -4
exit $RC
