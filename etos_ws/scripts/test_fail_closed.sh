#!/bin/bash
# 验证 fail-closed：租约服务不可达时，技能必须拒绝执行而不是放行。
cd ~/workspace/etos_ws || exit 1
source install/setup.bash
. "$(dirname "$0")/lib_demo.sh"   # cli()/wait_pid

# 统一清理（见 lib_clean.sh 顶部说明）：起栈前先确认环境干净，
# 否则残留进程 / /dev/shm 陈旧段会让"节点起了但互相看不见"。
. "$(dirname "${BASH_SOURCE[0]}")/lib_clean.sh"
clean_env

cleanup; sleep 1

echo "=== 1) 正常情况：租约服务在，真租约可执行 ==="
ros2 launch etos_bringup mvp0.launch.py > /tmp/fc_launch.log 2>&1 &
sleep 12
OUT=$(cli ros2 service call /acquire_lease etos_interfaces/srv/AcquireLease \
  "{mission_id: 'fc', node_id: 'n1', robot_id: 'robot_a', ttl_sec: 60.0, token: '$ETOS_TOKEN'}" 2>&1)
LID=$(echo "$OUT" | grep -oE "lease_id='[^']*'" | head -1 | sed "s/lease_id='//;s/'$//")
EP=$(echo "$OUT" | grep -oE "epoch=[0-9]+" | head -1 | cut -d= -f2)
echo "  租约 $LID epoch=$EP"
cli ros2 action send_goal /mock_skills/execute_skill etos_interfaces/action/ExecuteSkill \
  "{robot_id: robot_a, skill_name: speak, params_json: '{\"text\":\"ok\"}', lease_id: '$LID', epoch: $EP, priority: 100, target_pose: ''}" \
  2>&1 | grep -aE "success:|error_code:|status:" | sed 's/^/    /'

echo
echo "=== 2) 杀掉租约服务，再用同一张租约执行（期望 ABORTED + lease_service_unreachable）==="
pkill -x lease_server 2>/dev/null
sleep 3
cli ros2 action send_goal /mock_skills/execute_skill etos_interfaces/action/ExecuteSkill \
  "{robot_id: robot_a, skill_name: speak, params_json: '{\"text\":\"ok\"}', lease_id: '$LID', epoch: $EP, priority: 100, target_pose: ''}" \
  2>&1 | grep -aE "success:|error_code:|error_detail:|status:" | sed 's/^/    /'

echo
echo "=== 技能节点日志 ==="
grep -aE "复核服务不可达|fail-closed|放弃执行" /tmp/fc_launch.log | tail -4 | sed 's/^/    /'

cleanup
