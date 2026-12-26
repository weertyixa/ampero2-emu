cmake_minimum_required(VERSION 3.16)
project(ampero2_ble LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

add_library(ampero2_ble SHARED
    ampero2_ble.cpp
)

target_compile_definitions(ampero2_ble PRIVATE
    AMPERO2_BLE_EXPORTS
    NOMINMAX
    WIN32_LEAN_AND_MEAN
    _CRT_SECURE_NO_WARNINGS
)

if(MSVC)
    target_link_libraries(ampero2_ble PRIVATE windowsapp ole32 runtimeobject)
    target_compile_options(ampero2_ble PRIVATE /O2 /EHsc /W3 /bigobj)
endif()
