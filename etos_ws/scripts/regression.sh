#!/bin/bash
# ETOS 全量回归：把五个验收场景各跑 N 轮，逐条断言，最后出汇总表。
#
# 用法：
#   bash scripts/regression.sh            # 默认 2 轮
#   ROUNDS=3 bash scripts/regression.sh
#
# 为什么要有断言，而不是只看退出码：
#   这些脚本本身基本不会以非零退出（ros2 launch 都被 pkill 收尾了），
#   所以"跑完 0 退出"不等于"验过"。必须对关键输出做匹配，否则会假绿。

ROUNDS=${ROUNDS:-2}
CASE_TIMEOUT=${CASE_TIMEOUT:-300}   # 单个场景的硬超时，防止一个卡死拖垮全部
WS=$HOME/workspace/etos_ws/install
cd ~/workspace/etos_ws || exit 1
source install/setup.bash

OUT=/tmp/regression
rm -rf "$OUT"; mkdir -p "$OUT"

PASS=0; FAIL=0
declare -a FAILED_CASES=()

# 用例之间做隔离：按进程名精确清理（-x 不会误伤执行本脚本的 shell），
# 并等进程真的消失再开始下一个 —— 否则 DDS 里会残留旧的 participant，
# 表现为下一个用例"明明起来了却收不到话题"。
settle() {
    pkill -x mock_skills_nod 2>/dev/null
    pkill -x scheduler_node  2>/dev/null
    pkill -x lease_server    2>/dev/null
    pkill -x executor_node   2>/dev/null
    pkill -x compiler_node   2>/dev/null
    pkill -x eval_node       2>/dev/null
    for _ in $(seq 1 20); do
        local alive=0
        for n in mock_skills_nod scheduler_node lease_server executor_node compiler_node eval_node; do
            c=$(pgrep -cx "$n" 2>/dev/null)
            [ -z "$c" ] && c=0
            alive=$((alive + c))
        done
        [ "$alive" -eq 0 ] && break
        sleep 0.5
    done
    sleep 2
}

# check <文件> <正则> <说明>
check() {
    if grep -aqE "$2" "$1"; then
        return 0
    fi
    echo "      断言失败: $3"
    return 1
}

run_case() {
    local name=$1; shift
    local log="$OUT/${name}.log"
    echo "  → $name"
    settle
    local rc=0
    timeout --preserve-status "$CASE_TIMEOUT" "$@" > "$log" 2>&1 || rc=$?
    if [ "$rc" -ne 0 ]; then
        if [ "$rc" -eq 124 ]; then
            echo "      超时（>${CASE_TIMEOUT}s）—— 用例卡死"
            FAIL=$((FAIL+1)); FAILED_CASES+=("$name(timeout)"); settle; return 1
        fi
        echo "      脚本非零退出 rc=$rc"
        FAIL=$((FAIL+1)); FAILED_CASES+=("$name(exit$rc)"); settle; return 1
    fi
    local ok=1
    case "$name" in
        mvp0*)
            check "$log" "success: true"                 "正常任务应成功"   || ok=0
            check "$log" "无法解析该指令"                  "无意义指令应被拒" || ok=0
            check "$log" "SEMANTIC@"                      "未知点位应被拦"   || ok=0
            ;;
        m2*)
            check "$log" "资源排队时长"                 "应出现资源排队"   || ok=0
    check "$log" "等待最久的技能：grasp"      "排队最久的应是 grasp" || ok=0
            check "$log" "触发抢占"                        "应触发抢占"       || ok=0
            ;;
        m3*)
            check "$log" "revoked"                        "应出现租约撤销"   || ok=0
            # 撤销原因：租约事件里是 robot_lost。但调度器现在"技能超时立即判失联"，
            # 重分配变快 —— 被杀车的租约常常在心跳超时（6s）之前就已交还/重拍，
            # 于是拿不到 revoked 事件。两种证据都证明"失联被检测到"，都算通过。
            check "$log" "robot_lost"                     "撤销原因应为 robot_lost" \
                || check "$log" "立即标记失联" "（或）调度器立即判失联" || ok=0
            check "$log" "success: true"                  "故障后任务仍应成功" || ok=0
            ;;
        m4*)
            check "$log" "mode=llm"                       "应走 LLM 模式"    || ok=0
            check "$log" "success: true"                  "正常用例应成功"   || ok=0
            ;;
        m5*)
            check "$log" "重复执行 0 次"                   "重复执行必须为 0" || ok=0
            check "$log" "任务成功率"                      "报告应生成"       || ok=0
            ;;
    esac
    if [ "$ok" = "1" ]; then
        PASS=$((PASS+1))
    else
        FAIL=$((FAIL+1)); FAILED_CASES+=("$name")
    fi
    settle
}

echo "============================================================"
echo " ETOS 全量回归  轮数=$ROUNDS"
echo "============================================================"

for r in $(seq 1 "$ROUNDS"); do
    echo
    echo "================ 第 $r 轮 ================"
    run_case "mvp0_r${r}" bash scripts/run_mvp0.sh
    run_case "m2_r${r}"   bash scripts/run_m2.sh
    run_case "m3_r${r}"   bash scripts/run_m3.sh
    if [ -f "$HOME/.etos_llm_env" ]; then
        # shellcheck disable=SC1091
        source "$HOME/.etos_llm_env"
        run_case "m4_r${r}" bash scripts/run_m4.sh
    else
        echo "  → m4 跳过（没有 ~/.etos_llm_env）"
    fi
    run_case "m5_r${r}"   bash scripts/run_m5.sh
    # 物体世界状态：服务级 5 项（续期保持 / 停续掉落 / 更大 epoch 接管 /
    # 旧 epoch 拒绝释放 / 落点记录）。它是"箱子跟着车走、坏了别人接手"的地基，
    # 之前完全没进回归（只在临时脚本里验过）。
    run_case "world_r${r}" bash scripts/test_object_world.sh
    # 三幕编排演出：11 项自检（黄闪排除 / 送达回出发点 / 并行巡检 / 载货故障接管）。
    # 比其它用例重（约 90 秒），但它是"上台那一套"，必须一起回归。
    run_case "story_r${r}" bash scripts/demo_story.sh
    # 鉴权：六个受保护入口（申请/续租/复核/释放租约 + 申请/释放物体）
    # 的无令牌/错令牌/对令牌三态。少保护一个入口就等于没保护，所以单独验。
    run_case "auth_r${r}"  bash scripts/test_auth.sh
done

echo
echo "============================================================"
echo " 汇总"
echo "============================================================"
printf " 通过 %d 项 / 失败 %d 项\n" "$PASS" "$FAIL"
if [ "$FAIL" -gt 0 ]; then
    printf " 失败用例: %s\n" "${FAILED_CASES[*]}"
fi

echo
echo " 遗留进程检查："
for pat in "mock_skills_nod" "scheduler_node" "lease_server" "executor_node" "compiler_node" "eval_node"; do
    # pgrep -c 无匹配时会打印 0 并返回 1，不要再 `|| echo 0`，否则会输出两行 0
    n=$(pgrep -cx "$pat" 2>/dev/null)
    [ -z "$n" ] && n=0
    printf "   %-18s %s\n" "$pat" "$n"
done

echo
echo " 日志目录: $OUT"
[ "$FAIL" -eq 0 ] && exit 0 || exit 1
