cmake_minimum_required(VERSION 3.8)
project(etos_skill)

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

# 资源管理器：纯 std，不依赖 ROS，因此可以被 gtest 单独测
add_library(resource_manager SHARED src/resource_manager.cpp)
target_include_directories(resource_manager PUBLIC
  $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>
  $<INSTALL_INTERFACE:include>
)

# 技能服务器骨架：学生实现自己的技能包时只依赖它
add_library(skill_server SHARED src/skill_server.cpp)
target_link_libraries(skill_server resource_manager)
ament_target_dependencies(skill_server rclcpp rclcpp_action etos_interfaces)

# 示例实现：5 个 mock 技能，学生照着改成真机调用
add_executable(mock_skills_node src/mock_skills_node.cpp)
target_link_libraries(mock_skills_node skill_server)
ament_target_dependencies(mock_skills_node rclcpp rclcpp_action etos_interfaces)

install(TARGETS resource_manager skill_server mock_skills_node
  ARCHIVE DESTINATION lib
  LIBRARY DESTINATION lib
  RUNTIME DESTINATION lib/${PROJECT_NAME}
)
install(DIRECTORY include/ DESTINATION include)

if(BUILD_TESTING)
  find_package(ament_cmake_gtest REQUIRED)
  ament_add_gtest(test_resource_manager test/test_resource_manager.cpp)
  if(TARGET test_resource_manager)
    target_link_libraries(test_resource_manager resource_manager)
  endif()
endif()

ament_export_include_directories(include)
ament_export_libraries(resource_manager skill_server)
ament_export_dependencies(rclcpp rclcpp_action etos_interfaces)
ament_package()
