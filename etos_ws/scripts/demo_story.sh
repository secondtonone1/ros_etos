#!/bin/bash
# ============================================================================
# ETOS 三幕演示（上台用）—— 严格按需求编排，每一幕单独计时，供 GIF 分幕裁剪
#
#   第一幕：正常搬运。红方块：桌子 → door，竞标时"没有机械臂"的车黄闪（示意
#           竞选失败），中标车把方块送到 door，**再返回它的出发点**。
#   第二幕：三台车并行巡检。room_a / room_b / room_c 三个点被拆成三个互不
#           依赖的节点，按距离/电量分别落到三台车上（并行执行）。
#   第三幕：方块已在 door，任务"从 door 搬回桌子"。中标车搬到一半被干掉，
#           其余车重新竞标，接管车把方块继续搬到桌子。
#
# 颜色语义（由 etos_viz 渲染）：
#   绿 = 执行中；黄闪 1.8s 后回灰 = 竞标被排除（能力不足）；灰 = 空闲；
#   半透明暗红 + ✗ = 失联车
#
# 用法：
#   bash scripts/demo_story.sh                 # 跑完三幕 + 自检
#   VIZ=1 RVIZ=0 bash scripts/demo_story.sh   # 同时起可视化（VM 无显示时 RVIZ=0）
#   ETOS_RUN_DIR=/tmp/story bash scripts/demo_story.sh
# ============================================================================
cd "$(dirname "$0")/.." || exit 1
WS=$(pwd)

# 自己 source ROS 环境 —— 脚本必须能"裸跑"。
# 实测教训：早先这里没有 source，用户直接 `bash scripts/demo_story.sh`
# 且 shell 没 source 过工作空间时，launch 报
#   Package 'etos_bringup' not found: searching [..., /opt/ros/humble]
# 于是从第 0 秒起 ROS 图就是空的（节点数 0），后面每一项自检都连锁失败。
source /opt/ros/humble/setup.bash
# shellcheck disable=SC1091
source "$WS/install/setup.bash" 2>/dev/null || {
    echo "  工作空间还没构建过：先跑 colcon build --symlink-install"
    exit 1
}

RUN=${ETOS_RUN_DIR:-/tmp/etos_story}
MODE=${MODE:-template}
VIZ=${VIZ:-0}
RVIZ=${RVIZ:-0}

# 统一清理（长时间连续测试留下的残留进程 / shm 段会导致图不健康）
. "$(dirname "$0")/lib_clean.sh"
. "$(dirname "$0")/lib_demo.sh"
clean_env

rm -rf "$RUN"; mkdir -p "$RUN"
ACTS="$RUN/acts.txt"; : > "$ACTS"
PASS=0; FAIL=0; T0=$(date +%s.%N)

# 物体状态：直接读记录器落盘的 objects.jsonl（最后一条 = 最新状态）。
# 不调 /query_object：服务调用在 3 车 + 记录器负载下每次要几秒，轮询会被拖慢，
# 导致"该杀的时候已经跑完"（实测 act3 被拖到 366 秒）。
# 某台车当前位姿（来自位姿记录，5Hz 心跳）
MISSION=etos_interfaces/action/ExecuteMission

# ---------------------------------------------------------------- 启动
hr
act "0" "启动：三台车 + 租约 + 编译器 + 调度器 + 物体世界"
ros2 launch etos_bringup m3.launch.py mode:=$MODE > "$RUN"/launch.log 2>&1 &
LPID=$!
sleep 15
ros2 run etos_eval eval_node --ros-args \
    -p events_file:="$RUN"/events.jsonl -p leases_file:="$RUN"/leases.jsonl \
    -p poses_file:="$RUN"/poses.jsonl -p objects_file:="$RUN"/objects.jsonl \
    > "$RUN"/eval.log 2>&1 &
EPID=$!
[ "$VIZ" = "1" ] && { ros2 launch etos_bringup viz.launch.py use_rviz:=$RVIZ > "$RUN"/viz.log 2>&1 & VIZPID=$!; }
sleep 4
NODES=0
for _ in $(seq 1 12); do
    NODES=$(ros2 node list 2>/dev/null | wc -l)
    [ "$NODES" -ge 8 ] && break
    sleep 1
