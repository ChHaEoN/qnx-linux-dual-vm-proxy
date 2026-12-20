# CMakeLists.txt -- the C++ base, sdvcpp (sdv/cpp; the cpp-rewrite plan's CPP-0)
#
# One static library every later C++ binary of the Orin's side links, libsdvcpp.a: the strict JSON reader and the compact
# writer, sha256, Python's str operations the ports' messages need, the runner, the guarded read, the non-blocking flock,
# the JSONL log, vhal_form's serial_kind and vhal_orin's four checks, and the kuksa.val.v2 client (gRPC C++ over
# proto/val.proto and proto/types.proto, compiled here by the build image's protoc and grpc_cpp_plugin). Built only in a
# container of the toolchain build image (Dockerfile.build) by build_image.py, which passes each target's sources digest.
#
# Each binary links one clock object beside the library (CPP.O11 (a)): clock_real for the deployed binary, clock_virtual
# for its -test variant; the library holds neither, and the two link maps (-Wl,-Map) show which object each binary has.
#
# Flags are ctlcpp's (sdv/ctlcpp/CMakeLists.txt): -O2, every warning an error, no contraction of floating-point
# operations, no CPU-model flag (the binaries run on any core of their arch). A build type would add flags of its own, so none is
# taken. The generated protobuf and gRPC code is compiled with the same -O2 -ffp-contract=off but not under -Werror (it is
# protoc's code, not the project's), and its headers are included as system headers. libstdc++ and libgcc are linked
# statically, and so is every library pkg-config names for grpc++ and protobuf (gRPC, upb, address_sorting, protobuf,
# Abseil, RE2, OpenSSL, zlib and c-ares, whose archive is libcares_static.a), each by its archive's name, inside one link
# group: a binary needs glibc and its loader only (build_image.py's check_elf reads NEEDED).
cmake_minimum_required(VERSION 3.22)
project(sdvcpp LANGUAGES CXX)

if(CMAKE_BUILD_TYPE)
  message(FATAL_ERROR "sdvcpp takes no CMAKE_BUILD_TYPE (got ${CMAKE_BUILD_TYPE}): its flags are its own")
endif()

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(SDVCPP_FLAGS -O2 -Wall -Wextra -Werror -ffp-contract=off)

find_program(PROTOC protoc REQUIRED)
find_program(GRPC_CPP_PLUGIN grpc_cpp_plugin REQUIRED)
find_program(PKG_CONFIG pkg-config REQUIRED)

# --- the static link line: pkg-config's libraries for grpc++ and protobuf, each by its archive --------------------------
execute_process(COMMAND ${PKG_CONFIG} --static --libs-only-l grpc++ protobuf
                OUTPUT_VARIABLE _pc_libs OUTPUT_STRIP_TRAILING_WHITESPACE RESULT_VARIABLE _pc_rc)
if(NOT _pc_rc EQUAL 0)
  message(FATAL_ERROR "pkg-config knows no grpc++ or protobuf: not the build image")
endif()
separate_arguments(_pc_libs UNIX_COMMAND "${_pc_libs}")
set(SDVCPP_STATIC_LIBS "")
foreach(_f IN LISTS _pc_libs)
  if(_f MATCHES "^-l(.+)$")
    set(_n "${CMAKE_MATCH_1}")
    if(_n STREQUAL "cares")
      set(_a "-l:libcares_static.a")
    elseif(_n STREQUAL "atomic")
      set(_a "-l:libatomic.a")
    elseif(_n MATCHES "^(dl|rt|pthread|m)$")
      set(_a "")                                 # in glibc's libc since 2.34
    else()
      set(_a "-l:lib${_n}.a")
    endif()
    if(_a AND NOT _a IN_LIST SDVCPP_STATIC_LIBS)
      list(APPEND SDVCPP_STATIC_LIBS "${_a}")
    endif()
  endif()
endforeach()

# --- the kuksa.val.v2 API, compiled from proto/ ---------------------------------------------------------------------------
set(_gen ${CMAKE_BINARY_DIR}/gen)
set(_in ${CMAKE_BINARY_DIR}/proto/kuksa/val/v2)
file(MAKE_DIRECTORY ${_gen} ${_in})
configure_file(${CMAKE_SOURCE_DIR}/proto/types.proto ${_in}/types.proto COPYONLY)
configure_file(${CMAKE_SOURCE_DIR}/proto/val.proto ${_in}/val.proto COPYONLY)
set(_gen_src ${_gen}/kuksa/val/v2/types.pb.cc ${_gen}/kuksa/val/v2/val.pb.cc ${_gen}/kuksa/val/v2/val.grpc.pb.cc)
add_custom_command(
  OUTPUT ${_gen_src} ${_gen}/kuksa/val/v2/types.pb.h ${_gen}/kuksa/val/v2/val.pb.h ${_gen}/kuksa/val/v2/val.grpc.pb.h
  COMMAND ${PROTOC} -I ${CMAKE_BINARY_DIR}/proto --cpp_out=${_gen} kuksa/val/v2/types.proto kuksa/val/v2/val.proto
  COMMAND ${PROTOC} -I ${CMAKE_BINARY_DIR}/proto --grpc_out=${_gen} --plugin=protoc-gen-grpc=${GRPC_CPP_PLUGIN} kuksa/val/v2/val.proto
  DEPENDS ${_in}/types.proto ${_in}/val.proto
  COMMENT "protoc: kuksa.val.v2")
add_library(sdvcpp_proto OBJECT ${_gen_src})
target_compile_options(sdvcpp_proto PRIVATE -O2 -ffp-contract=off)
target_include_directories(sdvcpp_proto SYSTEM PUBLIC ${_gen})

