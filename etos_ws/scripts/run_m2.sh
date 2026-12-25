#!/bin/bash
# M2 验收：资源锁 + 优先级抢占
cd ~/workspace/etos_ws || exit 1
source install/setup.bash

# 统一清理（见 lib_clean.sh 顶部说明）：起栈前先确认环境干净，
# 否则残留进程 / /dev/shm 陈旧段会让"节点起了但互相看不见"。
. "$(dirname "${BASH_SOURCE[0]}")/lib_clean.sh"
. "$(dirname "${BASH_SOURCE[0]}")/lib_demo.sh"   # wait_pid
clean_env

WS=$HOME/workspace/etos_ws/install
cleanup
sleep 1
rm -f /tmp/m2_events.jsonl /tmp/m2_leases.jsonl /tmp/m2_poses.jsonl

ros2 launch etos_bringup mvp0.launch.py > /tmp/etos_launch.log 2>&1 &
LPID=$!
sleep 12
# 用记录器落盘（而不是 topic echo）：后面要拿它算真实的排队时长
ros2 run etos_eval eval_node --ros-args \
    -p events_file:=/tmp/m2_events.jsonl -p leases_file:=/tmp/m2_leases.jsonl \
    -p poses_file:=/tmp/m2_poses.jsonl -p objects_file:=/tmp/objects.jsonl > /tmp/m2_eval.log 2>&1 &
EPID=$!
sleep 2
timeout -k 5 60 stdbuf -oL ros2 topic echo /etos/events > /tmp/etos_events.log 2>&1 &

SKILL=etos_interfaces/action/ExecuteSkill
MISSION=etos_interfaces/action/ExecuteMission

# 租约必须向服务端申请（复核默认 fail-closed，手写的假 lease_id 会被拒）。
# 注意两次申请要在同一台车、不同节点上，才能构造"抢同一份底盘资源"的竞争。
acquire() {  # $1=node_id
    cli ros2 service call /acquire_lease etos_interfaces/srv/AcquireLease \
      "{mission_id: 'm2', node_id: '$1', robot_id: 'robot_a', ttl_sec: 60.0, token: '$ETOS_TOKEN'}" 2>&1
}
lid() { echo "$1" | grep -oE "lease_id='[^']*'" | head -1 | sed "s/lease_id='//;s/'$//"; }
lep() { echo "$1" | grep -oE "epoch=[0-9]+" | head -1 | cut -d= -f2; }

echo "########## A. 资源锁：导航占着底盘，抓取必须排队 ##########"
NAV_LEASE=$(acquire nav_a); L1=$(lid "$NAV_LEASE"); E1=$(lep "$NAV_LEASE")
GRASP_LEASE=$(acquire grasp_a); L2=$(lid "$GRASP_LEASE"); E2=$(lep "$GRASP_LEASE")
echo "  导航租约 $L1 epoch=$E1 ；抓取租约 $L2 epoch=$E2"
cli ros2 action send_goal /mock_skills/execute_skill $SKILL \
  "{robot_id: robot_a, skill_name: navigate_to, params_json: '{\"pose_id\": \"door\", \"speed\": 0.2, \"steps\": 400}', lease_id: '$L1', epoch: $E1, priority: 10}" \
> /tmp/m2_nav.log 2>&1 &
NAV=$!
# 等导航真正 started 再发抓取（最多 6s）。
# 原来固定 sleep 0.4：`cli ros2 action send_goal` 这个 CLI 自己启动要 1.5~5s（负载高时更慢），
# 抓取请求偶尔晚于 2.5s 的导航窗口才到达 → 底盘已经不占用了，排队 0 次（实测回归偶发失败：
# "等待最久的技能：navigate_to" 而不是 grasp）。改成等事件：确定性进入争用窗口。
for _ in $(seq 1 60); do
    grep -aq "event_type: started" /tmp/etos_events.log 2>/dev/null && break
    sleep 0.1
