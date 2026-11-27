cmake_minimum_required(VERSION 3.18)
project(freerunescape VERSION 0.3.0 LANGUAGES C CXX)

option(FREERUNESCAPE_BUILD_TESTS "Build freerunescape C11/C++17 and Python tests" ON)

add_library(freerunescape STATIC
  src/frs_collision.c
  src/frs_combat.c
  src/frs_varstore.c
  src/frs_world.c
  src/frs_world_graph.c
  src/frs_vec_env.c
)

add_library(freerunescape::freerunescape ALIAS freerunescape)

set_target_properties(freerunescape PROPERTIES
  C_STANDARD 11
  C_STANDARD_REQUIRED ON
  C_EXTENSIONS OFF
  POSITION_INDEPENDENT_CODE ON
)

target_compile_options(freerunescape PRIVATE -Wall -Wextra -Werror)

target_include_directories(freerunescape
  PUBLIC
    $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>
    $<INSTALL_INTERFACE:include>
  PRIVATE
    ${CMAKE_CURRENT_SOURCE_DIR}/src
)

if (UNIX)
  find_package(Threads REQUIRED)
  target_link_libraries(freerunescape PUBLIC m Threads::Threads)
endif()

if (FREERUNESCAPE_BUILD_TESTS)
  enable_testing()

  add_executable(test_c11_abi tests/test_c11_abi.c)
  target_link_libraries(test_c11_abi PRIVATE freerunescape)
  set_target_properties(test_c11_abi PROPERTIES
    C_STANDARD 11
    C_STANDARD_REQUIRED ON
    C_EXTENSIONS OFF
  )
  target_compile_options(test_c11_abi PRIVATE -Wall -Wextra -Werror)
  add_test(NAME test_c11_abi COMMAND test_c11_abi)

  add_executable(test_cxx17_abi tests/test_cxx17_abi.cpp)
  target_link_libraries(test_cxx17_abi PRIVATE freerunescape)
  target_compile_features(test_cxx17_abi PRIVATE cxx_std_17)
  target_compile_options(test_cxx17_abi PRIVATE -Wall -Wextra -Werror -fno-exceptions -fno-rtti)
  add_test(NAME test_cxx17_abi COMMAND test_cxx17_abi)

  find_package(Python3 COMPONENTS Interpreter)
  if (Python3_FOUND)
    add_test(
      NAME test_python_suite
      COMMAND ${Python3_EXECUTABLE} -m unittest discover -s ${CMAKE_CURRENT_SOURCE_DIR}/tests -p "test_*.py" -v
    )
    add_test(
      NAME test_twin_self_test
      COMMAND ${Python3_EXECUTABLE} ${CMAKE_CURRENT_SOURCE_DIR}/twin/freerunescape-twin self-test
    )
  endif()
endif()
