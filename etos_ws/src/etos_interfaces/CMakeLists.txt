cmake_minimum_required(VERSION 3.8)
project(etos_interfaces)

find_package(ament_cmake REQUIRED)
find_package(rosidl_default_generators REQUIRED)
find_package(builtin_interfaces REQUIRED)

rosidl_generate_interfaces(${PROJECT_NAME}
  "msg/SkillManifest.msg"
  "msg/SkillManifestArray.msg"
  "msg/TaskNode.msg"
  "msg/TaskGraph.msg"
  "msg/MissionEvent.msg"
  "msg/ResourceState.msg"
  "msg/RobotStatus.msg"
  "msg/LeaseEvent.msg"
  "msg/ObjectState.msg"
  "action/ExecuteSkill.action"
  "action/ExecuteMission.action"
  "srv/CompileMission.srv"
  "srv/RequestBid.srv"
  "srv/AcquireLease.srv"
  "srv/ReleaseLease.srv"
  "srv/QueryLeases.srv"
  "srv/ValidateLease.srv"
  "srv/RenewLease.srv"
  "srv/AcquireObject.srv"
  "srv/ReleaseObject.srv"
  "srv/QueryObject.srv"
  DEPENDENCIES builtin_interfaces
)

# 纯头文件的 C++ 工具（JSON 转义）。所有 C++ 包都依赖本包，
# 放在这里就不必再单独建一个工具包。
install(DIRECTORY include/ DESTINATION include)
ament_export_include_directories(include)

ament_export_dependencies(rosidl_default_runtime)
ament_package()
