#!/bin/bash
# N 轮压测 + 聚合报告。
#
#   ROUNDS=3 bash scripts/stress.sh
#   ROUNDS=10 bash scripts/stress.sh          # 想攒够统计意义就多跑几轮
#
# 每轮都跑一次完整五幕演示（含杀车故障注入），各自独立目录，
# 最后把 N 轮**原始样本池化**重算分位数（而不是对各轮 P95 取平均）。
cd ~/workspace/etos_ws || exit 1
source install/setup.bash

ROUNDS=${ROUNDS:-3}
BASE=${ETOS_STRESS_DIR:-/tmp/etos_stress}
CASE_TIMEOUT=${CASE_TIMEOUT:-480}

echo "============================================================"
echo " 多轮压测：$ROUNDS 轮，每轮一次完整演示（AUTO 模式）"
echo " 输出目录：$BASE"
echo "============================================================"

rm -rf "$BASE"
mkdir -p "$BASE"

FAILED=0
for i in $(seq 1 "$ROUNDS"); do
    echo
    echo "---------- 第 $i / $ROUNDS 轮 ----------"
    START=$(date +%s)
    ETOS_RUN_DIR="$BASE/r$i" VIZ=1 RVIZ=0 AUTO=1 \
        timeout "$CASE_TIMEOUT" bash scripts/demo.sh > "$BASE/r$i.log" 2>&1
    RC=$?
    END=$(date +%s)
    T=$((END - START))

    RESULT=$(sed 's/\x1b\[[0-9;]*m//g' "$BASE/r$i.log" | grep -a "演示自检结果" | tail -1)
    echo "  $RESULT   （耗时 ${T}s, exit=$RC）"
    case "$RESULT" in
        *"失败 0 项"*) : ;;
        *) FAILED=$((FAILED + 1)) ;;
    esac

    # 每轮之间清干净：残留进程会让下一轮的 DDS / 租约表脏掉
    pkill -x mock_skills_nod 2>/dev/null
    pkill -x scheduler_node  2>/dev/null
    pkill -x lease_server    2>/dev/null
    pkill -x compiler_node   2>/dev/null
    pkill -x executor_node   2>/dev/null
    pkill -x eval_node       2>/dev/null
    sleep 2
done

echo
echo "============================================================"
echo " 汇总（样本池化）"
echo "============================================================"
python3 scripts/stress_report.py --runs-dir "$BASE" --out "$BASE/stress_report.md"

echo
echo "自检失败轮数：$FAILED / $ROUNDS"
echo "报告：$BASE/stress_report.md"
[ "$FAILED" -eq 0 ] || exit 1
