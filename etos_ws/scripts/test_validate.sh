#!/bin/bash
# 专项验证 /validate_lease：正常有效、交还后失效、机器人失联后失效（三种 reason）
cd ~/workspace/etos_ws || exit 1
source install/setup.bash
. "$(dirname "$0")/lib_demo.sh"   # cli()/wait_pid

# 统一清理（见 lib_clean.sh 顶部说明）：起栈前先确认环境干净，
# 否则残留进程 / /dev/shm 陈旧段会让"节点起了但互相看不见"。
. "$(dirname "${BASH_SOURCE[0]}")/lib_clean.sh"
clean_env
WS=$HOME/workspace/etos_ws/install

cleanup; sleep 1

ros2 launch etos_bringup m3.launch.py mode:=template > /tmp/vl_launch.log 2>&1 &
sleep 12

echo "=== 服务是否存在 ==="
ros2 service list 2>/dev/null | grep -E "validate_lease" || echo "!! 没有 /validate_lease"

# 1) 申请一张租约
OUT=$(cli ros2 service call /acquire_lease etos_interfaces/srv/AcquireLease \
  "{mission_id: 'vl', node_id: 'n1', robot_id: 'robot_a', ttl_sec: 30.0, token: '$ETOS_TOKEN'}" 2>&1)
LID=$(echo "$OUT" | grep -oE "lease_id='[^']*'" | head -1 | cut -d"'" -f2)
EP=$(echo "$OUT" | grep -oE "epoch=[0-9]+" | head -1 | cut -d= -f2)
echo
echo "=== 1) 刚拿到：期望 valid/ok ==="
echo "   lease_id=$LID  epoch=$EP"
cli ros2 service call /validate_lease etos_interfaces/srv/ValidateLease \
  "{lease_id: '$LID', epoch: $EP, token: '$ETOS_TOKEN'}" 2>&1 | grep -aE "valid|reason|current_epoch" | tr '\n' ' '
echo

# 2) epoch 不对：期望 superseded
WRONG=$((EP + 7))
echo "=== 2) epoch 给错（$WRONG ≠ $EP）：期望 superseded ==="
cli ros2 service call /validate_lease etos_interfaces/srv/ValidateLease \
  "{lease_id: '$LID', epoch: $WRONG, token: '$ETOS_TOKEN'}" 2>&1 | grep -aE "valid|reason" | tr '\n' ' '
echo

# 3) 交还后：期望 unknown
echo "=== 3) 主动交还后：期望 unknown ==="
cli ros2 service call /release_lease etos_interfaces/srv/ReleaseLease "{lease_id: '$LID', token: '$ETOS_TOKEN'}" > /dev/null 2>&1
cli ros2 service call /validate_lease etos_interfaces/srv/ValidateLease \
  "{lease_id: '$LID', epoch: $EP, token: '$ETOS_TOKEN'}" 2>&1 | grep -aE "valid|reason" | tr '\n' ' '
echo

# 4) 机器人失联被撤销：期望 unknown
echo "=== 4) 机器人失联后：期望 unknown ==="
OUT2=$(cli ros2 service call /acquire_lease etos_interfaces/srv/AcquireLease \
  "{mission_id: 'vl2', node_id: 'n1', robot_id: 'robot_b', ttl_sec: 60.0, token: '$ETOS_TOKEN'}" 2>&1)
LID2=$(echo "$OUT2" | grep -oE "lease_id='[^']*'" | head -1 | cut -d"'" -f2)
EP2=$(echo "$OUT2" | grep -oE "epoch=[0-9]+" | head -1 | cut -d= -f2)
echo "   lease_id=$LID2  epoch=$EP2"
cli ros2 service call /validate_lease etos_interfaces/srv/ValidateLease \
  "{lease_id: '$LID2', epoch: $EP2, token: '$ETOS_TOKEN'}" 2>&1 | grep -aE "valid" | tr '\n' ' '
echo "  （先确认有效，再杀 robot_b）"
pkill -f "mock_skills_node.*__ns:=/robot_b" 2>/dev/null
# m3.launch.py 把 heartbeat_timeout_sec 设成 6.0s：必须等超过 6s 才判定失联并撤销租约。
# 原来只 sleep 4 —— 永远等不到撤销，结果一直是 valid=True（期望 unknown）。
sleep 8
cli ros2 service call /validate_lease etos_interfaces/srv/ValidateLease \
  "{lease_id: '$LID2', epoch: $EP2, token: '$ETOS_TOKEN'}" 2>&1 | grep -aE "valid|reason" | tr '\n' ' '
echo

cleanup