# --- the library and the clock objects ------------------------------------------------------------------------------------
add_library(sdvcpp STATIC
  lib/json.cpp lib/sha256.cpp lib/text.cpp lib/run.cpp lib/fs.cpp lib/vhal.cpp lib/kuksa.cpp
  $<TARGET_OBJECTS:sdvcpp_proto>)
target_compile_options(sdvcpp PRIVATE ${SDVCPP_FLAGS})
target_include_directories(sdvcpp PUBLIC ${CMAKE_SOURCE_DIR}/lib/include)
target_include_directories(sdvcpp SYSTEM PRIVATE ${_gen})

add_library(sdvcpp_clock_real OBJECT lib/clock_real.cpp)
add_library(sdvcpp_clock_virtual OBJECT lib/clock_virtual.cpp)
foreach(_c sdvcpp_clock_real sdvcpp_clock_virtual)
  target_compile_options(${_c} PRIVATE ${SDVCPP_FLAGS})
  target_include_directories(${_c} PRIVATE ${CMAKE_SOURCE_DIR}/lib/include)
endforeach()

# --- each target and its -test variant -----------------------------------------------------------------------------------
# sdvcpp_target(<name> SOURCES <file>...) defines one target: the deployed binary <name> (the real clock) and
# <name>-test (the virtual clock), each with its link map <name>.map and <name>-test.map, both from one object library
# of SOURCES (relative to the directory of the file that calls it), compiled with SDVCPP_FLAGS and SDVCPP_SOURCES, the
# target's sources digest, which --sources prints; they include lib/include, the caller's directory and protoc's
# headers, and link as above. build_image.py passes -DSDVCPP_SOURCES_<name>=<digest> for each target it builds: a target given none is not
# defined, so a build of any subset of the targets configures; one given anything but a digest stops.
function(sdvcpp_target name)
  cmake_parse_arguments(PARSE_ARGV 1 _st "" "" "SOURCES")
  if(_st_UNPARSED_ARGUMENTS OR NOT _st_SOURCES)
    message(FATAL_ERROR "sdvcpp_target(${name} SOURCES <file>...) takes its sources and nothing else")
  endif()
  if(NOT DEFINED SDVCPP_SOURCES_${name})
    return()
  endif()
  if(NOT SDVCPP_SOURCES_${name} MATCHES "^[0-9a-f]+$")
    message(FATAL_ERROR "SDVCPP_SOURCES_${name} names no sources digest: build with sdv/cpp/build_image.py")
  endif()
  set(_srcs "")
  foreach(_s IN LISTS _st_SOURCES)
    if(NOT IS_ABSOLUTE "${_s}")
      set(_s "${CMAKE_CURRENT_LIST_DIR}/${_s}")
    endif()
    list(APPEND _srcs "${_s}")
  endforeach()
  add_library(${name}_main OBJECT ${_srcs})             # one object set for both variants: their maps load the same
  target_compile_options(${name}_main PRIVATE ${SDVCPP_FLAGS})
  target_compile_definitions(${name}_main PRIVATE "SDVCPP_SOURCES=\"${SDVCPP_SOURCES_${name}}\"")
  target_include_directories(${name}_main PRIVATE ${CMAKE_SOURCE_DIR}/lib/include ${CMAKE_CURRENT_LIST_DIR})
  target_include_directories(${name}_main SYSTEM PRIVATE ${CMAKE_BINARY_DIR}/gen)
  add_dependencies(${name}_main sdvcpp_proto)          # protoc's headers are made before any source that includes them
  foreach(_v ${name} ${name}-test)
    if(_v STREQUAL name)
      set(_clock $<TARGET_OBJECTS:sdvcpp_clock_real>)
    else()
      set(_clock $<TARGET_OBJECTS:sdvcpp_clock_virtual>)
    endif()
    add_executable(${_v} $<TARGET_OBJECTS:${name}_main> ${_clock})
    target_link_options(${_v} PRIVATE -static-libstdc++ -static-libgcc -pthread -Wl,--as-needed "-Wl,-Map=${CMAKE_BINARY_DIR}/${_v}.map")
    target_link_libraries(${_v} PRIVATE sdvcpp "-Wl,--start-group" ${SDVCPP_STATIC_LIBS} "-Wl,--end-group")
  endforeach()
endfunction()

# CPP-0's own targets.
sdvcpp_target(sdvcpp_selftest SOURCES src/sdvcpp_selftest.cpp)
sdvcpp_target(sdvcpp_vectors SOURCES src/sdvcpp_vectors.cpp)

# --- each package's targets: sdv/cpp/<pkg>/targets.cmake, the directories in sorted order -----------------------------
# A package directory holds targets.json (its target names, read by build_image.py) and targets.cmake, which calls
# sdvcpp_target once for each of them and does nothing else (README.md, "Package targets"). Each is included in a
# function's scope, so a variable it sets reaches no other fragment. A package touches no line of this file.
function(sdvcpp_package _pkg)
  include(${CMAKE_SOURCE_DIR}/${_pkg}/targets.cmake)
endfunction()
file(GLOB _pkgs LIST_DIRECTORIES true RELATIVE ${CMAKE_SOURCE_DIR} ${CMAKE_SOURCE_DIR}/*)
list(SORT _pkgs)
foreach(_pkg IN LISTS _pkgs)
  if(NOT _pkg MATCHES "^(lib|proto|src)$" AND EXISTS ${CMAKE_SOURCE_DIR}/${_pkg}/targets.cmake)
    sdvcpp_package(${_pkg})
  endif()
endforeach()
