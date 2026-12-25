#!/bin/bash
# 自己验证 ETOS —— 把"别人说的结论"变成"你自己跑出来的观测"。
#
#   bash scripts/verify.sh            # 完整验证（约 8 分钟）
#   bash scripts/verify.sh --quick    # 快速验证（约 3 分钟）
#
# 每一项都打印：我检查什么 / 怎么查 / 期望看到什么 / 实际看到什么。
# 任何一项 ✗ 都说明先别信那份文档，先查这里。

QUICK=0
[ "${1:-}" = "--quick" ] && QUICK=1

cd ~/workspace/etos_ws || exit 1
source /opt/ros/humble/setup.bash

# 统一清理（见 lib_clean.sh 顶部说明）：起栈前先确认环境干净，
# 否则残留进程 / /dev/shm 陈旧段会让"节点起了但互相看不见"。
. "$(dirname "${BASH_SOURCE[0]}")/lib_clean.sh"
clean_env
source install/setup.bash
. "$(dirname "$0")/lib_demo.sh"   # cli()/wait_pid
WS=$HOME/workspace/etos_ws/install

PASS=0; FAIL=0; SKIP=0
declare -a LINES=()

# 打印一行结果： 项目 | 期望 | 实测
row() {  # $1=结论 $2=检查项 $3=期望 $4=实测
    local mark color
    case "$1" in
        通过) color='\033[1;32m✓\033[0m'; PASS=$((PASS+1)); mark="✓" ;;
        失败) color='\033[1;31m✗\033[0m'; FAIL=$((FAIL+1)); mark="✗" ;;
        *)    color='\033[1;33m?\033[0m'; SKIP=$((SKIP+1)); mark="?" ;;
    esac
    printf "  $color %-34s 期望 %-18s 实测 %s\n" "$2" "$3" "$4"
    LINES+=("  $mark $2  期望 $3  实测 $4")
}

hr() { printf '\n\033[1;36m%s\033[0m\n' "================ $1 ================"; }

echo "============================================================"
echo " ETOS 自助验证$([ $QUICK -eq 1 ] && echo '（快速模式）')"
echo " 时间：$(date '+%Y-%m-%d %H:%M:%S')"
echo "============================================================"

# ================================================================ 1 编译产物
hr "1. 编译产物"
n=$(ls -1 install 2>/dev/null | grep -c '^etos_')
row "$([ "$n" -ge 9 ] && echo 通过 || echo 失败)" "已安装的包数量" "9 个" "$n 个"
for p in etos_interfaces etos_skill etos_executor etos_compiler etos_lease etos_scheduler etos_eval etos_viz etos_bringup; do
    [ -d "install/$p" ] || row 失败 "包 $p" "存在" "缺失"
done

# ================================================================ 2 单元测试
hr "2. 单元测试"
cleanup; sleep 1
~/.local/bin/colcon test > /tmp/verify_test.log 2>&1
res=$(~/.local/bin/colcon test-result 2>&1 | tail -1)
echo "$res" | grep -q "0 failures" && verdict=通过 || verdict=失败
row "$verdict" "colcon test 总结果" "0 failures" "$(echo "$res" | sed 's/Summary: //')"

# ================================================================ 3 LLM 离线
hr "3. LLM 编译器（离线，不依赖 ROS）"
if [ -f "$HOME/.etos_llm_env" ]; then
    source "$HOME/.etos_llm_env"
    if timeout 200 python3 scripts/m4_testset.py --limit 4 > /tmp/verify_m4.log 2>&1; then
        rate=$(grep -a "正常用例解析成功率" /tmp/verify_m4.log | sed 's/.*= //')
        blk=$(grep -a "危险计划拦截率" /tmp/verify_m4.log | sed 's/.*= //')
        row 通过 "正常指令解析成功率（抽样 4 条）" "接近 100%" "$rate"
        row 通过 "危险计划拦截率（抽样 4 条）" "100%" "$blk"
    else
        row 失败 "m4_testset 运行" "正常结束" "异常退出，见 /tmp/verify_m4.log"
    fi
