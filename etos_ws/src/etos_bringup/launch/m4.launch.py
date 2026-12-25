"""M4 一键启动：LLM 编译器 + 单机执行栈 + 租约 + 物体世界。

与 mvp0 的区别只有一个：编译器跑在 llm 模式。
用法（密钥必须先在环境里）：

  export OPENAI_API_KEY='tk-...'
  ros2 launch etos_bringup m4.launch.py

观察点：
  - 编译耗时（VM 上单轮约 6s）
  - graph.compiler_mode：llm / template_fallback / template
  - 校验器是否拦下 LLM 的非法计划
"""

import os

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node


def generate_launch_description() -> LaunchDescription:
    share = get_package_share_directory("etos_bringup")
    base_params = os.path.join(share, "config", "mvp0.yaml")
    llm_params = os.path.join(share, "config", "llm.yaml")

    robot_id = LaunchConfiguration("robot_id")
    auth_token = LaunchConfiguration("auth_token")

    return LaunchDescription(
        [
            DeclareLaunchArgument("robot_id", default_value="robot_a"),
            # 鉴权：所有节点共享同一个令牌。留空 = 关闭鉴权（仅限开发/演示）。
            DeclareLaunchArgument(
                "auth_token", default_value="etos-demo-token-2026",
                description="节点间共享的鉴权令牌；留空则关闭鉴权",
            ),
            Node(
                # 租约服务是 epoch 的唯一来源，单机栈也必须起
                package="etos_lease",
                executable="lease_server",
                name="etos_lease",
                output="screen",
                parameters=[{"auth_token": auth_token}],
            ),
            Node(
                # 物体世界状态：物体是有位置的全局资源
                package="etos_world",
                executable="world_server",
                name="etos_world",
                output="screen",
                # 显式声明演示用到的物体（未声明的物体拿不到持有权）
                parameters=[
                    {"auth_token": auth_token},
                    {"initial_objects": "box:red:table"},
                ],
            ),
            Node(
                package="etos_skill",
                executable="mock_skills_node",
                name="mock_skills",
                output="screen",
                parameters=[
                    {"auth_token": auth_token},
                    {"robot_id": robot_id},
                ],
            ),
            Node(
                package="etos_compiler",
                executable="compiler_node",
                name="etos_compiler",
                output="screen",
                # 后一个文件覆盖前一个：llm.yaml 把 mode 改成 llm
                parameters=[base_params, llm_params],
            ),
            Node(
                package="etos_executor",
                executable="executor_node",
                name="etos_executor",
                output="screen",
                parameters=[{"auth_token": auth_token}, base_params],
            ),
        ]
    )
