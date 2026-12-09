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
    set(BONSAI_SDK_LIBRARIES
        "${BONSAI_TIMVX_LIBRARY}" "${BONSAI_OVXLIB_LIBRARY}"
        "${BONSAI_SYNAPNB_LIBRARY}" "${BONSAI_EBG_UTILS_LIBRARY}")
    target_link_libraries(bonsai_npu_bridge PRIVATE ${BONSAI_SDK_LIBRARIES})

    # A shared bridge's PRIVATE dependencies are not part of the executable's
    # link interface. With --as-needed, that leaves libtim-vx's own DT_NEEDED
    # libraries unresolved when the SDK lives outside the system search path.
    # Keep SDK headers private, but propagate the library inputs and Linux
    # link-time search directories to every target consuming this bridge.
    set(BONSAI_SDK_LIBRARY_DIRS)
    foreach(sdk_library IN LISTS BONSAI_SDK_LIBRARIES)
        get_filename_component(sdk_library_dir "${sdk_library}" DIRECTORY)
        list(APPEND BONSAI_SDK_LIBRARY_DIRS "${sdk_library_dir}")
        target_link_libraries(bonsai_npu_bridge INTERFACE "$<LINK_ONLY:${sdk_library}>")
    endforeach()
    list(REMOVE_DUPLICATES BONSAI_SDK_LIBRARY_DIRS)
    if(CMAKE_SYSTEM_NAME STREQUAL "Linux")
        foreach(sdk_library_dir IN LISTS BONSAI_SDK_LIBRARY_DIRS)
            target_link_options(bonsai_npu_bridge PUBLIC
                "LINKER:-rpath-link,${sdk_library_dir}")
        endforeach()
    endif()
    set_property(TARGET bonsai_npu_bridge APPEND PROPERTY
        BUILD_RPATH "${BONSAI_SDK_LIBRARY_DIRS}")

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
if(NOT BONSAI_NPU_STUB_BACKEND)
    set_property(TARGET bonsai-npu-path-test APPEND PROPERTY
        BUILD_RPATH "${BONSAI_SDK_LIBRARY_DIRS}")
endif()

install(TARGETS bonsai_npu_bridge bonsai-npu-path-test
    LIBRARY DESTINATION ${CMAKE_INSTALL_LIBDIR}
    RUNTIME DESTINATION ${CMAKE_INSTALL_BINDIR}
    PUBLIC_HEADER DESTINATION ${CMAKE_INSTALL_INCLUDEDIR})

# Hardware execution is intentionally not registered as a CTest/build step.
# NPU correctness and timing checks run only through the on-device tester.
