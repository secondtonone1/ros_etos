#!/bin/bash
# 上课前自检（30 秒）。演示翻车大多不是代码问题，是环境和残留。
#
#   bash scripts/preflight.sh
#
# 退出码 0 = 可以上台；非 0 = 有硬性问题。

WS=$HOME/workspace/etos_ws
cd "$WS" || { echo "✗ 找不到 $WS"; exit 1; }
source install/setup.bash 2>/dev/null

FAIL=0
ok()   { printf '  \033[1;32m✓\033[0m %s\n' "$1"; }
warn() { printf '  \033[1;33m!\033[0m %s\n' "$1"; }
bad()  { printf '  \033[1;31m✗\033[0m %s\n' "$1"; FAIL=$((FAIL+1)); }

echo "============================================================"
echo " ETOS 上课前自检"
echo "============================================================"

echo
echo "[1] 编译产物"
n=$(ls -1 install 2>/dev/null | grep -c '^etos_')
[ "$n" -ge 10 ] && ok "10 个包已安装（实际 $n）" || bad "安装包数不足（$n），先跑 colcon build"

echo
echo "[2] 残留进程（会抢话题/抢服务，必须清干净）"
leftover=0
for p in mock_skills_nod scheduler_node lease_server executor_node compiler_node eval_node viz_node world_server; do
    c=$(pgrep -cx "$p" 2>/dev/null); [ -z "$c" ] && c=0
    [ "$c" -ne 0 ] && { warn "$p 还有 $c 个在跑"; leftover=$((leftover+1)); }
done
[ "$leftover" -eq 0 ] && ok "没有残留进程"

echo
echo "[3] LLM 网关"
if [ -f "$HOME/.etos_llm_env" ]; then
    source "$HOME/.etos_llm_env"
    if [ -n "${OPENAI_API_KEY:-}" ]; then
        if timeout 25 python3 scripts/check_llm.py > /tmp/preflight_llm.log 2>&1; then
            ok "LLM 可用（演示会走 llm 模式）"
        else
            warn "LLM 不可用 —— 演示会自动降级为 template 模式（可用，但没有'大模型'的亮点）"
            grep -aE "失败|HTTP|缺少" /tmp/preflight_llm.log | head -2 | sed 's/^/      /'
        fi
    else
        warn "~/.etos_llm_env 里没有 OPENAI_API_KEY"
    fi
else
    warn "没有 ~/.etos_llm_env —— 只能用 template 模式"
fi

echo
echo "[4] 可视化"
if [ -f install/etos_bringup/share/etos_bringup/rviz/etos.rviz ]; then
    ok "RViz 配置存在"
else
    bad "缺 rviz/etos.rviz"
fi
# 演示第 1 步靠记录器写的 poses 文件判心跳；旧版 etos_eval 不写这个文件，
# 会导致"凭空少一台机器人"（真实踩过）。这里提前拦下。
if python3 -c "import sys, etos_eval.eval_node as m; sys.exit(0 if 'poses_file' in open(m.__file__, encoding='utf-8').read() else 1)" 2>/dev/null; then
    ok "etos_eval 是新版（支持位姿记录）"
else
    bad "etos_eval 是旧版（缺 poses_file），演示第 1 步会漏心跳 —— colcon build --packages-select etos_eval"
fi
# 物体世界：三幕演示的第三幕、"箱子跟着车走"都依赖它（含物体状态记录）
if [ -x install/etos_world/lib/etos_world/world_server ]; then
    ok "etos_world（物体世界状态）已安装"
else
    bad "缺 world_server —— 箱子不会被拿起/放下 —— colcon build --packages-select etos_world"
fi
if python3 -c "import sys, etos_eval.eval_node as m; sys.exit(0 if 'objects_file' in open(m.__file__, encoding='utf-8').read() else 1)" 2>/dev/null; then
    ok "etos_eval 记录物体状态（objects_file）"
else
    bad "etos_eval 缺 objects_file，回放里不会有箱子 —— colcon build --packages-select etos_eval"
fi
if [ -n "${DISPLAY:-}" ]; then
    ok "有图形界面（DISPLAY=$DISPLAY），可以开 RViz"
else
    warn "当前没有 DISPLAY —— RViz 打不开，请用 VIZ=0 或换到桌面终端"
fi

echo
echo "[5] 磁盘与内存"
avail=$(df -h "$WS" | awk 'NR==2 {print $4}')
mem=$(free -h | awk 'NR==2 {print $7}')
ok "磁盘可用 $avail，内存可用 $mem"

echo
echo "[6] 脚本齐全"
for s in demo.sh demo_story.sh run_mvp0.sh run_m2.sh run_m3.sh run_m4.sh run_m5.sh \
         regression.sh test_object_world.sh test_carrier_failover.sh \
         test_auth.sh test_fail_closed.sh test_renew.sh; do
    [ -x "scripts/$s" ] || [ -f "scripts/$s" ] && ok "$s" || bad "$s 缺失"
done

echo
echo "============================================================"
if [ "$FAIL" -eq 0 ]; then
    printf '\033[1;32m自检通过。\033[0m 先排练一遍：AUTO=1 bash scripts/demo.sh\n'
    exit 0
fi
printf '\033[1;31m有 %d 项硬性问题，先修。\033[0m\n' "$FAIL"
exit 1
