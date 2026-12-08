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

# RetroAchievements: the same vendored xeRAbora/rcheevos engine the desktop
# runs (build/build_achievements.py), as a program the app starts. Its HTTPS
# goes through the app (http_relay.c) instead of libcurl.
set(RA ${CMAKE_CURRENT_SOURCE_DIR}/../../../../../vendor/retroachievements)
set(RC ${RA}/rcheevos)
set(XC ${RA}/xerabora/client/src)
file(GLOB RA_RHASH ${RC}/src/rhash/*.c)
add_executable(ps2ra
    http_relay.c
    ${XC}/diag.c ${XC}/main.c ${XC}/badge_data.c ${XC}/config.c ${XC}/console.c
    ${XC}/patch_data.c ${XC}/patches.c
    ${XC}/discord.c ${XC}/follow.c ${XC}/log.c ${XC}/platform.c ${XC}/ra.c
    ${XC}/raweb.c ${XC}/snapshot.c ${XC}/sound.c ${XC}/sounds_data.c
    ${XC}/ui_page.c ${XC}/watchlist.c ${XC}/webui.c
    ${RC}/src/rcheevos/alloc.c ${RC}/src/rcheevos/condition.c ${RC}/src/rcheevos/condset.c
    ${RC}/src/rcheevos/consoleinfo.c ${RC}/src/rcheevos/format.c ${RC}/src/rcheevos/lboard.c
    ${RC}/src/rcheevos/memref.c ${RC}/src/rcheevos/operand.c ${RC}/src/rcheevos/richpresence.c
    ${RC}/src/rcheevos/runtime.c ${RC}/src/rcheevos/runtime_progress.c ${RC}/src/rcheevos/trigger.c
    ${RC}/src/rcheevos/value.c
    ${RC}/src/rapi/rc_api_common.c ${RC}/src/rapi/rc_api_editor.c ${RC}/src/rapi/rc_api_info.c
    ${RC}/src/rapi/rc_api_runtime.c ${RC}/src/rapi/rc_api_user.c
    ${RC}/src/rc_client.c ${RC}/src/rc_compat.c ${RC}/src/rc_util.c ${RC}/src/rc_version.c
    ${RA_RHASH})
target_include_directories(ps2ra PRIVATE
    ${XC} ${RC}/include ${RC}/src ${RC}/src/rcheevos ${RC}/src/rapi ${RA}/xerabora/protocol)
target_compile_definitions(ps2ra PRIVATE
    XERABORA_VERSION="0.1.0-alpha.16+ps2servers.ran2")
set_target_properties(ps2ra PROPERTIES C_STANDARD 99 C_EXTENSIONS ON)
target_link_libraries(ps2ra PRIVATE m)
if(ANDROID)
    # Android only lets an app run a program it shipped as lib*.so in its
    # native library folder, so the engine is packaged under that name.
    set_target_properties(ps2ra PROPERTIES
        OUTPUT_NAME "libps2ra.so"
        RUNTIME_OUTPUT_DIRECTORY ${CMAKE_LIBRARY_OUTPUT_DIRECTORY})
else()
    find_package(Threads REQUIRED)
    target_link_libraries(ps2ra PRIVATE Threads::Threads)
endif()
