#!/bin/bash
# demo.sh / demo_story.sh 共用的辅助函数。
#
# 为什么抽出来：两个演示各自复制了一份 verdict/check/note/obj_last/kill_robot/wait_pid…
# 改一处忘另一处（比如"读 objects.jsonl 代替 /query_object 慢调用"只在 story 改了，
# demo.sh 里拖到 366 秒）——公共库就是为了不再出现这种分叉。
#
# 用法（脚本里，紧跟 lib_clean.sh 之后）：
#   . "$(dirname "$0")/lib_demo.sh"
#
# 约定：
#   - 需要事先设置 PASS / FAIL / RUN；T0 与 ACTS 由 demo_story 设置（demo.sh 不设）。
#   - act 的两种风格：设了 ACTS（有分幕计时）用 story 风格；否则用 demo 的彩色风格。

# ---------------------------------------------------------------- 输出
hr()   { printf '\n\033[1;36m%s\033[0m\n' "============================================================"; }
note() { printf '  \033[2m%s\033[0m\n' "$*"; }
pause() { [ "${AUTO:-0}" = "1" ] && return 0; printf '\n\033[2m  >>> 按回车继续 ...\033[0m'; read -r _; }

act() {
    local n=$1 title=$2
    if [ -n "${ACTS:-}" ]; then
        local t; t=$(echo "$(date +%s.%N) - $T0" | bc)
        printf '\n%s\n【%s】%s   (t+%.1fs)\n' "$(printf '=%.0s' $(seq 1 60))" "$n" "$title" "$t"
        echo "ACT_START $n $t" >> "$ACTS"
    else
        printf '\n\033[1;33m【%s】\033[0m \033[1m%s\033[0m\n' "$n" "$title"
    fi
}
act_end() { [ -n "${ACTS:-}" ] && echo "ACT_END $1 $(echo "$(date +%s.%N) - $T0" | bc)" >> "$ACTS"; return 0; }

verdict() {  # $1=通过/失败  $2=描述  $3=细节
    if [ "$1" = "通过" ]; then
        PASS=$((PASS+1))
        printf '  \033[1;32m✓ %s\033[0m\n' "$2"
        [ -n "${REPORT_LINES+x}" ] && REPORT_LINES+=("  ✓ $2")
    else
        FAIL=$((FAIL+1))
        printf '  \033[1;31m✗ %s\033[0m  %s\n' "$2" "${3:-}"
        [ -n "${REPORT_LINES+x}" ] && REPORT_LINES+=("  ✗ $2  ${3:-}")
    fi
    # 必须显式 return 0：函数最后一条可能是 `[ -n ... ] && ...`（条件不成立时返回 1），
    # 而调用方写的是 `cond && verdict 通过 ... || verdict 失败 ...` ——
    # 返回 1 会让 `||` 的失败分支也被执行（实测：demo_story 出现"通过 11 / 失败 5"）。
    return 0
}
check() {  # $1=文件 $2=正则 $3=描述
    if grep -aqE "$2" "$1" 2>/dev/null; then verdict 通过 "$3"; else verdict 失败 "$3" "（未匹配到: $2）"; fi
}

sleep_s() { sleep "$1"; }
now_s()   { echo "$(date +%s.%N) - $T0" | bc; }

# ---------------------------------------------------------------- 进程
wait_pid() {  # $1=pid $2=秒
    local i=0 limit=$(( ${2:-120} * 2 ))
    while kill -0 "$1" 2>/dev/null; do
        [ $i -ge $limit ] && { kill -INT "$1" 2>/dev/null; return 1; }
        sleep 0.5; i=$((i+1))
    done
    wait "$1" 2>/dev/null
}

# ---------------------------------------------------------------- 事实查询
# 全部从 eval_node 落的 JSONL 读，不依赖任何 CLI 的启动速度、也不调 /query_object
# （服务调用在 3 车 + 记录器负载下每次要几秒，轮询会被拖慢 —— 实测 act3 被拖到 366 秒）。

# 物体状态：objects.jsonl 最后一条，输出 "held|holder|pose|x|y"
obj_last() {
    python3 - "$RUN"/objects.jsonl <<'PY'
import json, sys
try:
    rows = [json.loads(l) for l in open(sys.argv[1], encoding="utf-8") if l.strip()]
except FileNotFoundError:
    rows = []
r = rows[-1] if rows else {}
print("|".join([str(r.get("held", False)), r.get("holder_robot", ""),
                r.get("pose_name", ""), f"{float(r.get('x', 0)):.2f}",
                f"{float(r.get('y', 0)):.2f}"]))
PY
}
obj_holder() { obj_last | awk -F'|' '$1 == "True" {print $2}'; }
obj_pose()   { obj_last | awk -F'|' '{print $3}'; }
obj_xy()     { obj_last | awk -F'|' '{print $4, $5}'; }

# 某台车当前位姿（来自位姿记录，10Hz 心跳），输出 "x,y"
robot_pos() {
    python3 - "$RUN/poses.jsonl" "$1" <<'PY' 2>/dev/null
import json, sys
path, rid = sys.argv[1], sys.argv[2]
rows = [json.loads(l) for l in open(path, encoding="utf-8") if l.strip()]
rows = [r for r in rows if r.get("robot_id") == rid]
print(f"{rows[-1]['x']:.2f},{rows[-1]['y']:.2f}" if rows else "")
PY
}

# 从 report_json 里取出某技能的执行车（第一台）
report_robot() {
    python3 - "$1" "$2" <<'PY' 2>/dev/null
import json, re, sys
path, skill = sys.argv[1], sys.argv[2]
txt = open(path, encoding="utf-8", errors="ignore").read()
m = re.search(r"report_json: '(\{.*\})'", txt)
if not m:
    print(""); raise SystemExit
try:
    rep = json.loads(m.group(1))
except Exception:
    print(""); raise SystemExit
for n in rep.get("nodes", []):
    if n.get("skill") == skill:
        print(n.get("robot") or "")
        break
PY
}

# ---------------------------------------------------------------- CLI 调用
# 前台调用 ros2 CLI（action send_goal / service call）必须包一层超时。
#
# 为什么：`ros2 action send_goal` / `ros2 service call` **没有超时参数**，
# 结果/响应一旦丢失就永远等（实测 m2 的高优先级 goal、m5 的第三个 mission
# 都因此挂死过，整条用例超时被杀）。断言本来就读落盘 JSONL，所以这里超时后
# 只是"看不到 CLI 的打印"，不影响判定；同时记账便于统计发生率。
CLI_T=${CLI_T:-60}
FLAKE_LOG=${FLAKE_LOG:-/tmp/etos_cli_flakes.log}
cli() {
    timeout "$CLI_T" "$@"
    local rc=$?
    if [ "$rc" -eq 124 ]; then
        printf '%s TIMEOUT(%ss): %s\n' "$(date +%H:%M:%S)" "$CLI_T" "$*" >> "$FLAKE_LOG" 2>/dev/null
    fi
    return "$rc"
}
