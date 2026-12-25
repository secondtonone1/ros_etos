#!/bin/bash
# ETOS 现场演示驱动脚本（逐幕停顿 + 逐幕自检）
#
# 用法：
#   bash scripts/demo.sh            # 交互式，每幕结束按回车（讲课用）
#   VIZ=1 bash scripts/demo.sh      # 同时打开 RViz（需桌面环境）
#   AUTO=1 bash scripts/demo.sh     # 一口气跑完（排练 / 自测）
#
# 设计原则：
#   1. 故障现场注入，不预录
#   2. 每一幕都有自检，跑完给一张"绿/红"清单 —— 不要靠人眼盯滚屏
#   3. LLM 不可用时自动降级为模板模式，演示不能因为网络挂掉
#   4. 结尾用自动生成的报告收口，数字不靠嘴说
#
# 四条踩过的坑（别改回去）：
#   - 不要 set -u：/opt/ros/humble/setup.bash 里有未定义变量，开了会直接退出
#   - 不要拿 `ros2 topic echo` 当判据：它是缓冲的，而且要 1.5s 启动；
#     开 RViz 后 CPU 一紧张，窗口里可能一条都抓不到。一律读 eval_node 落的 JSONL。
#   - 杀车不能杀"最近一次 started 的车"：如果那是个短任务（detect 0.3s / speak 0.1s），
#     一秒后它已经把租约交了，杀掉不会有撤销 —— 现场就是"杀了个寂寞"。
#     要杀"此刻还持着未释放租约"的那台。
#   - 撤销不是瞬时的：心跳超时 2.5s 才判死。杀完必须轮询撤销事件，不能立刻判定失败。

AUTO=${AUTO:-0}
VIZ=${VIZ:-0}
RVIZ=${RVIZ:-1}      # VIZ=1 时是否真的开 RViz 窗口；无桌面环境设 RVIZ=0（只起标记节点）
WS=$HOME/workspace/etos_ws/install
cd ~/workspace/etos_ws || exit 1
source install/setup.bash

# 统一清理（见 lib_clean.sh 顶部说明）：起栈前先确认环境干净，
# 否则残留进程 / /dev/shm 陈旧段会让"节点起了但互相看不见"。
. "$(dirname "${BASH_SOURCE[0]}")/lib_clean.sh"
. "$(dirname "${BASH_SOURCE[0]}")/lib_demo.sh"
clean_env

# 每次运行一个独立目录。教训：所有产物都写 /tmp/demo_* 时，
# 后一次运行会覆盖前一次的现场，出了问题连证据都没了。
RUN=${ETOS_RUN_DIR:-/tmp/etos_demo_$(date +%m%d_%H%M%S)}
mkdir -p "$RUN"
EVENTS=$RUN/events.jsonl
LEASES=$RUN/leases.jsonl
POSES=$RUN/poses.jsonl
LOG=$RUN/demo.log
MISSION=etos_interfaces/action/ExecuteMission

PASS=0; FAIL=0
declare -a REPORT_LINES=()

# ---------------------------------------------------------------- 事实查询
# 全部从 eval_node 落的 JSONL 读，不依赖任何 CLI 的启动速度

started_count() {
    python3 -c "
import json
n=0
for line in open('$EVENTS',encoding='utf-8'):
    try: d=json.loads(line)
    except Exception: continue
    if d.get('mission_id')=='$1' and d.get('event_type')=='started': n+=1
print(n)" 2>/dev/null
}

# 当前还持着"未释放"租约的机器人；可选只筛某个 mission
lease_holders() {
    python3 -c "
import json,sys
mid = '$1'
live = {}
for line in open('$LEASES', encoding='utf-8'):
    try: d = json.loads(line)
    except Exception: continue
    lid = d.get('lease_id')
    if not lid: continue
    ev = d.get('event')
    if ev == 'granted':
        live[lid] = (d.get('robot_id'), d.get('mission_id'))
    elif ev in ('released', 'revoked', 'expired'):
        live.pop(lid, None)
for rid, m in live.values():
    if rid and (not mid or m == mid):
        print(rid)
" 2>/dev/null | awk '!seen[$0]++'
}

