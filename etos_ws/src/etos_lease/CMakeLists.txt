cmake_minimum_required(VERSION 3.8)
project(etos_lease)

if(NOT CMAKE_CXX_STANDARD)
  set(CMAKE_CXX_STANDARD 17)
endif()
if(CMAKE_COMPILER_IS_GNUCXX OR CMAKE_CXX_COMPILER_ID MATCHES "Clang")
  add_compile_options(-Wall -Wextra -Wpedantic)
endif()

find_package(ament_cmake REQUIRED)
find_package(rclcpp REQUIRED)
find_package(etos_interfaces REQUIRED)

add_executable(lease_server src/lease_server.cpp)
ament_target_dependencies(lease_server rclcpp etos_interfaces)

install(TARGETS lease_server
  RUNTIME DESTINATION lib/${PROJECT_NAME}
)

ament_package()
