cmake_minimum_required(VERSION 3.16)
project(ampero2_dsp LANGUAGES C CXX)

set(CMAKE_C_STANDARD 11)
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

# Project root is two levels above emu/dsp_engine
get_filename_component(AMPERO_ROOT "${CMAKE_CURRENT_SOURCE_DIR}/../.." ABSOLUTE)
set(DUBSHIFT_DIR "${AMPERO_ROOT}/ref/dubshift-sdk")

# dubshift_adapters.c wraps all 26 unmodified C modules in namespaces on MSVC (/TP / CXX)
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/src/dubshift_adapters.c" PROPERTIES
    LANGUAGE CXX
)

add_library(ampero2_dsp SHARED
    src/dsp_engine.cpp
    src/asio_host.cpp
    src/dubshift_adapters.c
    src/ir_convolver.cpp
    src/nam_engine.cpp
    src/extra_fx.cpp
)

target_compile_definitions(ampero2_dsp PRIVATE
    AMPERO_DSP_EXPORTS
    _CRT_SECURE_NO_WARNINGS
)

target_include_directories(ampero2_dsp PRIVATE
    "${CMAKE_CURRENT_SOURCE_DIR}/src"
    "${DUBSHIFT_DIR}"
    "${DUBSHIFT_DIR}/include"
    "${DUBSHIFT_DIR}/targets/host"
)

if(MSVC)
    target_link_libraries(ampero2_dsp PRIVATE ole32 user32 advapi32)
    target_compile_options(ampero2_dsp PRIVATE
        /O2
        /fp:fast
        /EHsc
        /W3
        /wd4244
        /wd4267
        /wd4305
        /wd4996
    )
    set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/src/dubshift_adapters.c" PROPERTIES
        COMPILE_OPTIONS "/TP"
    )
else()
    target_compile_options(ampero2_dsp PRIVATE
        -O3
        -ffast-math
        -Wall
        -Wno-unused-function
    )
endif()

set_target_properties(ampero2_dsp PROPERTIES
    RUNTIME_OUTPUT_DIRECTORY "${CMAKE_CURRENT_BINARY_DIR}"
    LIBRARY_OUTPUT_DIRECTORY "${CMAKE_CURRENT_BINARY_DIR}"
    ARCHIVE_OUTPUT_DIRECTORY "${CMAKE_CURRENT_BINARY_DIR}"
)
