"""M3 一键启动：3 台机器人 + 租约服务端 + 编译器 + 调度器 + 物体世界。

三台车故意配置不同，用来演示"能力约束 + 距离/电量代价"如何影响分配：
  robot_a  位于 (0,0)  电量 0.95  全技能
  robot_b  位于 (5,0)  电量 0.70  全技能
  robot_c  位于 (2,6)  电量 0.55  没有机械臂（disable_skills=grasp,release）

用法：
  ros2 launch etos_bringup m3.launch.py
  ros2 launch etos_bringup m3.launch.py auth_token:=            # 关闭鉴权（仅限开发）
"""

import os

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node

POSE_TABLE = "home:0,0;door:8,0;table:2,3;room_a:2,2;room_b:6,2;room_c:4,6"

ROBOTS = [
    ("robot_a", "0,0", 0.95, ""),
    ("robot_b", "5,0", 0.70, ""),
    ("robot_c", "2,6", 0.55, "grasp,release"),
]


def generate_launch_description() -> LaunchDescription:
    mode = LaunchConfiguration("mode")
    auth_token = LaunchConfiguration("auth_token")
    lease_ttl = LaunchConfiguration("lease_ttl_sec")
    # llm.yaml 提供端点/模型；后面的字典再覆盖 mode（launch 参数优先级更高）
    llm_yaml = os.path.join(
        get_package_share_directory("etos_bringup"), "config", "llm.yaml"
    )
    actions = [
        DeclareLaunchArgument(
            "mode", default_value="template", description="template | llm"
        ),
        # 鉴权：三台车 + 服务端共享同一个令牌。留空 = 关闭鉴权（仅限开发/演示）。
        # 生产部署必须显式配置（见文档「鉴权」一节）。
        DeclareLaunchArgument(
            "auth_token", default_value="etos-demo-token-2026",
            description="节点间共享的鉴权令牌；留空则关闭鉴权",
        ),
        # 租约与物体持有权的有效期。调小它（例如 6.0）可以在测试里快速观察
        # "持有者失联 -> 物体掉落 -> 别的车重规划去把它拿起来"。
        DeclareLaunchArgument(
            "lease_ttl_sec", default_value="60.0",
            description="租约与物体持有权有效期（秒）",
        ),
    ]

    for robot_id, pose, battery, disabled in ROBOTS:
        actions.append(
            Node(
                package="etos_skill",
                executable="mock_skills_node",
                namespace=robot_id,
                name="skills",
                output="screen",
                parameters=[
                    {"auth_token": auth_token},
                    {
                        "robot_id": robot_id,
                        "sim_pose": pose,
                        "battery": battery,
                        "pose_table": POSE_TABLE,
                        # 相对名 -> /robot_x/execute_skill，避免多机之间的名字冲突
                        "action_name": "execute_skill",
                        "bid_service_name": "request_bid",
                        # 多机必须用命名空间相对名，否则三台车往同一话题发会混叠
                        "manifest_topic": "manifest",
                        "lock_topic": "locks",
                        "disable_skills": disabled,
                        # 导航 10 步 × 250ms ≈ 2.75s，便于在巡检中途注入故障
                        "nav_step_ms": 250,
                    },
                ],
            )
        )

    actions += [
        Node(
            # 物体世界状态：物体是有位置的全局资源（谁拿着、掉在哪）。
            # 必须放在循环**外面** —— 插进 for 循环会起 N 个世界服务，
            # 多个实例各持一份状态，物体归属就会分裂（踩过同类坑）。
            package="etos_world",
            executable="world_server",
            name="etos_world",
            output="screen",
            parameters=[
                {"auth_token": auth_token},
                {"pose_table": POSE_TABLE, "initial_objects": "box:red:table"},
            ],
        ),
        Node(
            package="etos_lease",
            executable="lease_server",
            name="etos_lease",
            output="screen",
            parameters=[
                {"auth_token": auth_token},
                # 2.5s 在单机跑 3 车 + eval + viz 时会误判死亡（CPU 抖动导致回调延迟），
                # 实测过连环 lease_denied。放宽到 6s：仍远小于任务周期，但不会被抖动误伤。
                {"heartbeat_timeout_sec": 6.0},
            ],
        ),
        Node(
            package="etos_compiler",
            executable="compiler_node",
            name="etos_compiler",
            output="screen",
            # 编译期按能力超集(robot_a)校验，具体分配给谁由拍卖决定
            parameters=[
                llm_yaml,
                {"mode": mode, "robot_id": "robot_a", "multi_robot": True},
            ],
        ),
        Node(
            package="etos_scheduler",
            executable="scheduler_node",
            name="etos_scheduler",
            output="screen",
            parameters=[
                {"auth_token": auth_token},
                # 与租约服务端保持一致，否则两边判死时间不同步
                {"skill_timeout_sec": 5.0, "max_reassign": 2,
                 "heartbeat_timeout_sec": 6.0,
                 "lease_ttl_sec": lease_ttl},
            ],
        ),
    ]

    return LaunchDescription(actions)
