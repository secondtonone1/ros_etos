"""可视化一键启动：RViz + 标记发布节点。

单独起，不塞进 m3.launch：
  - 老师可以在演示中途才打开可视化，或者关掉它省 CPU
  - 它只订阅不改控制，挂了也不影响系统

用法：
  ros2 launch etos_bringup viz.launch.py            # 起 RViz
  ros2 launch etos_bringup viz.launch.py use_rviz:=false   # 只要标记节点
"""

import os

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument
from launch.conditions import IfCondition
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node

# 必须和 m3.launch.py 里的 POSE_TABLE 保持一致
POSE_TABLE = "home:0,0;door:8,0;table:2,3;room_a:2,2;room_b:6,2;room_c:4,6"


def generate_launch_description() -> LaunchDescription:
    share = get_package_share_directory("etos_bringup")
    rviz_cfg = os.path.join(share, "rviz", "etos.rviz")
    use_rviz = LaunchConfiguration("use_rviz")

    return LaunchDescription(
        [
            DeclareLaunchArgument("use_rviz", default_value="true"),
            Node(
                package="etos_viz",
                executable="viz_node",
                name="etos_viz",
                output="screen",
                parameters=[{"pose_table": POSE_TABLE, "frame_id": "map"}],
            ),
            Node(
                package="rviz2",
                executable="rviz2",
                name="rviz2",
                output="screen",
                arguments=["-d", rviz_cfg],
                condition=IfCondition(use_rviz),
            ),
        ]
    )
