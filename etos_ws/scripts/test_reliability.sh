#!/bin/bash
# 可靠性专项验证：取消透传 / 幂等去重 / 续租 / 排队事件
cd ~/workspace/etos_ws || exit 1
source install/setup.bash
. "$(dirname "$0")/lib_demo.sh"   # cli()/wait_pid

# 统一清理（见 lib_clean.sh 顶部说明）：起栈前先确认环境干净，
# 否则残留进程 / /dev/shm 陈旧段会让"节点起了但互相看不见"。
. "$(dirname "${BASH_SOURCE[0]}")/lib_clean.sh"
clean_env

cleanup; sleep 1
rm -f /tmp/rel_events.jsonl /tmp/rel_leases.jsonl /tmp/rel_poses.jsonl

ros2 launch etos_bringup m3.launch.py mode:=template > /tmp/rel_launch.log 2>&1 &
sleep 12
ros2 run etos_eval eval_node --ros-args \
    -p events_file:=/tmp/rel_events.jsonl -p leases_file:=/tmp/rel_leases.jsonl \
    -p poses_file:=/tmp/rel_poses.jsonl -p objects_file:=/tmp/objects.jsonl > /tmp/rel_eval.log 2>&1 &
sleep 2

SKILL=etos_interfaces/action/ExecuteSkill
acquire() {  # $1=node_id
    cli ros2 service call /acquire_lease etos_interfaces/srv/AcquireLease \
      "{mission_id: 'rel', node_id: '$1', robot_id: 'robot_a', ttl_sec: 60.0, token: '$ETOS_TOKEN'}" 2>&1
}
lid() { echo "$1" | grep -oE "lease_id='[^']*'" | head -1 | sed "s/lease_id='//;s/'$//"; }
ep()  { echo "$1" | grep -oE "epoch=[0-9]+" | head -1 | cut -d= -f2; }

echo "=========== 1) 取消透传（用真 Action cancel）==========="
python3 scripts/cancel_probe.py 2>&1 | sed 's/^/  /'
echo "  技能节点日志："
grep -aE "收到取消|已下发底层停止|canceled during" /tmp/rel_launch.log | tail -3 | sed 's/^/    /'

echo
echo "=========== 2) 幂等：同一张租约连发两次 ==========="
OUT=$(acquire id)
L=$(lid "$OUT"); E=$(ep "$OUT")
echo "  租约 $L epoch=$E"
for i in 1 2; do
  echo "  --- 第 $i 次"
  cli ros2 action send_goal /robot_a/execute_skill $SKILL \
    "{robot_id: robot_a, skill_name: speak, params_json: '{\"text\":\"hi\"}', lease_id: '$L', epoch: $E, priority: 100, target_pose: ''}" \
    2>&1 | grep -aE "success:|status:" | sed 's/^/      /'
done
echo "  幂等日志："
grep -a "重复调用同一张租约" /tmp/rel_launch.log | tail -2 | sed 's/^/    /'

echo
echo "=========== 3) 续租：expire_at 应变大 ==========="
OUT=$(cli ros2 service call /acquire_lease etos_interfaces/srv/AcquireLease \
  "{mission_id: 'rel', node_id: 'rn', robot_id: 'robot_a', ttl_sec: 5.0, token: '$ETOS_TOKEN'}" 2>&1)
L=$(lid "$OUT"); E=$(ep "$OUT")
B=$(echo "$OUT" | grep -oE "expire_at=[0-9.]+" | cut -d= -f2)
echo "  租约 $L epoch=$E TTL=5s  expire_at=$B"
cli ros2 service call /renew_lease etos_interfaces/srv/RenewLease \
  "{lease_id: '$L', epoch: $E, ttl_sec: 60.0, token: '$ETOS_TOKEN'}" 2>&1 \
  | grep -aE "ok=|expire_at=" | tr '\n' ' '
echo
echo "  用错 epoch 续租（应被拒 superseded）："
cli ros2 service call /renew_lease etos_interfaces/srv/RenewLease \
  "{lease_id: '$L', epoch: 9999, ttl_sec: 60.0, token: '$ETOS_TOKEN'}" 2>&1 \
  | grep -aE "ok=|reason=" | tr '\n' ' '
echo

echo
echo "=========== 4) 排队事件 ==========="
python3 - <<'PY'
import json
n = 0
waits = []
for line in open('/tmp/rel_events.jsonl', encoding='utf-8'):
    try:
        d = json.loads(line)
    except Exception:
        continue
    if d.get('event_type') == 'queued':
        n += 1
        try:
            waits.append(float(json.loads(d.get('detail_json') or '{}').get('waited_ms', 0)))
        except Exception:
            pass
print(f"  queued 事件 {n} 条，最长等待 {max(waits) if waits else 0:.0f} ms")
PY

cleanup
