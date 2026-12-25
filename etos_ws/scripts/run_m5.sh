#!/bin/bash
# M5 验收：录事件流 -> 自动出指标报告
cd ~/workspace/etos_ws || exit 1
source install/setup.bash

# 统一清理（见 lib_clean.sh 顶部说明）：起栈前先确认环境干净，
# 否则残留进程 / /dev/shm 陈旧段会让"节点起了但互相看不见"。
. "$(dirname "${BASH_SOURCE[0]}")/lib_clean.sh"
. "$(dirname "${BASH_SOURCE[0]}")/lib_demo.sh"   # 用它的 wait_pid（超时保护）
clean_env

WS=$HOME/workspace/etos_ws/install

cleanup
sleep 1
rm -f /tmp/e5.jsonl /tmp/l5.jsonl /tmp/o5.jsonl

ros2 launch etos_bringup m3.launch.py > /tmp/etos_m5.log 2>&1 &
LPID=$!
sleep 14

ros2 run etos_eval eval_node --ros-args \
    -p events_file:=/tmp/e5.jsonl -p leases_file:=/tmp/l5.jsonl \
  -p objects_file:=/tmp/o5.jsonl \
    > /tmp/etos_eval.log 2>&1 &
EPID=$!
sleep 3

MISSION=etos_interfaces/action/ExecuteMission
send() {
    cli ros2 action send_goal /etos_scheduler/dispatch_mission $MISSION \
        "{mission_id: $1, instruction: '$2'}" 2>&1 | grep -aE "success:|status:" | tail -2
}

echo "########## 跑一轮：巡检 / 抓取 / 抓取 ##########"
echo "--- m5_patrol ---"; send m5_patrol "巡检实验室"
echo "--- m5_grasp ---";  send m5_grasp  "把红色箱子搬到门口"
echo "--- m5_again ---";  send m5_again  "把红色箱子放到桌上"

echo
echo "########## 故障注入：执行中干掉 robot_b ##########"
cli ros2 action send_goal /etos_scheduler/dispatch_mission $MISSION \
    "{mission_id: m5_ha, instruction: '巡检实验室'}" > /tmp/m5_ha.log 2>&1 &
HA=$!
sleep 3
echo ">>> kill robot_b"
kill_robot robot_b
# 不要裸 wait：万一 CLI 没收到 action 结果（实测偶发），裸 wait 会一直挂住，
# 整个用例超时被杀、报告也出不来。给个上限，超时就用事件流继续。
wait_pid "$HA" 60 || echo "  [FLAKE] 故障注入任务的 action 结果 CLI 未返回"
grep -aE "success:|status:" /tmp/m5_ha.log | tail -2

sleep 2
kill -INT "$EPID" 2>/dev/null
kill -INT "$LPID" 2>/dev/null
sleep 3
cleanup

echo
echo "########## 事件落盘情况 ##########"
wc -l /tmp/e5.jsonl /tmp/l5.jsonl

echo
echo "########## 自动生成的报告 ##########"
python3 -m etos_eval.cli --events /tmp/e5.jsonl --leases /tmp/l5.jsonl \
    --out /tmp/etos_report.md --title "ETOS 多机验收报告" 2>&1
echo
cat /tmp/etos_report.md
