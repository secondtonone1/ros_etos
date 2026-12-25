#!/bin/bash
# ETOS MVP-0 端到端验收脚本
# 用法（在 VM 上）：bash run_mvp0.sh
cd ~/workspace/etos_ws || exit 1
source install/setup.bash
. "$(dirname "$0")/lib_demo.sh"   # cli()/wait_pid

# 统一清理（见 lib_clean.sh 顶部说明）：起栈前先确认环境干净，
# 否则残留进程 / /dev/shm 陈旧段会让"节点起了但互相看不见"。
. "$(dirname "${BASH_SOURCE[0]}")/lib_clean.sh"
clean_env

WS=$HOME/workspace/etos_ws/install
cleanup
sleep 1

echo "########## 1. 启动系统 ##########"
ros2 launch etos_bringup mvp0.launch.py > /tmp/etos_launch.log 2>&1 &
LPID=$!
sleep 12
echo "--- 节点 ---"
ros2 node list
echo "--- 动作 ---"
ros2 action list

echo
echo "########## 2. 能力注册（调度器将来只依赖这份清单）##########"
timeout -k 2 8 ros2 topic echo /etos/manifest --once 2>/dev/null | head -25

echo
echo "########## 3. 正常任务：自然语言 -> 任务图 -> 执行 ##########"
timeout -k 5 60 stdbuf -oL ros2 topic echo /etos/events > /tmp/etos_events.log 2>&1 &
sleep 2
cli ros2 action send_goal /etos_executor/execute_mission \
    etos_interfaces/action/ExecuteMission \
    "{mission_id: m1, instruction: '找到红色箱子，搬到门口'}" --feedback \
    2>&1 | grep -E "phase:|success:|report_json|status:" | tail -12

echo
echo "########## 4. 事件流（可观测性）##########"
sleep 2
grep -E "^event_type:|^node_id:" /tmp/etos_events.log | head -30

echo
echo "########## 5. 反例：校验器拒绝执行 ##########"
cli ros2 service call /compile_mission etos_interfaces/srv/CompileMission \
    "{mission_id: x1, instruction: '帮我倒杯咖啡'}" 2>&1 | grep -E "success|error_detail" | head -5

echo
echo "########## 6. 反例：语义非法（机器人不知道的点位）##########"
cli ros2 service call /compile_mission etos_interfaces/srv/CompileMission \
    "{mission_id: x2, instruction: '导航到楼顶'}" 2>&1 | grep -E "success|error_detail" | head -5

kill -INT "$LPID" 2>/dev/null
sleep 3
cleanup
echo
echo "########## 7. 节点日志（关键行）##########"
grep -a -E "开始执行|编译成功|编译器就绪|WARN|ERROR" /tmp/etos_launch.log | head -25
