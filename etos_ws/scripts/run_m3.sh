#!/bin/bash
# M3 验收：多机合同网拍卖 + 并行 DAG + 故障重分配
cd ~/workspace/etos_ws || exit 1
source install/setup.bash

# 统一清理（见 lib_clean.sh 顶部说明）：起栈前先确认环境干净，
# 否则残留进程 / /dev/shm 陈旧段会让"节点起了但互相看不见"。
. "$(dirname "${BASH_SOURCE[0]}")/lib_clean.sh"
. "$(dirname "${BASH_SOURCE[0]}")/lib_demo.sh"   # wait_pid
clean_env

WS=$HOME/workspace/etos_ws/install
# 杀掉指定命名空间的机器人。变量拼接避免脚本自身命令行被 pkill 匹配到。

cleanup
sleep 1

ros2 launch etos_bringup m3.launch.py > /tmp/etos_m3.log 2>&1 &
LPID=$!
sleep 14

MISSION=etos_interfaces/action/ExecuteMission
# 事件/租约记录器：判据要读落盘事实，不能用 ros2 topic echo（会缓冲丢事件）
rm -f /tmp/m3_events.jsonl /tmp/m3_leases.jsonl /tmp/m3_poses.jsonl
ros2 run etos_eval eval_node --ros-args \
  -p events_file:=/tmp/m3_events.jsonl -p leases_file:=/tmp/m3_leases.jsonl \
  -p poses_file:=/tmp/m3_poses.jsonl -p objects_file:=/tmp/objects.jsonl > /tmp/m3_eval.log 2>&1 &
sleep 2
timeout -k 5 90 stdbuf -oL ros2 topic echo /etos/events > /tmp/m3_events.log 2>&1 &
timeout -k 5 90 stdbuf -oL ros2 topic echo /etos/lease_events > /tmp/m3_leases.log 2>&1 &

echo "########## 1. 三台机器人上线 ##########"
timeout -k 2 4 ros2 topic echo /etos/heartbeat 2>/dev/null \
    | grep -aE "^robot_id:|^battery:|^sim_pose:" | head -12
echo "--- 租约服务端 ---"
ros2 service list 2>/dev/null | grep -E "acquire_lease|release_lease|query_leases"

echo
echo "########## 2. 并行巡检：3 个点位同时下发 ##########"
cli ros2 action send_goal /etos_scheduler/dispatch_mission $MISSION \
    "{mission_id: m3_patrol, instruction: '巡检实验室', priority: 100}" \
    2>&1 | grep -aE "success:|status:" | tail -3

echo
echo "########## 3. 分配结果（谁中了哪个点）##########"
sleep 1
grep -a '"robot"' /tmp/m3_events.log | head -6
echo "--- 拍卖出价明细 ---"
grep -a "bid_won" /tmp/m3_events.log | head -6

echo
echo "########## 4. 能力约束：只有 a/b 有机械臂，c 没有 ##########"
cli ros2 action send_goal /etos_scheduler/dispatch_mission $MISSION \
    "{mission_id: m3_grasp, instruction: '把红色箱子搬到门口', priority: 100}" \
    2>&1 | grep -aE "success:|status:|report_json" | tail -4

echo
echo "########## 5. 故障注入：巡检进行中干掉 robot_b ##########"
cli ros2 action send_goal /etos_scheduler/dispatch_mission $MISSION \
    "{mission_id: m3_ha, instruction: '巡检实验室', priority: 100}" \
    > /tmp/m3_ha.log 2>&1 &
HA=$!
sleep 3
echo ">>> kill robot_b"
kill_robot robot_b
wait_pid "$HA" 90 || echo "  [FLAKE] 巡检任务的 action 结果 CLI 未返回"
grep -aE "success:|status:|report_json" /tmp/m3_ha.log | tail -4
echo "--- 该任务的节点级事件（看是否有失败后重拍）---"
grep -a "m3_ha" -A3 /tmp/m3_events.log | grep -aE "mission_id: m3_ha|node_id: n2|event_type|robot" | tail -16
echo "--- 租约是否被回收（revoked）---"
python3 - <<'PY'
import json
try:
    rows = [json.loads(l) for l in open("/tmp/m3_leases.jsonl", encoding="utf-8")]
except FileNotFoundError:
    rows = []
revoked = [r for r in rows if r.get("event") == "revoked"]
print(f"  revoked 事件 {len(revoked)} 条")
for r in revoked:
    print(f"  event: revoked  lease={r.get('lease_id')} reason: {r.get('reason')}  robot={r.get('robot_id')}")
PY

echo
echo "########## 6. 租约事件（granted / revoked）##########"
sleep 1
grep -aE "^event:|^robot_id:|^reason:" /tmp/m3_leases.log | head -30

echo
echo "########## 7. 调度器关键日志 ##########"
grep -aE "失联|拍卖|回收|上线" /tmp/etos_m3.log | head -12

kill -INT "$LPID" 2>/dev/null
sleep 3
cleanup
