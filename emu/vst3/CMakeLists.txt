cmake_minimum_required(VERSION 3.16)
project(AmperoII_VST3 LANGUAGES C CXX)

set(CMAKE_C_STANDARD 11)
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

get_filename_component(AMPERO_ROOT "${CMAKE_CURRENT_SOURCE_DIR}/../.." ABSOLUTE)
set(DSP_SRC_DIR "${AMPERO_ROOT}/emu/dsp_engine/src")
set(DUBSHIFT_DIR "${AMPERO_ROOT}/ref/dubshift-sdk")

set_source_files_properties("${DSP_SRC_DIR}/dubshift_adapters.c" PROPERTIES
    LANGUAGE CXX
)

add_library(AmperoII MODULE
    ampero2_vst3.cpp
    "${DSP_SRC_DIR}/dsp_engine.cpp"
    "${DSP_SRC_DIR}/dubshift_adapters.c"
    "${DSP_SRC_DIR}/ir_convolver.cpp"
    "${DSP_SRC_DIR}/nam_engine.cpp"
    "${DSP_SRC_DIR}/extra_fx.cpp"
)

target_compile_definitions(AmperoII PRIVATE
    AMPERO_DSP_EXPORTS
    _CRT_SECURE_NO_WARNINGS
    NOMINMAX
    WIN32_LEAN_AND_MEAN
)

target_include_directories(AmperoII PRIVATE
    "${CMAKE_CURRENT_SOURCE_DIR}"
    "${DSP_SRC_DIR}"
    "${DUBSHIFT_DIR}"
    "${DUBSHIFT_DIR}/include"
    "${DUBSHIFT_DIR}/targets/host"
)

if(MSVC)
    target_link_libraries(AmperoII PRIVATE user32 gdi32 comdlg32 ole32 shell32)
    target_compile_options(AmperoII PRIVATE
        /O2 /fp:fast /EHsc /W3 /wd4244 /wd4267 /wd4305 /wd4996
    )
    set_source_files_properties("${DSP_SRC_DIR}/dubshift_adapters.c" PROPERTIES
        COMPILE_OPTIONS "/TP"
    )
endif()

set_target_properties(AmperoII PROPERTIES
    OUTPUT_NAME "AmperoII"
    SUFFIX ".vst3"
    RUNTIME_OUTPUT_DIRECTORY_RELEASE "${CMAKE_CURRENT_BINARY_DIR}/Release/AmperoII.vst3/Contents/x86_64-win"
    LIBRARY_OUTPUT_DIRECTORY_RELEASE "${CMAKE_CURRENT_BINARY_DIR}/Release/AmperoII.vst3/Contents/x86_64-win"
)
