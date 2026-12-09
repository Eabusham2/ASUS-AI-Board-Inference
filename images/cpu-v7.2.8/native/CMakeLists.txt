cmake_minimum_required(VERSION 3.16)
project(bonsai_npu_paths LANGUAGES CXX)

include(GNUInstallDirs)
find_package(Threads REQUIRED)

option(BONSAI_NPU_STUB_BACKEND
       "Build CPU reference/test plumbing; never reports NPU execution" OFF)
set(BONSAI_SYNAP_ROOT "" CACHE PATH "Prefix containing matching Astra SyNAP headers and libraries")
set(BONSAI_TIMVX_ROOT "" CACHE PATH "Prefix containing the SyNAP-enabled TIM-VX installation")

add_library(bonsai_npu_bridge SHARED bridge.cpp)
target_compile_features(bonsai_npu_bridge PUBLIC cxx_std_17)
target_include_directories(bonsai_npu_bridge PUBLIC
    $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}>
    $<INSTALL_INTERFACE:${CMAKE_INSTALL_INCLUDEDIR}>)
target_link_libraries(bonsai_npu_bridge PRIVATE Threads::Threads ${CMAKE_DL_LIBS})
set_target_properties(bonsai_npu_bridge PROPERTIES
    POSITION_INDEPENDENT_CODE ON
    OUTPUT_NAME bonsai_npu_bridge
    PUBLIC_HEADER bonsai_npu_bridge.h
    INSTALL_RPATH "$ORIGIN")

if(BONSAI_NPU_STUB_BACKEND)
    target_compile_definitions(bonsai_npu_bridge PUBLIC BONSAI_NPU_STUB_BACKEND=1)
    message(STATUS "Bonsai stub backend: CPU reference checks only; NPU execution unavailable")
else()
    find_path(BONSAI_TIMVX_INCLUDE_DIR tim/vx/context.h
        HINTS "${BONSAI_TIMVX_ROOT}" "${BONSAI_SYNAP_ROOT}"
        PATH_SUFFIXES include)
    find_path(BONSAI_OVXLIB_INCLUDE_DIR interface/ops.def
        HINTS "${BONSAI_SYNAP_ROOT}" "${BONSAI_TIMVX_ROOT}"
        PATH_SUFFIXES include/ovxlib ovxlib)
    find_library(BONSAI_TIMVX_LIBRARY NAMES tim-vx
        HINTS "${BONSAI_TIMVX_ROOT}" "${BONSAI_SYNAP_ROOT}"
        PATH_SUFFIXES lib lib64)
    foreach(component IN ITEMS ovxlib synapnb ebg_utils)
        string(TOUPPER "${component}" upper_component)
        find_library(BONSAI_${upper_component}_LIBRARY NAMES "${component}"
            HINTS "${BONSAI_SYNAP_ROOT}" "${BONSAI_TIMVX_ROOT}"
            PATH_SUFFIXES lib lib64)
    endforeach()
    foreach(required IN ITEMS BONSAI_TIMVX_INCLUDE_DIR BONSAI_OVXLIB_INCLUDE_DIR
            BONSAI_TIMVX_LIBRARY BONSAI_OVXLIB_LIBRARY BONSAI_SYNAPNB_LIBRARY
            BONSAI_EBG_UTILS_LIBRARY)
        if(NOT ${required})
            message(FATAL_ERROR "Missing ${required}. Build the pinned SyNAP-enabled TIM-VX SDK described in BUILD.md, or explicitly select BONSAI_NPU_STUB_BACKEND for reference tests.")
        endif()
    endforeach()

    target_include_directories(bonsai_npu_bridge SYSTEM PRIVATE
        "${BONSAI_TIMVX_INCLUDE_DIR}" "${BONSAI_OVXLIB_INCLUDE_DIR}")
    target_link_libraries(bonsai_npu_bridge PRIVATE
        "${BONSAI_TIMVX_LIBRARY}" "${BONSAI_OVXLIB_LIBRARY}"
        "${BONSAI_SYNAPNB_LIBRARY}" "${BONSAI_EBG_UTILS_LIBRARY}")

    # The pinned TIM-VX build defines optional-op macros from its OVXLIB
    # manifest but does not export them with installed headers. Mirror that
    # manifest so public headers such as cumsum.h expose the compiled classes.
    file(STRINGS "${BONSAI_OVXLIB_INCLUDE_DIR}/interface/ops.def" op_manifest
        REGEX "^[ \t]*DEF_OP\\([A-Za-z0-9_]+\\)")
    foreach(op_line IN LISTS op_manifest)
        string(REGEX MATCH "DEF_OP\\(([A-Za-z0-9_]+)\\)" unused_match "${op_line}")
        target_compile_definitions(bonsai_npu_bridge PRIVATE "VSI_FEAT_OP_${CMAKE_MATCH_1}=1")
    endforeach()
    target_compile_definitions(bonsai_npu_bridge PRIVATE TIM_VX_ENABLE_SYNAP=1)
endif()

add_executable(bonsai-npu-path-test path_test.cpp)
target_link_libraries(bonsai-npu-path-test PRIVATE bonsai_npu_bridge Threads::Threads)
set_target_properties(bonsai-npu-path-test PROPERTIES
    INSTALL_RPATH "$ORIGIN/../${CMAKE_INSTALL_LIBDIR};$ORIGIN")

install(TARGETS bonsai_npu_bridge bonsai-npu-path-test
    LIBRARY DESTINATION ${CMAKE_INSTALL_LIBDIR}
    RUNTIME DESTINATION ${CMAKE_INSTALL_BINDIR}
    PUBLIC_HEADER DESTINATION ${CMAKE_INSTALL_INCLUDEDIR})

# Hardware execution is intentionally not registered as a CTest/build step.
# NPU correctness and timing checks run only through the on-device tester.