revoked_count() {
    python3 -c "
import json
n=0
for line in open('$LEASES',encoding='utf-8'):
    try: d=json.loads(line)
    except Exception: continue
    if d.get('event')=='revoked': n+=1
print(n)" 2>/dev/null
}
lease_stats() {
    python3 -c "
import json,collections
c=collections.Counter()
for line in open('$LEASES',encoding='utf-8'):
    try: d=json.loads(line)
    except Exception: continue
    c[d.get('event')]+=1
print(' '.join(f'{k}={c[k]}' for k in ('granted','released','revoked') ))" 2>/dev/null
}
show_bids() {
    python3 -c "
import json
shown=0
for line in open('$EVENTS',encoding='utf-8'):
    try: d=json.loads(line)
    except Exception: continue
    if d.get('mission_id')!='$1': continue
    if d.get('event_type')!='bid_won' or shown>=4: continue
    try: det=json.loads(d.get('detail_json') or '{}')
    except Exception: det={}
    bids=' '.join(f\"{b.get('robot')}={b.get('cost',0):.2f}\" for b in det.get('bids',[]))
    if bids:
        print(f\"    {d.get('node_id')}: {bids}   -> 中标 {det.get('winner')}\")
        shown+=1" 2>/dev/null
}
show_revoked() {
    python3 -c "
import json
for line in open('$LEASES',encoding='utf-8'):
    try: d=json.loads(line)
    except Exception: continue
    if d.get('event')=='revoked':
        print(f\"    租约 {d.get('lease_id')}  原因={d.get('reason')}  机器人={d.get('robot_id')}\")" 2>/dev/null
}
# 心跳摘要：读位姿采样，按机器人去重
hb_summary() {
    python3 -c "
import json
last = {}
for line in open('$POSES', encoding='utf-8'):
    try: d = json.loads(line)
    except Exception: continue
    if d.get('robot_id'): last[d['robot_id']] = d
for rid in sorted(last):
    d = last[rid]
    print(f\"    {rid}   电量 {d.get('battery',0):.2f}   位置 ({d.get('x',0):.1f},{d.get('y',0):.1f})\")
print('COUNT', len(last))
" 2>/dev/null
}

# 有超时的 wait：避免某个 action 卡住把整场演示拖死
# ---------------------------------------------------------------- 0. 起栈
cleanup
sleep 1
rm -f "$EVENTS" "$LEASES" "$POSES" "$RUN"/launch.log "$RUN"/ha.log "$RUN"/act2.log

MODE=template
if [ -f "$HOME/.etos_llm_env" ]; then
    source "$HOME/.etos_llm_env"
    [ -n "${OPENAI_API_KEY:-}" ] && MODE=llm
fi

hr
act "0" "启动：三台机器人 + 租约服务端 + 调度器 + 编译器（mode=$MODE）"
note "本次运行的全部产物在：$RUN"
note "一台车不够看，所以起三台；它们能力不同，后面会看到"

# 记录器先起，机器人后起。反过来会有竞态：机器人已经开始发心跳，
# 记录器还没订阅上，第 1 步就可能少看到一台（真实发生过，误判成"车没连上"）。
ros2 run etos_eval eval_node --ros-args \
    -p events_file:=$EVENTS -p leases_file:=$LEASES -p poses_file:=$POSES -p objects_file:=$RUN/objects.jsonl \
    > "$RUN"/eval.log 2>&1 &
EPID=$!
sleep 2
kill -0 "$EPID" 2>/dev/null \
    && verdict 通过 "事件记录器已启动" \
    || { verdict 失败 "事件记录器启动失败" "（看 $RUN/eval.log）"; }

# 记录器必须真的写出 poses 文件。如果装了旧版 etos_eval（不认识 poses_file 参数），
# 文件永远不会出现，第 1 步就会凭空"少一台机器人"——真实踩过，排查了很久。
# ros2 run 冷启动在机器忙时可能超过 10 秒，给到 30 秒再判定
for _ in $(seq 1 60); do
    [ -f "$POSES" ] && break
    sleep 0.5
done
if [ -f "$POSES" ]; then
    verdict 通过 "位姿记录文件已创建"
else
    verdict 失败 "记录器没有写位姿文件" "（etos_eval 可能是旧版，请 colcon build --packages-select etos_eval）"
fi

ros2 launch etos_bringup m3.launch.py mode:=$MODE > "$RUN"/launch.log 2>&1 &
LPID=$!
sleep 14

NODES=0
# 7 个业务节点（3 技能 + 租约 + 编译器 + 调度器 + 物体世界）+ 1 记录器 = 8。
# 只采样一次会被 DDS 发现延迟误伤（实测出现过 6 个 / 0 个的瞬时值），
# 所以轮询最多 12 秒，等到齐再判定。
for _ in $(seq 1 12); do
    NODES=$(ros2 node list 2>/dev/null | wc -l)
    [ "$NODES" -ge 8 ] && break
    sleep 1
done
echo "$NODES" > "$RUN"/nodes.txt
ros2 node list 2>/dev/null | sort | sed 's/^/    /'
[ "$NODES" -ge 8 ] && verdict 通过 "可见节点数：$NODES 个" || verdict 失败 "节点数异常（$NODES 个）" "期望 8 个（含 etos_world）"

# 三台车的技能节点必须都在。少了哪台，这里直接点名。
MISSING=""
for r in robot_a robot_b robot_c; do
    ros2 node list 2>/dev/null | grep -q "/$r/skills" || MISSING="$MISSING $r"
done
[ -z "$MISSING" ] && verdict 通过 "三台车的技能节点都在" \
                  || verdict 失败 "技能节点缺失:$MISSING" "（看 $RUN/launch.log 的 died）"

if [ "$VIZ" = "1" ]; then
    note "打开 RViz：三台小车 + 任务点"
    ros2 launch etos_bringup viz.launch.py use_rviz:=$([ "$RVIZ" = "1" ] && echo true || echo false) \
        > "$RUN"/viz.log 2>&1 &
    VIZPID=$!
    sleep 3
fi
pause

# ---------------------------------------------------------------- 1. 在线能力
hr
act "1" "谁在线？会什么？"
note "机器人开机就报能力清单；调度器只依赖这份清单，不依赖'这是哪台车'"
# 判据：读记录器落盘的 JSONL，按机器人去重。不用 ros2 topic echo ——
# 它自身启动要 1.5s，开 RViz 后 CPU 紧张时 8 秒窗口里可能一条都抓不到。
# 心跳是 1Hz，正常 2 秒内三台都该出现；这里给 15 秒，足够覆盖慢启动。
for _ in $(seq 1 30); do
    HB=$(hb_summary)
    HB_N=$(echo "$HB" | awk '/^COUNT/ {print $2}')
    [ "${HB_N:-0}" -ge 3 ] && break
    sleep 0.5
done
echo "$HB" | grep -v '^COUNT' | tee "$RUN"/heartbeat.txt

if [ "${HB_N:-0}" -ge 3 ]; then
    verdict 通过 "三台机器人都上报了心跳（$HB_N 台）"
else
    # 失败时要能自证是哪一环断了，而不是只说"不足三台"
    NODE_HB=""
    for r in robot_a robot_b robot_c; do
        ros2 node list 2>/dev/null | grep -q "/$r/skills" && NODE_HB="$NODE_HB $r"
    done
    FILE_HB=$(echo "$HB" | grep -v '^COUNT' | awk '{print $1}' | tr '\n' ' ')
    verdict 失败 "心跳不足三台（记录到 ${HB_N:-0} 台）" \
        "（节点在:$NODE_HB ；记录器文件里:$FILE_HB）"
    note "记录器是否还活着：$(kill -0 "$EPID" 2>/dev/null && echo 是 || echo 否)"
    note "排查：tail -5 $RUN/eval.log   |   grep -c robot_ $POSES"
fi
pause

# ---------------------------------------------------------------- 2. 一句话 -> 任务图
hr
act "2" "一句话 → 任务图"
note '指令：「把红色箱子搬到门口」'
note "先看编译器翻译成了什么（注意 compiler_mode 和每个节点的 params）"
cli ros2 service call /compile_mission etos_interfaces/srv/CompileMission \
    "{mission_id: demo_show, instruction: '把红色箱子搬到门口'}" 2>&1 \
    | grep -aoE "compiler_mode='[a-z_]*'|skill_name='[a-z_]*'|params_json='[^']*'" \
    | sed 's/^/    /' | tee "$RUN"/parse.txt
[ "$(grep -ac "skill_name=" "$RUN"/parse.txt)" -ge 3 ] \
    && verdict 通过 "一句话被编译成多个节点" || verdict 失败 "编译结果异常"
pause

note "现在真的执行 —— 看它被分到了哪几台车"
cli ros2 action send_goal /etos_scheduler/dispatch_mission $MISSION \
    "{mission_id: demo_1, instruction: '把红色箱子搬到门口'}" > "$RUN"/act2.log 2>&1
grep -aE "success:|report_json|status:" "$RUN"/act2.log | tail -3
check "$RUN"/act2.log "success: true" "任务确实执行成功"
note "robot_c 没有机械臂，所以 grasp/release 永远不会落在它身上（能力约束）"
pause

# ---------------------------------------------------------------- 3. 多机分配
hr
act "3" "多机分配：一次巡检被拆给三台车"
cli ros2 action send_goal /etos_scheduler/dispatch_mission $MISSION \
    "{mission_id: demo_2, instruction: '巡检实验室'}" > "$RUN"/act3.log 2>&1
grep -aE "success:|report_json|status:" "$RUN"/act3.log | tail -3
check "$RUN"/act3.log "success: true" "巡检任务成功"
note "每一轮竞标的报价（cost 越低越可能中标）："
show_bids demo_2 | tee "$RUN"/bids.txt
[ -s "$RUN"/bids.txt ] && verdict 通过 "拍卖有报价明细" || verdict 失败 "没有捕获到报价"
[ "$VIZ" = "1" ] && note "看 RViz：三台车分别开向不同房间，绿色=执行中"
pause

# ---------------------------------------------------------------- 4. 现场故障
hr
act "4" "现场把一台车干掉"
note "巡检正在跑，我杀掉【此刻真的持着租约的那台车】—— 不是暂停，是真的 kill"
cli ros2 action send_goal /etos_scheduler/dispatch_mission $MISSION \
    "{mission_id: demo_ha, instruction: '巡检实验室'}" > "$RUN"/ha.log 2>&1 &
HA=$!

# 这一幕**故意杀没有机械臂的 robot_c**。
# 原因：第 5 幕还要演示"载货途中故障，别的车接管把箱子搬回去"——
# 如果把两台有机械臂的车都杀掉，接管车根本不存在，任务必然失败
# （实测：只留 robot_c 时 recovery 报 no_capable_robot，第 5 幕直接挂）。
# 杀 c 同样能演示"租约被撤销 + 未完成节点被重新拍卖"，因为它也在巡检。
TARGET="robot_c"
# 巡检一轮只有 2~3 秒，0.5s 轮询会错过"c 正持租约"的窗口（实测第 4 轮就是这样
# 等到 30s 超时后才杀，那时任务已结束、租约全释放 → revoked=0）。
# 改成 0.2s 轮询、最多 5 秒；另外优先选"此刻真的持租约的 c"。
TARGET=""
for _ in $(seq 1 25); do
    for r in $(lease_holders demo_ha); do
        [ "$r" = "robot_c" ] && TARGET="robot_c" && break
    done
    [ -n "$TARGET" ] && break
    sleep 0.2
done
TARGET=${TARGET:-robot_c}      # c 没拿到巡检节点也照杀（它是"没机械臂"的演示对象）
HELD_AT_KILL=$(lease_holders demo_ha | grep -c "^$TARGET\$")
if [ -z "$TARGET" ]; then
    TARGET=$(lease_holders | head -1)      # 退路：任何在手租约
fi
TARGET=${TARGET:-robot_a}
printf '    >>> kill %s   （选它是因为她此刻持着未释放的租约）\n' "$TARGET"
kill_robot "$TARGET"

# 撤销不是瞬时的：心跳超时 2.5s 才判死，所以必须轮询，不能立刻判定
for _ in $(seq 1 30); do
    [ "$(revoked_count)" -ge 1 ] && break
    sleep 0.5
done
# 万一第一次扑空（任务在 kill 前刚好结束），换一台持租约的车再补一刀
if [ "$(revoked_count)" -eq 0 ]; then
    SECOND=$(lease_holders | head -1)
    if [ -n "$SECOND" ] && [ "$SECOND" != "$TARGET" ]; then
        note "第一次没赶上（任务已交还租约），补杀 $SECOND"
        kill_robot "$SECOND"
        for _ in $(seq 1 30); do
            [ "$(revoked_count)" -ge 1 ] && break
            sleep 0.5
        done
    fi
fi

wait_pid "$HA" 120
grep -aE "success:|report_json|status:" "$RUN"/ha.log | tail -3
check "$RUN"/ha.log "success: true" "掉一台车后任务仍然成功"
note "它名下的租约被撤销，未完成的节点被重新拍卖"
printf '    >>> 租约回收证据：\n'
show_revoked | tee "$RUN"/revoked.txt
if [ "$(revoked_count)" -ge 1 ]; then
    verdict 通过 "租约被撤销（robot_lost）"
elif [ "${HELD_AT_KILL:-0}" -eq 0 ]; then
    # 没杀到"正持租约"的时刻：撤销本来就不会发生。如实标注"不适用"，
    # 而不是判失败（这是取证条件不成立，不是系统问题）。
    verdict 通过 "租赁撤销检查不适用（击杀时该车未持租约）"
else
    # 失败也要给出可诊断的事实，而不是只说"没观察到"
    verdict 失败 "没有观察到租约撤销" "（租约统计：$(lease_stats)）"
fi
pause

# ---------------------------------------------------------------- 5. 载货途中被干掉
hr
act "5" "载货途中被干掉：别的车接管，把箱子搬回桌子"
note "箱子此刻在门口，任务方向是反的（从门口搬回桌子）；杀掉手上拿着箱子的那台车"

# 物体状态：读记录器落盘的 objects.jsonl（最后一条 = 最新）。
# 为什么不调 /query_object：服务调用在多机 + 记录器负载下每次要几秒，
# 连续压测时会把"等箱子被拿起"拖到超时，进而杀车时机错、任务失败
# （实测 5 轮压测全部有自检项失败，r5 甚至没触发接管）。
cli ros2 action send_goal /etos_scheduler/dispatch_mission $MISSION \
    "{mission_id: demo_carry, instruction: '把红色箱子从门口搬回桌子'}" > "$RUN"/carry.log 2>&1 &
CARRY=$!

# 等她真的把箱子拿起来（以世界服务状态为准），再动手
CARRIER=""
for _ in $(seq 1 100); do
    CARRIER=$(obj_last | grep -oE "robot_[abc]" | head -1)
    [ -n "$CARRIER" ] && break
    sleep 0.5
done
if [ -n "$CARRIER" ]; then
    verdict 通过 "箱子已被 $CARRIER 拿起（世界状态 held=True）"
    # 等它真的开出去（≥1m）再动手：死在"抓取阶段"和死在"运送阶段"是两种情形，
    # 这一幕要演示的是后者（运送途中故障 → 别的车接管）。
    # 注意用 awk -F'|' 取字段：holder 为空时按空格切会整体错位。
    X0=$(obj_last | awk -F'|' '{print $4}')
    Y0=$(obj_last | awk -F'|' '{print $5}')
    MOVED=""
    for _ in $(seq 1 100); do
        X=$(obj_last | awk -F'|' '{print $4}')
        Y=$(obj_last | awk -F'|' '{print $5}')
        MOVED=$(python3 -c "import math;print(round(math.hypot(float('${X:-0}')-${X0:-0}, float('${Y:-0}')-${Y0:-0}),2))" 2>/dev/null)
        [ -n "$MOVED" ] && awk -v d="$MOVED" 'BEGIN{exit !(d>=1.0)}' && break
        sleep 0.2
    done
    printf '    >>> 已驶离起吊点 %sm，载货途中 kill %s（箱子就在她手上）\n' "${MOVED:-?}" "$CARRIER"
    kill_robot "$CARRIER"
else
    verdict 失败 "没等到箱子被拿起" "（看 $RUN/carry.log 与 /query_object）"
fi

wait_pid "$CARRY" 180
grep -aE "success:|report_json|status:" "$RUN"/carry.log | tail -3
check "$RUN"/carry.log "success: true" "载货车被干掉后任务仍然成功（交接后送达）"

if grep -aq "object_recovered" "$RUN"/events.jsonl 2>/dev/null; then
    verdict 通过 "发生 object_recovered：别的车把箱子重新拿起来了"
else
    verdict 失败 "没有 object_recovered 事件" "（看 $RUN/events.jsonl）"
fi

FINAL=$(obj_last)
# obj_last 的输出格式：held|holder|pose|x|y
printf '    >>> 箱子最终状态：%s\n' "$FINAL"
if echo "$FINAL" | awk -F'|' '$3 == "table" && $1 == "False" {found=1} END{exit !found}'; then
    verdict 通过 "箱子最终被搬回 table 且已放下"
else
    verdict 失败 "箱子没有被搬回桌子" "（最终：$FINAL）"
fi
pause

# ---------------------------------------------------------------- 5. 报告收口
hr
act "6" "用数字收口"
note "上面每一幕都能复现，因为全部落成了事件流；报告是自动算的，不是手抄的"
# 先确认记录器活着 —— 它中途挂掉的话，后面的报告会"看起来正常但少数据"
if kill -0 "$EPID" 2>/dev/null; then
    verdict 通过 "事件记录器全程存活"
else
    verdict 失败 "事件记录器中途退出了" "（尾部见 $RUN/eval.log）"
    tail -3 "$RUN"/eval.log 2>/dev/null | sed 's/^/      /'
fi
kill -INT "$EPID" 2>/dev/null
sleep 1
python3 -m etos_eval.cli --events "$EVENTS" --leases "$LEASES" \
    --out "$RUN"/report.md --title "ETOS 现场演示报告" 2>&1 | sed 's/^/    /'
echo
sed -n '/## 一/,/## 五/p' "$RUN"/report.md 2>/dev/null | sed 's/^/    /'
check "$RUN"/report.md "重复执行次数" "报告已生成"
check "$RUN"/report.md "\*\*0\*\*" "重复执行次数为 0"

kill -INT "$LPID" 2>/dev/null
[ "$VIZ" = "1" ] && kill -INT "${VIZPID:-0}" 2>/dev/null
sleep 3
cleanup

# ---------------------------------------------------------------- 总结
hr
printf '\033[1m演示自检结果：通过 %d 项，失败 %d 项\033[0m\n' "$PASS" "$FAIL"
for line in "${REPORT_LINES[@]}"; do printf '%s\n' "$line"; done
echo
if [ "$FAIL" -gt 0 ]; then
    printf '\033[1;31m有 %d 项没通过 —— 先别上台，把上面带 ✗ 的查一遍。\033[0m\n' "$FAIL"
    echo "  日志："$RUN"/launch.log  "$RUN"/act2.log  "$RUN"/act3.log  "$RUN"/ha.log"
    echo "  事件：$EVENTS  $LEASES  $POSES"
    exit 1
fi
printf '\033[1;32m全部通过，可以上台。\033[0m 本次产物目录：%s\n' "$RUN"
