cmake_minimum_required(VERSION 3.22)
project(ps2chd C)

# The CHD decoder is libchdr, at the commit build/build_libchdr.py pins for the
# desktop packages, so a CHD reads the same on a phone as on a PC.
include(FetchContent)
FetchContent_Declare(libchdr
    GIT_REPOSITORY https://github.com/rtissera/libchdr.git
    GIT_TAG 04a177ee3cea055d93da2d5839d3413168837c6f)
FetchContent_GetProperties(libchdr)
if(NOT libchdr_POPULATED)
    FetchContent_Populate(libchdr)
endif()

add_library(ps2chd SHARED chd_jni.c ${libchdr_SOURCE_DIR}/unity.c)
target_include_directories(ps2chd PRIVATE
    ${libchdr_SOURCE_DIR}
    ${libchdr_SOURCE_DIR}/include
    ${libchdr_SOURCE_DIR}/deps/lzma-25.01/include
    ${libchdr_SOURCE_DIR}/deps/miniz-3.1.1
    ${libchdr_SOURCE_DIR}/deps/zstd-1.5.7)
# The same output options as the desktop build: raw 2352-byte sectors and subcode.
target_compile_definitions(ps2chd PRIVATE
    WANT_RAW_DATA_SECTOR=1 WANT_SUBCODE=1 VERIFY_BLOCK_CRC=1 Z7_ST)
set_target_properties(ps2chd PROPERTIES C_VISIBILITY_PRESET hidden)

if(NOT ANDROID)
    # Host build, used only to run the JNI layer under the unit tests.
    find_package(JNI REQUIRED)
    target_include_directories(ps2chd PRIVATE ${JNI_INCLUDE_DIRS})
endif()