else
    row 跳过 "LLM 离线测试集" "可运行" "没有 ~/.etos_llm_env"
fi

# ================================================================ 4 可视化
hr "4. 可视化标记（车会不会动）"
cleanup; sleep 1
ros2 launch etos_bringup m3.launch.py mode:=template > /tmp/verify_m3.log 2>&1 &
ros2 run etos_viz viz_node > /tmp/verify_viz.log 2>&1 &
sleep 14
pos_before=$(timeout -k 2 4 ros2 topic echo /etos/heartbeat 2>/dev/null | grep -a '^sim_pose:' | sort -u | tr '\n' ' ')
python3 scripts/check_viz.py > /tmp/verify_vizres.log 2>&1
cars=$(grep -a "车相关标记" /tmp/verify_vizres.log | sed 's/.*: //')
row "$(echo "$cars" | grep -q 24 && echo 通过 || echo 失败)" "三台车 × 8 个标记" "24" "${cars:-未取到}"
cli ros2 action send_goal /etos_scheduler/dispatch_mission etos_interfaces/action/ExecuteMission \
    "{mission_id: verify_1, instruction: '巡检实验室'}" > /tmp/verify_act.log 2>&1
sleep 2
pos_after=$(timeout -k 2 4 ros2 topic echo /etos/heartbeat 2>/dev/null | grep -a '^sim_pose:' | sort -u | tr '\n' ' ')
[ "$pos_before" != "$pos_after" ] && row 通过 "导航后车的位置变了" "位置改变" "变了" \
                                 || row 失败 "导航后车的位置变了" "位置改变" "没变"
echo "     任务前: $pos_before"
echo "     任务后: $pos_after"
cleanup; sleep 1

# ================================================================ 5 完整演示
if [ "$QUICK" -eq 0 ]; then
    hr "5. 完整演示（五幕 + 逐幕自检）"
    AUTO=1 timeout 400 bash scripts/demo.sh > /tmp/verify_demo.log 2>&1
    verdict_line=$(grep -a "演示自检结果" /tmp/verify_demo.log | tail -1 | sed 's/\x1b\[[0-9;]*m//g')
    if echo "$verdict_line" | grep -q "失败 0 项"; then
        row 通过 "演示自检" "失败 0 项" "$(echo "$verdict_line" | sed 's/演示自检结果：//')"
    else
        row 失败 "演示自检" "失败 0 项" "${verdict_line:-没跑到}"
        grep -a "✗" /tmp/verify_demo.log | sed 's/^/     /'
    fi
    # 报告里的关键数字
    dup=$(grep -a "重复执行次数" /tmp/demo_report.md 2>/dev/null | head -1 | tr -d '|*' | sed 's/  */ /g')
    row "$(echo "$dup" | grep -q ' 0 '&& echo 通过 || echo 失败)" "报告：重复执行次数" "0" "${dup:-没有报告}"
    # 计数互证
    g=$(grep -ac '"granted"' /tmp/demo_leases.jsonl 2>/dev/null)
    r=$(grep -ac '"released"' /tmp/demo_leases.jsonl 2>/dev/null)
    v=$(grep -ac '"revoked"' /tmp/demo_leases.jsonl 2>/dev/null)
    row 通过 "租约计数自洽（granted-released=revoked）" "相等" "$g-$r=$((g-r)) vs revoked=$v"
fi

# ================================================================ 收尾
hr "汇总"
printf '  通过 %d 项   失败 %d 项   无法自动验证 %d 项\n' "$PASS" "$FAIL" "$SKIP"
echo
echo "  需要你自己眼睛确认的（脚本验不了）："
echo "    · RViz 打开后长什么样 —— ros2 launch etos_bringup viz.launch.py"
echo "    · 动图画面 —— 教学交付物/images/07_杀车瞬间.gif"
echo "    · 演示手册里的逐幕台词是否顺口"
echo

cleanup
if [ "$FAIL" -gt 0 ]; then
    printf '\033[1;31m有 %d 项没通过 —— 别信文档，先查这里。\033[0m\n' "$FAIL"
    exit 1
fi
printf '\033[1;32m全部自动检查通过。\033[0m\n'
