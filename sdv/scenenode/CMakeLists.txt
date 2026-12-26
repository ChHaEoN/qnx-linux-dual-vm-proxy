# CMakeLists.txt -- sdv_scenenode (sdv/scenenode): the QM feed's live sender, one rclcpp node over sdv/cpp/scene's scene_core,
# sdv_drive_node, the ROS half of the engagement and takeover producer, and sdv_backup_node, the cluster's backup source from the topics.
#
# Built by colcon inside the sdv-scenenode image (Dockerfile, build_image.py), never in the tree: build_image.py stages
# scene_core and the four sdvcpp sources the node needs under cpp/, as they lie in sdv/cpp. The flags are sdv/cpp's: no build
# type, -O2, every warning an error, no contraction into fused multiply-adds.
cmake_minimum_required(VERSION 3.22)
project(sdv_scenenode CXX)

find_package(ament_cmake REQUIRED)
find_package(Threads REQUIRED)
find_package(rclcpp REQUIRED)
find_package(nav_msgs REQUIRED)
find_package(autoware_adapi_v1_msgs REQUIRED)
find_package(autoware_internal_msgs REQUIRED)
find_package(autoware_perception_msgs REQUIRED)
find_package(autoware_planning_msgs REQUIRED)
find_package(autoware_vehicle_msgs REQUIRED)
find_package(rosgraph_msgs REQUIRED)

if(CMAKE_BUILD_TYPE)
  message(FATAL_ERROR "sdv_scenenode takes no CMAKE_BUILD_TYPE (got ${CMAKE_BUILD_TYPE}): its flags are its own")
endif()
if(NOT SDV_SCENENODE_SOURCES MATCHES "^[0-9a-f]+$")
  message(FATAL_ERROR "SDV_SCENENODE_SOURCES names no sources digest: build with sdv/scenenode/build_image.py")
endif()

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

add_executable(sdv_scene_node
  src/sdv_scene_node.cpp
  cpp/scene/scene_core.cpp
  cpp/lib/clock_real.cpp cpp/lib/fs.cpp cpp/lib/json.cpp cpp/lib/sha256.cpp)
target_include_directories(sdv_scene_node PRIVATE cpp/scene cpp/lib/include)
target_compile_options(sdv_scene_node PRIVATE -O2 -Wall -Wextra -Werror -ffp-contract=off)
target_compile_definitions(sdv_scene_node PRIVATE "SDV_SCENENODE_SOURCES=\"${SDV_SCENENODE_SOURCES}\"")
target_link_libraries(sdv_scene_node PRIVATE Threads::Threads rclcpp::rclcpp ${nav_msgs_TARGETS} ${autoware_adapi_v1_msgs_TARGETS}
  ${autoware_internal_msgs_TARGETS} ${autoware_perception_msgs_TARGETS} ${autoware_planning_msgs_TARGETS} ${rosgraph_msgs_TARGETS})

add_executable(sdv_drive_node src/sdv_drive_node.cpp cpp/lib/clock_real.cpp)
target_include_directories(sdv_drive_node PRIVATE cpp/drivestate cpp/lib/include)
target_compile_options(sdv_drive_node PRIVATE -O2 -Wall -Wextra -Werror -ffp-contract=off)
target_compile_definitions(sdv_drive_node PRIVATE "SDV_SCENENODE_SOURCES=\"${SDV_SCENENODE_SOURCES}\"")
target_link_libraries(sdv_drive_node PRIVATE rclcpp::rclcpp ${autoware_adapi_v1_msgs_TARGETS} ${autoware_vehicle_msgs_TARGETS})

add_executable(sdv_backup_node src/sdv_backup_node.cpp cpp/clbackup/clbackup_core.cpp cpp/lib/clock_real.cpp)
target_include_directories(sdv_backup_node PRIVATE cpp/clbackup cpp/lib/include)
target_compile_options(sdv_backup_node PRIVATE -O2 -Wall -Wextra -Werror -ffp-contract=off)
target_compile_definitions(sdv_backup_node PRIVATE "SDV_SCENENODE_SOURCES=\"${SDV_SCENENODE_SOURCES}\"")
target_link_libraries(sdv_backup_node PRIVATE rclcpp::rclcpp ${autoware_vehicle_msgs_TARGETS})
install(TARGETS sdv_scene_node sdv_drive_node sdv_backup_node DESTINATION lib/${PROJECT_NAME})

ament_package()
