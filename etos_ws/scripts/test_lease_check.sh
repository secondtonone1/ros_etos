#!/bin/bash
# 证明"动手前复核"真的生效：伪造租约 / 正常租约 / 交还后复用
cd ~/workspace/etos_ws || exit 1
source install/setup.bash
. "$(dirname "$0")/lib_demo.sh"   # cli()/wait_pid

# 统一清理（见 lib_clean.sh 顶部说明）：起栈前先确认环境干净，
# 否则残留进程 / /dev/shm 陈旧段会让"节点起了但互相看不见"。
. "$(dirname "${BASH_SOURCE[0]}")/lib_clean.sh"
clean_env

cleanup; sleep 1
ros2 launch etos_bringup m3.launch.py mode:=template > /tmp/lc_launch.log 2>&1 &
sleep 12

SKILL=etos_interfaces/action/ExecuteSkill

run_goal() {  # $1=lease_id $2=epoch $3=pose $4=标题
    echo "--- $4"
    cli ros2 action send_goal /robot_a/execute_skill $SKILL \
      "{robot_id: robot_a, skill_name: navigate_to, params_json: '{}', lease_id: '$1', epoch: $2, priority: 100, target_pose: '$3'}" 2>&1 \
      | grep -aE "success:|error_code:|error_detail:|status:" | sed 's/^/    /'
}

echo "=== 1) 伪造 lease_id → 期望 ABORTED + lease_invalid ==="
run_goal "bogus|lease|x|99" 900 door "伪造租约"

echo
echo "=== 2) 申请真租约 → 期望 SUCCEEDED ==="
OUT=$(cli ros2 service call /acquire_lease etos_interfaces/srv/AcquireLease \
  "{mission_id: 'lc', node_id: 'n1', robot_id: 'robot_a', ttl_sec: 30.0, token: '$ETOS_TOKEN'}" 2>&1)
LID=$(echo "$OUT" | grep -oE "lease_id='[^']*'" | head -1 | sed "s/lease_id='//;s/'$//")
EP=$(echo "$OUT" | grep -oE "epoch=[0-9]+" | head -1 | cut -d= -f2)
echo "    租约 $LID (epoch=$EP)"
run_goal "$LID" "$EP" table "真租约"

echo
echo "=== 3) 交还后再用同一张 → 期望 ABORTED + lease_invalid: unknown ==="
cli ros2 service call /release_lease etos_interfaces/srv/ReleaseLease "{lease_id: '$LID', token: '$ETOS_TOKEN'}" > /dev/null 2>&1
run_goal "$LID" "$EP" home "交还后复用"

echo
echo "=== 技能节点的拒绝日志 ==="
grep -aE "放弃执行" /tmp/lc_launch.log | sed 's/^/    /'
cleanup
