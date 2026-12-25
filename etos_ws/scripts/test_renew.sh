#!/bin/bash
# 硬验证"按 TTL/3 自适应续租"：
#   单个技能执行 8.8 秒，而租约 TTL 只有 6 秒 —— 不续租必然过期。
#   执行中途查两次 /query_leases，看 expire_at 是否被往后推。
cd ~/workspace/etos_ws || exit 1
source install/setup.bash

# 统一清理（见 lib_clean.sh 顶部说明）：起栈前先确认环境干净，
# 否则残留进程 / /dev/shm 陈旧段会让"节点起了但互相看不见"。
. "$(dirname "${BASH_SOURCE[0]}")/lib_clean.sh"
. "$(dirname "${BASH_SOURCE[0]}")/lib_demo.sh"   # wait_pid
clean_env

cleanup; sleep 1
rm -f /tmp/rn_leases.jsonl /tmp/rn_events.jsonl /tmp/rn_poses.jsonl

echo "启动（技能 nav_step_ms=800 → 单段导航 8.8s；executor TTL=6s）"
ros2 run etos_lease lease_server > /tmp/rn_lease.log 2>&1 &
ros2 run etos_skill mock_skills_node --ros-args \
    -p robot_id:=robot_a -p nav_step_ms:=800 > /tmp/rn_skill.log 2>&1 &
ros2 run etos_compiler compiler_node --ros-args -p mode:=template > /tmp/rn_comp.log 2>&1 &
ros2 run etos_executor executor_node --ros-args -p lease_ttl_sec:=6.0 > /tmp/rn_exec.log 2>&1 &
ros2 run etos_eval eval_node --ros-args \
    -p events_file:=/tmp/rn_events.jsonl -p leases_file:=/tmp/rn_leases.jsonl \
    -p poses_file:=/tmp/rn_poses.jsonl -p objects_file:=/tmp/objects.jsonl > /tmp/rn_eval.log 2>&1 &
sleep 8

peek() {  # 输出当前租约的 expire_at
    cli ros2 service call /query_leases etos_interfaces/srv/QueryLeases "{}" 2>&1 \
      | grep -oE "expire_at=\[[0-9., ]*\]" | head -1
}

echo
echo "=== 下发单节点长任务（去门口，约 8.8s）==="
timeout -k 5 120 ros2 action send_goal /etos_executor/execute_mission \
    etos_interfaces/action/ExecuteMission \
    "{mission_id: 'rn', instruction: '去门口'}" > /tmp/rn_goal.log 2>&1 &
GPID=$!
sleep 2.5
A=$(peek); echo "  t=2.5s  $A"
sleep 3
B=$(peek); echo "  t=5.5s  $B"
wait_pid "$GPID" 150  # 同上：CLI 偶发不返回，不阻塞用例
grep -aE "success:|status:" /tmp/rn_goal.log | tail -2 | sed 's/^/  /'

echo
echo "=== 租约事件（不应出现 expired）==="
python3 - <<'PY'
import json, collections
c = collections.Counter()
first_seen = {}
for line in open('/tmp/rn_leases.jsonl', encoding='utf-8'):
    try:
        d = json.loads(line)
    except Exception:
        continue
    c[d.get('event')] += 1
print('  事件统计:', dict(c))
print('  判定:', '✓ 无过期事件' if c.get('expired', 0) == 0 else '✗ 出现过期')
PY
echo
echo "=== 技能侧复核失败（应为 0）==="
grep -ac "放弃执行：租约已失效" /tmp/rn_skill.log 2>/dev/null || echo 0

cleanup
