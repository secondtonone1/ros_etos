#!/bin/bash
# 承接车(carrier)故障的四种场景验收 —— 物体世界状态的核心验证。
#
#   none  不杀（对照）         pre   grasp 之前杀
#   post  grasp 之后杀          mid   运送中途杀
#
# 期望：四种场景任务都 success，且物体最终都「被放下于 door」。
# 说明：mid/post 的掉落点来自「持有者失联后物体掉在最后已知位置」，
#       调度器随后派一台**会抓取**的车去把它重新拿起来（object_recovered 事件）。
#
# 用法：bash scripts/test_carrier_failover.sh          # 跑全部四种
#       PHASES=mid bash scripts/test_carrier_failover.sh
# 物体世界状态：四种 carrier 故障场景端到端验证
#   pre   grasp 之前杀       post  grasp 之后杀
#   mid   运送中途杀          none  不杀（对照）
cd ~/workspace/etos_ws || exit 1
source /opt/ros/humble/setup.bash
source install/setup.bash
. "$(dirname "$0")/lib_demo.sh"   # cli()/wait_pid
. "$(dirname "$0")/lib_clean.sh"

TTL=6.0

wait_for_log() {  # $1=pattern  $2=秒数上限
  for _ in $(seq 1 "$2"); do
    grep -aq "$1" "$LOG" 2>/dev/null && return 0
    sleep 1
  done
  return 1
}

run_phase() {
  PHASE=$1
  DIR=/tmp/sc_$PHASE
  LOG=$DIR/launch.log
  cleanup; sleep 2; rm -rf "$DIR"; mkdir -p "$DIR"

  ros2 launch etos_bringup m3.launch.py mode:=template lease_ttl_sec:=$TTL > "$LOG" 2>&1 &
  sleep 16

  # 记录器：没有它就没有事件证据（第一次跑漏了，导致"记录器未启动"）
  ros2 run etos_eval eval_node --ros-args \
    -p events_file:=$DIR/events.jsonl -p leases_file:=$DIR/leases.jsonl \
    -p poses_file:=$DIR/poses.jsonl -p objects_file:=$DIR/objects.jsonl > "$DIR/eval.log" 2>&1 &
  sleep 2

  timeout -k 5 220 ros2 action send_goal /etos_scheduler/dispatch_mission \
    etos_interfaces/action/ExecuteMission \
    "{mission_id: 'sc', instruction: '把红色箱子搬到门口', priority: 100}" \
    > "$DIR/goal.log" 2>&1 &
  GOAL=$!

  case "$PHASE" in
    pre)
      wait_for_log "开始执行 navigate_to" 30
      sleep 0.3
      pkill -f "mock_skills_node.*__ns:=/robot_a" 2>/dev/null ;;
    post)
      wait_for_log "开始执行 grasp" 40
      sleep 1.0
      pkill -f "mock_skills_node.*__ns:=/robot_a" 2>/dev/null ;;
    mid)
      # 等第二次 navigate_to（抓完之后去门口那一段）
      for _ in $(seq 1 40); do
        N=$(grep -ac "\[robot_a\] 开始执行 navigate_to" "$LOG" 2>/dev/null)
        [ "${N:-0}" -ge 2 ] && break
        sleep 1
      done
      # 开出去 2 秒再杀：让它有时间把"我带着东西走到哪了"上报给世界服务，
      # 这样掉落点应该是**半路坐标**而不是起点（早先只睡 0.3s，位置还没变，
      # 看起来像"位置刷新没生效"，其实是杀太早）。
      sleep 2.0
      pkill -f "mock_skills_node.*__ns:=/robot_a" 2>/dev/null ;;
    none) : ;;
  esac

  wait_pid "$GOAL" 150  # 同上：CLI 偶发不返回，不阻塞用例
  RES=$(grep -aE "success:" "$DIR/goal.log" | tail -1 | tr -d ' ')
  echo "================ 场景 $PHASE : ${RES:-无结果} ================"
  echo "--- 任务节点归属 ---"
  python3 - "$DIR" "$PHASE" <<'PY'
import json, os, sys
d = sys.argv[1]
p = os.path.join(d, "events.jsonl")
if not os.path.exists(p):
    print("  （记录器未启动）"); raise SystemExit
for line in open(p, encoding="utf-8"):
    e = json.loads(line)
    if e.get("mission_id") != "sc": continue
    t = e.get("event_type")
    if t in ("parse_start", "parse_ok", "noop"): continue
    print(f"  {e.get('node_id') or '-':16s} {e.get('robot_id') or '-':8s} "
          f"{t:18s} {(e.get('detail_json') or '')[:52]}")
PY
  echo "--- 世界服务（持有/掉落/放下）---"
  grep -aE "持有|掉落|放下" "$LOG" | sed 's/.*etos_world\]: /  /' | tail -6
  echo "--- 调度器重规划 ---"
  grep -aE "重新拿起|recovery" "$LOG" | sed 's/.*etos_scheduler\]: /  /' | tail -3
  echo "--- 技能侧物体申请被拒（若有）---"
  grep -acE "拿不到物体" "$LOG"
  cleanup
  echo
}

for ph in ${PHASES:-none pre post mid}; do
  run_phase "$ph"
done
