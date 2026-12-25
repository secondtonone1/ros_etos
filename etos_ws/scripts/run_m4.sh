#!/bin/bash
# M4 验收：LLM 编译器（真实端点）
cd ~/workspace/etos_ws || exit 1
source install/setup.bash
. "$(dirname "$0")/lib_demo.sh"   # cli()/wait_pid

# 统一清理（见 lib_clean.sh 顶部说明）：起栈前先确认环境干净，
# 否则残留进程 / /dev/shm 陈旧段会让"节点起了但互相看不见"。
. "$(dirname "${BASH_SOURCE[0]}")/lib_clean.sh"
clean_env

WS=$HOME/workspace/etos_ws/install
cleanup
sleep 1

# 本机密钥/端点：优先用 ~/.etos_llm_env（与 demo/regression 一致），
# 这样 llm.yaml 里可以放心留空端点。
if [ -f "$HOME/.etos_llm_env" ]; then
    # shellcheck disable=SC1091
    . "$HOME/.etos_llm_env"
fi

if [ -z "$OPENAI_API_KEY" ]; then
    echo "缺少 OPENAI_API_KEY，先 export 再跑"
    exit 2
fi

ros2 launch etos_bringup m4.launch.py > /tmp/etos_m4.log 2>&1 &
LPID=$!
sleep 12

MISSION=etos_interfaces/action/ExecuteMission

run_case() {
    local id=$1
    local text=$2
    echo "---------- 用例 $id：$text ----------"
    timeout -k 5 120 ros2 action send_goal /etos_executor/execute_mission $MISSION \
        "{mission_id: $id, instruction: '$text'}" 2>&1 \
        | grep -aE "success:|report_json|status:" | tail -3
    echo
}

run_case m4_ok "把红色箱子搬到门口"
run_case m4_nonsense "帮我倒杯咖啡"
run_case m4_semantic "导航到楼顶"

echo "########## 编译器日志（模式 / 耗时 / 拒绝原因）##########"
grep -aE "LLM 编译耗时|编译成功|计划被校验器拒绝|回退" /tmp/etos_m4.log | tail -14

echo
echo "########## 三此调用的编译模式 ##########"
grep -a "编译成功" /tmp/etos_m4.log | tail -5

kill -INT "$LPID" 2>/dev/null
sleep 3
cleanup
