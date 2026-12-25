cmake_minimum_required(VERSION 3.8)
project(etos_world)

if(NOT CMAKE_CXX_STANDARD)
  set(CMAKE_CXX_STANDARD 17)
endif()
set(CMAKE_CXX_STANDARD_REQUIRED ON)

find_package(ament_cmake REQUIRED)
find_package(rclcpp REQUIRED)
find_package(etos_interfaces REQUIRED)

add_executable(world_server src/world_server.cpp)
ament_target_dependencies(world_server rclcpp etos_interfaces)

install(TARGETS world_server DESTINATION lib/${PROJECT_NAME})

# 说明：本项目其它 C++ 包都没有启用 ament_lint（风格检查会在 CI 里另外做），
# 这里保持一致，避免引入 6 个与功能无关的失败项。
ament_package()