done
note "节点数：$NODES 个（期望 ≥8：含记录器/可视化）"
# 只在"launch 根本没起来"时才中止 —— 否则后面每一项自检都会连锁失败，
# 现场看到的是一堆互不相关的 ✗，真正原因（图是空的）被埋掉。
# 注意阈值取 5 而不是 8：不带可视化时本体只有 7 个节点，
# 记录器还可能晚几秒才被数到，阈值太高会把好环境误判成坏的（实测踩过）。
if [ "$NODES" -lt 5 ]; then
    echo
    echo "  launch 没起来 —— 后面每一项都会连锁失败，先修这个。"
    echo "  常见原因："
    echo "    1) 工作空间没构建：colcon build --symlink-install"
    echo "    2) 这里没有 source 环境（本脚本已自带 source，若仍失败请看下面日志）"
    echo "  下面是 launch 日志的最后几行："
    tail -6 "$RUN"/launch.log 2>/dev/null | sed 's/^/      /'
    kill -INT "$LPID" 2>/dev/null
    exit 1
fi
[ "$NODES" -lt 8 ] && note "（比期望略少：不带 VIZ 时本体只有 7 个节点，继续跑）"
act_end "0"

# ================================================================ 第一幕
act "1" "正常搬运：桌子 → door，送完回到出发点（竞标时无机械臂的车黄闪）"
note "先看编译器把这句话翻成什么（6 个节点，最后一个是回出发点）"
cli ros2 service call /compile_mission etos_interfaces/srv/CompileMission \
    "{mission_id: story_show, instruction: '把红色方块搬到门口，然后回到出发点'}" 2>&1 \
    | grep -aoE "skill_name='[a-z_]*'|pose_id[^,]*" | head -8 | sed 's/^/    /'
cli ros2 action send_goal /etos_scheduler/dispatch_mission $MISSION \
    "{mission_id: story_1, instruction: '把红色方块搬到门口，然后回到出发点'}" \
    > "$RUN"/act1.log 2>&1 &
A1=$!
# 竞标阶段：等"能力不足被排除"的事件（robot_c 没机械臂）
for _ in $(seq 1 40); do
    grep -aq "bid_skipped" "$RUN"/events.jsonl 2>/dev/null && break
    sleep 0.5
done
if grep -aq "bid_skipped" "$RUN"/events.jsonl 2>/dev/null; then
    SKIP_WHO=$(grep -a "bid_skipped" "$RUN"/events.jsonl | tail -1 | sed -n 's/.*"robot_id": "\([a-z_]*\)".*/\1/p')
    verdict 通过 "竞标排除（能力不足，黄闪示意）：${SKIP_WHO:-某车}"
else
    verdict 失败 "没有出现竞标排除事件" "（无机械臂的车应被排除并黄闪）"
fi
wait_pid "$A1" 180
grep -aE "success:|report_json|status:" "$RUN"/act1.log | tail -2
check "$RUN"/act1.log "success: true" "第一幕任务成功"
WIN=$(report_robot "$RUN"/act1.log grasp)
note "中标（抓取）的车：${WIN:-未知}"
# 箱子到 door
for _ in $(seq 1 40); do [ "$(obj_pose)" = "door" ] && break; sleep 0.5; done
[ "$(obj_pose)" = "door" ] && verdict 通过 "红方块已到 door（world: pose_name=door）" \
    || verdict 失败 "红方块没到 door" "（当前：$(obj_last)）"
# 中标车回到出发点（home=(0,0)）
sleep 1
POS=""
for _ in $(seq 1 40); do
    POS=$(robot_pos "${WIN:-robot_a}")
    case "$POS" in 0.0*,0.0*|0,0|0.00,0.00) break;; esac
    sleep 0.5
done
note "中标车最终位姿：${POS:-无记录}"
case "$POS" in 0.0*,0.0*) verdict 通过 "中标车已返回出发点 (0,0)";; *) verdict 失败 "中标车没有回到出发点" "（位姿 $POS）";; esac
act_end "1"

# ================================================================ 第二幕
act "2" "三车并行巡检：room_a / room_b / room_c 各去一台车"
cli ros2 action send_goal /etos_scheduler/dispatch_mission $MISSION \
    "{mission_id: story_2, instruction: '巡检实验室'}" > "$RUN"/act2.log 2>&1 &
A2=$!
wait_pid "$A2" 180
grep -aE "success:|report_json|status:" "$RUN"/act2.log | tail -2
check "$RUN"/act2.log "success: true" "第二幕巡检任务成功"
# 三个点分别由谁执行、是否并行（三个 started 时间接近）
python3 - "$RUN"/events.jsonl <<'PY' > "$RUN"/act2_nodes.txt 2>&1
import os
import json, sys
if not os.path.exists(sys.argv[1]):
    # 记录器没写文件（多半是它自己也没起来）—— 打印提示而不是抛 traceback，
    # 现场看到 traceback 会以为是脚本坏了，其实是环境问题。
    print("  （没有 events.jsonl：记录器可能没启动）")
    raise SystemExit(0)
