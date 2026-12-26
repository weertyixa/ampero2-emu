cmake_minimum_required(VERSION 3.16)
project(ampero2_mcu LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

# Locate Python Unicorn package include/lib automatically
if(NOT DEFINED UNICORN_DIR)
    execute_process(
        COMMAND python -c "import unicorn, pathlib; print(pathlib.Path(unicorn.__file__).parent)"
        OUTPUT_VARIABLE UNICORN_DIR
        OUTPUT_STRIP_TRAILING_WHITESPACE
    )
endif()

add_library(ampero2_mcu SHARED ampero2_mcu.cpp)
target_include_directories(ampero2_mcu PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}" "${UNICORN_DIR}/include")
target_link_libraries(ampero2_mcu PRIVATE "${UNICORN_DIR}/lib/unicorn.lib")
target_compile_definitions(ampero2_mcu PRIVATE AMPERO2_MCU_EXPORTS NOMINMAX)
if(MSVC)
    target_compile_options(ampero2_mcu PRIVATE /O2 /EHsc /W3 /MD)
endif()
