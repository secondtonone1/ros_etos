#!/bin/bash
# 偶发丢 action 结果：对照实验驱动
#
# 用法：bash tools/flake_driver.sh <轮数> <每轮 goal 数>
# 测试矩阵：CLI vs rclpy 客户端 × 有/无负载 × fastrtps / cyclonedds
# 判据：结果超时次数（CLI 侧 = `timeout N` 被杀，rc=124）

# 注意：不要 set -u —— ROS 的 setup.bash 会引用未定义的变量
# （实测：`set -u` + source setup.bash → "AMENT_TRACE_SETUP_FILES: unbound variable"）
WS=$HOME/workspace/etos_ws
cd "$WS" || exit 1
source /opt/ros/humble/setup.bash
source install/setup.bash

N=${2:-30}
ROUNDS=${1:-1}
ACTION=/flake_test
CLI_TIMEOUT=10

run_batch() {
  local tag=$1
  echo
  echo "================ $tag ================"
  # 1) rclpy 客户端（带结果超时）
  python3 tools/flake_client.py --n "$N" --timeout "$CLI_TIMEOUT" > /tmp/flake_py.log 2>&1
  local rc=$?
  grep -aE "=== rclpy|N=|延迟" /tmp/flake_py.log | sed 's/^/  /'
  [ $rc -ne 0 ] && echo "  ⚠ rclpy 批次有失败"

  # 2) rclpy 客户端 + 负载
  python3 tools/flake_client.py --n "$N" --timeout "$CLI_TIMEOUT" --load > /tmp/flake_py_load.log 2>&1
  grep -aE "=== rclpy|N=|延迟" /tmp/flake_py_load.log | sed 's/^/  /'

  # 3) CLI（裸 ros2 action send_goal，用 timeout 包一层当"结果超时"）
  local cli_timeout=0 cli_ok=0
  for i in $(seq 1 "$N"); do
    timeout "$CLI_TIMEOUT" ros2 action send_goal "$ACTION" etos_interfaces/action/ExecuteSkill \
      "{robot_id: robot_x, skill_name: noop}" > "/tmp/flake_cli_$i.log" 2>&1
    rc=$?
    if [ $rc -eq 124 ]; then
      cli_timeout=$((cli_timeout + 1))
      echo "  [cli $i] ✗ 超时被杀（CLI 没收到结果）"
    elif grep -aq "SUCCEEDED" "/tmp/flake_cli_$i.log"; then
      cli_ok=$((cli_ok + 1))
    else
      echo "  [cli $i] ? rc=$rc 输出异常"
    fi
  done
  echo "  CLI: N=$N  收到结果=$cli_ok  结果超时=$cli_timeout"
}

for r in $(seq 1 "$ROUNDS"); do
  echo
  echo "############ 第 $r 轮 ############"
  for rmw in rmw_fastrtps_cpp rmw_cyclonedds_cpp; do
    export RMW_IMPLEMENTATION=$rmw
    echo
    echo "======== rmw=$rmw ========"
    # 起哑服务端
    python3 tools/flake_server.py --action "$ACTION" > /tmp/flake_server.log 2>&1 &
    SPID=$!
    sleep 4
    if ! grep -aq "就绪" /tmp/flake_server.log; then
      echo "  ! 服务端没起来："; tail -5 /tmp/flake_server.log; kill $SPID 2>/dev/null; continue
    fi
    run_batch "rmw=$rmw  客户端对照"
    kill -INT $SPID 2>/dev/null
    wait $SPID 2>/dev/null
    sleep 2
  done
done
echo
echo "实验结束（服务端收到的 goal 数见 /tmp/flake_server.log 每次重写）"
