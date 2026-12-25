"""MVP-0 一键启动：技能服务器 + 编译器 + 执行器 + 租约 + 物体世界。

用法：
  ros2 launch etos_bringup mvp0.launch.py
  ros2 launch etos_bringup mvp0.launch.py mode:=llm
  ros2 launch etos_bringup mvp0.launch.py auth_token:=        # 关闭鉴权（仅限开发）
"""

import os

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node


def generate_launch_description() -> LaunchDescription:
    share = get_package_share_directory("etos_bringup")
    params = os.path.join(share, "config", "mvp0.yaml")

    robot_id = LaunchConfiguration("robot_id")
    auth_token = LaunchConfiguration("auth_token")
    mode = LaunchConfiguration("mode")

    return LaunchDescription(
        [
            DeclareLaunchArgument("robot_id", default_value="robot_a"),
            DeclareLaunchArgument(
                "mode", default_value="template", description="template | llm"
            ),
            # 鉴权：所有节点共享同一个令牌。留空 = 关闭鉴权（仅限开发/演示）。
            # 生产部署必须显式配置（见文档「鉴权」一节）。
            DeclareLaunchArgument(
                "auth_token", default_value="etos-demo-token-2026",
                description="节点间共享的鉴权令牌；留空则关闭鉴权",
            ),
            Node(
                # 单机栈也要租约服务：epoch 只能有一个来源，执行器会向它申请。
                package="etos_lease",
                executable="lease_server",
                name="etos_lease",
                output="screen",
                parameters=[{"auth_token": auth_token}],
            ),
            Node(
                # 物体世界状态：grasp 前要申请持有权，release 后交还
                package="etos_world",
                executable="world_server",
                name="etos_world",
                output="screen",
                # 世界模型要显式声明演示会用到的物体；没声明的物体
                # 会让 grasp 拿不到持有权（unknown_object）而拒绝执行。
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
                parameters=[params, {"mode": mode}],
            ),
            Node(
                package="etos_executor",
                executable="executor_node",
                name="etos_executor",
                output="screen",
                parameters=[{"auth_token": auth_token}, params],
            ),
        ]
    )
