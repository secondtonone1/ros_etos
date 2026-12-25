#!/bin/bash
# 统一环境清理：任何测试/演示脚本**起栈之前**都应当调用一次 clean_env。
#
# 为什么需要它（同一个坑踩过三次）：
#   1. 残留的 lease_server 抢答 /acquire_lease -> epoch 乱序、复核报 unknown
#   2. 22 个残留 ROS 进程 -> m4 卡死超时（表现为"compiler 不输出"，其实是图不健康）
#   3. /dev/shm 里的 fastrtps 段残留 -> 节点起了但互相看不见
#      （ros2 CLI 卡住、ros2 node list 返回 0）
#
# 用法：
#   . "$(dirname "${BASH_SOURCE[0]}")/lib_clean.sh"
#   clean_env
#
# 注意：脚本里**不要**写 pkill -f "ros2 launch xxx" ——那条命令自己的命令行
# 也含这个字符串，会把脚本自己杀掉。本文件用括号技巧 "ros2 [l]aunch" 规避。

# 鉴权令牌：launch 默认 etos-demo-token-2026（见 mvp0.launch.py）。
# 手工调租约/物体服务的 6 个入口（申请/续租/复核/释放/物体申请/释放）必须带上它，
# 否则一律被拒——鉴权上线后 run_m2 / test_* 曾经因此静默失效（lease_id 为空）。
ETOS_TOKEN=${ETOS_TOKEN:-etos-demo-token-2026}
export ETOS_TOKEN

clean_env() {
  for n in mock_skills_nod scheduler_node lease_server compiler_node \
           executor_node world_server eval_node viz_node rviz2 \
           robot_state_publisher; do
    pkill -9 -x "$n" 2>/dev/null
  done

  # launch 本体：模式里写 [l]aunch，own cmdline 不含字面量 launch
  pkill -9 -f "ros2 [l]aunch etos_bringup" 2>/dev/null

  # ros2 daemon 有时会缓存住旧图，导致新节点"看得见但调不通"
  timeout -k 2 5 ros2 daemon stop >/dev/null 2>&1

  # 陈旧 DDS 共享内存段（只清 fastrtps 前缀，不动别的程序）
  rm -f /dev/shm/fastrtps_* 2>/dev/null

  sleep 2

  local left
  left=$(pgrep -c -f 'mock_skills_nod|scheduler_node|lease_server|compiler_node|executor_node|world_server' 2>/dev/null || true)
  if [ "${left:-0}" -gt 0 ]; then
    echo "  [clean_env] 警告：仍有 ${left} 个残留 ROS 进程（继续尝试）"
    for n in mock_skills_nod scheduler_node lease_server compiler_node executor_node world_server; do
      pkill -9 -x "$n" 2>/dev/null
    done
    sleep 1
  fi
  return 0
}

# 脚本收尾用：停掉本项目启动的所有节点（比各脚本各自 pkill 更全，含 world_server/rviz2），
# 再停 launch 本体。13 个脚本原先各自复制了一份几乎一样的 cleanup —— 统一到这里。
cleanup() {
  local ws
  ws=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
  for n in mock_skills_nod scheduler_node lease_server executor_node compiler_node \
           eval_node viz_node world_server rviz2 robot_state_publisher; do
    pkill -x "$n" 2>/dev/null
  done
  # Python 节点由解释器启动，命令行以 /usr/bin/python3 开头，按这个锚点匹配
  pkill -f "^/usr/bin/python3 $ws/etos_compiler/lib/etos_compiler/compiler_node" 2>/dev/null
  pkill -f "^/usr/bin/python3 $ws/etos_eval/lib/etos_eval/eval_node" 2>/dev/null
  pkill -f "^/usr/bin/python3 $ws/etos_viz/lib/etos_viz/viz_node" 2>/dev/null
  # launch 本体：括号技巧，防 pkill -f 自杀
  pkill -f "ros2 [l]aunch etos_bringup" 2>/dev/null
  return 0
}

# 杀掉某台车的技能节点（模拟"机器人中途失联"）。
# 命令行形如：mock_skills_node --ros-args -r __node:=skills -r __ns:=/robot_b ...
# 中间必须用 .* 跳过；$r 保持字面量，避免 pkill 匹配到调用它的脚本自己。
kill_robot() {
  pkill -f "mock_skills_node.*__ns:=/$1" 2>/dev/null
}