done
cli ros2 action send_goal /mock_skills/execute_skill $SKILL \
  "{robot_id: robot_a, skill_name: grasp, params_json: '{\"object\": \"box\"}', lease_id: '$L2', epoch: $E2, priority: 50}" \
  > /tmp/m2_grasp.log 2>&1 &
GRASP=$!

echo "--- 资源快照（轮询直到看见等待，最多 4s）---"
# 原来只取一次快照（+0.15s）：`ros2 topic echo` 自己要启动 1s 左右，
# 取到时 grasp 可能还没进 waiting → 看起来"没有排队"（实测偶发 0 排队）。
# 改成轮询：取到 waiting 非空的那一帧就停，并把最后一次快照打出来。
for _ in $(seq 1 48); do
    # 必须带 -k：ros2 CLI 有时不理会 SIGTERM，光有 timeout 4 会让整条命令**一直等**，
    # 脚本挂死 → 回归用例 520s 超时（exit143），残留的 echo 进程还会干扰下一个用例。
    SNAP=$(timeout -k 2 4 ros2 topic echo /etos/locks --once 2>/dev/null | head -25)
    printf '%s\n' "$SNAP" | head -25
    printf '%s\n' "$SNAP" | grep -qE "waiting" && printf '%s\n' "$SNAP" | grep -A3 "waiting" | grep -qE "chassis|arm|grasp" && break
    sleep 0.25
done

# 不裸 wait：ros2 CLI 偶发收不到 action 结果（实测挂死），超时就改用事件流。
wait_pid "$NAV" 40 || echo "  [FLAKE] nav 的 action 结果 CLI 未返回"
wait_pid "$GRASP" 40 || echo "  [FLAKE] grasp 的 action 结果 CLI 未返回"
echo "--- 导航结果 ---"
grep -aE "status:|success:" /tmp/m2_nav.log | tail -2
echo "--- 抓取结果（应成功，但排队等了约 1.6s）---"
grep -aE "status:|success:" /tmp/m2_grasp.log | tail -2

echo
echo "########## B. 抢占：低优先级巡检中，高优先级任务插队 ##########"
cli ros2 action send_goal /etos_executor/execute_mission $MISSION \
  "{mission_id: m_low, instruction: '巡检实验室', priority: 10}" \
  > /tmp/m2_low.log 2>&1 &
LOW=$!
# 注意：ros2 CLI 自身启动要 1.5s 左右，sleep 太短会导致高优先级到达时低优先级还没开跑，
# 结果只是"排队"而不是"抢占"。实测 3s 才能稳定命中执行中窗口。
sleep 3
cli ros2 action send_goal /etos_executor/execute_mission $MISSION \
  "{mission_id: m_high, instruction: '说一句你好', priority: 200}" \
  > /tmp/m2_high.log 2>&1
echo "--- 高优先级任务（应 SUCCEEDED）---"
grep -aE "success:|status:" /tmp/m2_high.log | tail -3
wait_pid "$LOW" 60 || echo "  [FLAKE] 低优先级任务的 action 结果 CLI 未返回"
echo "--- 低优先级任务（应 ABORTED / preempted）---"
grep -aE "success:|status:|preempt" /tmp/m2_low.log | tail -3

echo
echo "########## C. 事件流（看 mission_preempted）##########"
sleep 1
grep -aE "^event_type:" /tmp/etos_events.log | tail -20

echo
echo "########## D. 关键日志 ##########"
# 用 ASCII 关键字匹配，避免中文在部分终端/区域设置下的 grep 行为差异
grep -aE "mock_skills|etos_executor" /tmp/etos_launch.log | tail -12

echo
echo "########## E. 资源排队时长（从事件流算出来）##########"
kill -INT "$EPID" 2>/dev/null
sleep 1
python3 -m etos_eval.cli --events /tmp/m2_events.jsonl --leases /tmp/m2_leases.jsonl \
    --out /tmp/m2_report.md > /dev/null 2>&1
grep -aE "资源排队时长|排队超过" /tmp/m2_report.md 2>/dev/null

kill -INT "$LPID" 2>/dev/null
sleep 3
cleanup