rows = [json.loads(l) for l in open(sys.argv[1], encoding="utf-8") if l.strip()]
rows = [r for r in rows if r.get("mission_id") == "story_2"]
starts = {}
for r in rows:
    if r.get("event_type") == "started" and r.get("node_id"):
        starts.setdefault(r["node_id"], (r.get("robot_id"), r.get("stamp")))
for nid in sorted(starts):
    rid, st = starts[nid]
    print(f"{nid} {rid} {st.get('sec') if st else '-'}")
PY
cat "$RUN"/act2_nodes.txt | sed 's/^/    /'
NROBOTS=$(awk '{print $2}' "$RUN"/act2_nodes.txt | sort -u | wc -l)
NNODES=$(grep -c . "$RUN"/act2_nodes.txt)
[ "$NNODES" -ge 3 ] && [ "$NROBOTS" -ge 3 ] \
    && verdict 通过 "巡检拆成 $NNODES 个节点，落在 $NROBOTS 台不同车上（并行）" \
    || verdict 失败 "并行分配不符" "（节点 $NNODES，车 $NROBOTS）"
act_end "2"

# ================================================================ 第三幕
act "3" "载货故障接管：door → 桌子，半路干掉载货车，别的车接管送到"
note "方块此刻在 door；任务方向是反的：从 door 搬回桌子"
cli ros2 action send_goal /etos_scheduler/dispatch_mission $MISSION \
    "{mission_id: story_3, instruction: '把红色方块从门口搬回桌子'}" > "$RUN"/act3.log 2>&1 &
A3=$!
# 等方块被拿起
CARRY=""
for _ in $(seq 1 60); do
    CARRY=$(obj_holder)
    [ -n "$CARRY" ] && break
    sleep 0.5
done
if [ -z "$CARRY" ]; then
    verdict 失败 "第三幕：方块没有被拿起" "（$(obj_last)）"
else
    verdict 通过 "方块已被 $CARRY 拿起（准备送桌面）"
    # 等它走过一段（离开 door ≥1m）再动手 —— "运送一定距离后故障"
    DIST=""
    for _ in $(seq 1 100); do
        read -r XY YY < <(obj_xy)
        DIST=$(python3 -c "import math; print(round(math.hypot(float('${XY:-8}')-8, float('${YY:-0}')), 2))" 2>/dev/null)
        [ -n "$DIST" ] && awk -v d="${DIST}" 'BEGIN{exit !(d>=1.0)}' && break
        sleep 0.2
    done
    note "已离开 door ${DIST:-?}m，干掉 $CARRY"
    kill_robot "$CARRY"
fi
wait_pid "$A3" 200
grep -aE "success:|report_json|status:" "$RUN"/act3.log | tail -2
check "$RUN"/act3.log "success: true" "第三幕：载货车被干掉后任务仍然成功"
grep -aq "object_recovered" "$RUN"/events.jsonl 2>/dev/null \
    && verdict 通过 "发生 object_recovered：接手车重新拿起了方块" \
    || verdict 失败 "没有 object_recovered 事件"
TAKER=$(report_robot "$RUN"/act3.log release)
note "最终放下方块的车：${TAKER:-未知}（原载货车 $CARRY）"
[ -n "$TAKER" ] && [ "$TAKER" != "$CARRY" ] \
    && verdict 通过 "接管车 $TAKER ≠ 被干掉的车 $CARRY" \
    || verdict 失败 "接管车与被杀车相同或未知" "（taker=$TAKER carry=$CARRY）"
for _ in $(seq 1 40); do [ "$(obj_pose)" = "table" ] && break; sleep 0.5; done
[ "$(obj_pose)" = "table" ] && verdict 通过 "方块已被搬回桌子（pose_name=table）" \
    || verdict 失败 "方块没回到桌子" "（$(obj_last)）"
act_end "3"

# ---------------------------------------------------------------- 汇总
hr
printf ' 自检：通过 %d 项 / 失败 %d 项\n' "$PASS" "$FAIL"
echo "  分幕计时：$ACTS"
cat "$ACTS" | sed 's/^/    /'
echo "  记录：events.jsonl / poses.jsonl / leases.jsonl / objects.jsonl 在 $RUN"
[ "$VIZ" = "1" ] && kill -INT "${VIZPID:-0}" 2>/dev/null
kill -INT "$EPID" 2>/dev/null
kill -INT "$LPID" 2>/dev/null
sleep 1
pkill -x mock_skills_nod 2>/dev/null; pkill -x scheduler_node 2>/dev/null
pkill -x lease_server 2>/dev/null; pkill -x compiler_node 2>/dev/null
pkill -x world_server 2>/dev/null; pkill -x eval_node 2>/dev/null; pkill -x viz_node 2>/dev/null
[ "$FAIL" -eq 0 ] && exit 0 || exit 1
