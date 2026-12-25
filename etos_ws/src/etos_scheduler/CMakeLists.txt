cmake_minimum_required(VERSION 3.8)
project(etos_scheduler)

if(NOT CMAKE_CXX_STANDARD)
  set(CMAKE_CXX_STANDARD 17)
endif()
if(CMAKE_COMPILER_IS_GNUCXX OR CMAKE_CXX_COMPILER_ID MATCHES "Clang")
  add_compile_options(-Wall -Wextra -Wpedantic)
endif()

find_package(ament_cmake REQUIRED)
find_package(rclcpp REQUIRED)
find_package(rclcpp_action REQUIRED)
find_package(etos_interfaces REQUIRED)

add_executable(scheduler_node src/scheduler_node.cpp)
ament_target_dependencies(scheduler_node rclcpp rclcpp_action etos_interfaces)

install(TARGETS scheduler_node
  RUNTIME DESTINATION lib/${PROJECT_NAME}
)

ament_package()
