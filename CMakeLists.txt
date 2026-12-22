cmake_minimum_required(VERSION 3.21)
project(mew LANGUAGES CXX)

# Google Benchmark builds its own directory as C++17.
set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_POSITION_INDEPENDENT_CODE ON)

if(NOT CMAKE_CONFIGURATION_TYPES AND NOT CMAKE_BUILD_TYPE)
    set(CMAKE_BUILD_TYPE Release)
endif()

# Opt-in, so an isolated package build doesn't overwrite the source root's copy
# with paths into its temporary environment.
option(MEW_SYNC_COMPILE_COMMANDS "Copy compile_commands.json to the source root" OFF)
if(PROJECT_IS_TOP_LEVEL AND MEW_SYNC_COMPILE_COMMANDS)
    set(CMAKE_EXPORT_COMPILE_COMMANDS ON)
    add_custom_target(sync_compile_commands ALL
        COMMAND ${CMAKE_COMMAND} -E copy_if_different
            ${CMAKE_BINARY_DIR}/compile_commands.json
            ${CMAKE_CURRENT_SOURCE_DIR}/compile_commands.json
        BYPRODUCTS ${CMAKE_CURRENT_SOURCE_DIR}/compile_commands.json
        VERBATIM)
endif()

# --- Sanitizers ---------------------------------------------------------------
# pyproject.toml turns these on for MEW_ASAN=1, MEW_UBSAN=1 and MEW_TSAN=1, in
# Debug builds. Directory-level flags also instrument Google Benchmark, and
# nanobind's stub generator reads them off _core to preload the sanitizer.
option(MEW_ASAN "Build with AddressSanitizer" OFF)
option(MEW_UBSAN "Build with UndefinedBehaviorSanitizer" OFF)
option(MEW_TSAN "Build with ThreadSanitizer" OFF)
if(MEW_ASAN AND MEW_TSAN)
    message(FATAL_ERROR "MEW_ASAN and MEW_TSAN are mutually exclusive")
endif()

if(MEW_ASAN)
    add_compile_options(-fsanitize=address -fno-omit-frame-pointer)
    add_link_options(-fsanitize=address)
    # Annotates libstdc++'s std::vector so accesses past size() but within
    # capacity() are caught. libc++ annotates on its own.
    add_compile_definitions(_GLIBCXX_SANITIZE_VECTOR)
endif()
if(MEW_UBSAN)
    # Fail on the first finding rather than let a test pass after undefined
    # behavior. -O1 enables the checks that need the optimizer, such as GCC's
    # object-size, and keeps Debug's assertions.
    add_compile_options(-fsanitize=undefined -fno-sanitize-recover=undefined
                        -fno-omit-frame-pointer -O1)
    add_link_options(-fsanitize=undefined)
endif()
if(MEW_TSAN)
    add_compile_options(-fsanitize=thread -fno-omit-frame-pointer)
    add_link_options(-fsanitize=thread)
endif()

# Bounds-check the standard library (operator[], front() on an empty container,
# ...) in Debug builds. Neither macro changes the ABI.
add_compile_definitions(
    $<$<CONFIG:Debug>:_GLIBCXX_ASSERTIONS>
    $<$<CONFIG:Debug>:_LIBCPP_HARDENING_MODE=_LIBCPP_HARDENING_MODE_DEBUG>)

# --- Python and nanobind ------------------------------------------------------
# SABI is optional so a build outside scikit-build-core, which doesn't define
# SKBUILD_SABI_COMPONENT, falls back to a version-specific module.
find_package(Python 3.11
    REQUIRED COMPONENTS Interpreter Development.Module
    OPTIONAL_COMPONENTS Development.SABIModule)
if(SKBUILD_SABI_COMPONENT AND NOT TARGET Python::SABIModule)
    message(FATAL_ERROR
        "Building a stable-ABI wheel needs Python's SABI development files. "
        "Install them, or clear tool.scikit-build.wheel.py-api.")
endif()

execute_process(
    COMMAND "${Python_EXECUTABLE}" -m nanobind --cmake_dir
    OUTPUT_VARIABLE nanobind_ROOT
    OUTPUT_STRIP_TRAILING_WHITESPACE
    COMMAND_ERROR_IS_FATAL ANY)
find_package(nanobind 3 CONFIG REQUIRED)

# --- Google Benchmark ---------------------------------------------------------
include(FetchContent)

find_package(Git QUIET)
if(NOT Git_FOUND)
    message(FATAL_ERROR "git is required to apply mew's Google Benchmark patches")
endif()

set(_mew_benchmark_default_commit "44fe2bc08fd94dc07c531b8aa8c839e49f1314fc")

# A plain cache default would keep an existing build tree on the old pin after a
# bump. Follow the default unless the cached value was overridden, i.e. differs
# from the default this tree was last configured with.
if(NOT DEFINED MEW_BENCHMARK_COMMIT
   OR MEW_BENCHMARK_COMMIT STREQUAL "${_MEW_BENCHMARK_LAST_DEFAULT_COMMIT}")
    set(MEW_BENCHMARK_COMMIT "${_mew_benchmark_default_commit}"
        CACHE STRING "Google Benchmark commit to fetch" FORCE)
endif()
set(_MEW_BENCHMARK_LAST_DEFAULT_COMMIT "${_mew_benchmark_default_commit}" CACHE INTERNAL "")

set(BENCHMARK_ENABLE_TESTING OFF CACHE BOOL "" FORCE)
set(BENCHMARK_ENABLE_INSTALL OFF CACHE BOOL "" FORCE)
set(BENCHMARK_ENABLE_WERROR OFF CACHE BOOL "" FORCE)

# Applied in name order; later patches build on earlier ones.
file(GLOB MEW_BENCHMARK_PATCHES CONFIGURE_DEPENDS
    "${CMAKE_CURRENT_SOURCE_DIR}/patches/*.patch")
if(NOT MEW_BENCHMARK_PATCHES)
    message(FATAL_ERROR "missing Google Benchmark patches in ${CMAKE_CURRENT_SOURCE_DIR}/patches")
endif()
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS ${MEW_BENCHMARK_PATCHES})

# FetchContent re-runs the patch step only when its command changes, so the
# command carries a hash of the series.
set(_mew_patches_hash "")
foreach(patch IN LISTS MEW_BENCHMARK_PATCHES)
    file(SHA256 "${patch}" _sha)
    string(APPEND _mew_patches_hash "${_sha}")
endforeach()
string(SHA256 _mew_patches_hash "${_mew_patches_hash}")

# UPDATE_DISCONNECTED only checks out a pin the clone already has, and the update
# step would carry patched files across the checkout. On a pin change, reset the
# clone and fetch the new commit; the patch step then re-applies the series.
set(_mew_benchmark_src "${FETCHCONTENT_BASE_DIR}/googlebenchmark-src")
if(NOT FETCHCONTENT_SOURCE_DIR_GOOGLEBENCHMARK AND IS_DIRECTORY "${_mew_benchmark_src}/.git")
    set(_git "${GIT_EXECUTABLE}" -C "${_mew_benchmark_src}")
    execute_process(COMMAND ${_git} rev-parse HEAD
        OUTPUT_VARIABLE _head OUTPUT_STRIP_TRAILING_WHITESPACE ERROR_QUIET)
    if(NOT _head STREQUAL MEW_BENCHMARK_COMMIT)
        message(STATUS "Google Benchmark pin changed; resetting ${_mew_benchmark_src}")
        execute_process(COMMAND ${_git} reset --hard --quiet)
        execute_process(COMMAND ${_git} clean -fd --quiet)
        execute_process(COMMAND ${_git} cat-file -e "${MEW_BENCHMARK_COMMIT}^{commit}"
            RESULT_VARIABLE _missing ERROR_QUIET)
        if(_missing AND NOT FETCHCONTENT_FULLY_DISCONNECTED)
            # With tags: Google Benchmark versions itself by `git describe`.
            execute_process(
                COMMAND ${_git} fetch --quiet --tags origin "${MEW_BENCHMARK_COMMIT}"
                RESULT_VARIABLE _failed)
            if(_failed)
                message(WARNING
                    "Could not fetch Google Benchmark ${MEW_BENCHMARK_COMMIT}; "
                    "delete ${_mew_benchmark_src} to re-clone.")
            endif()
        endif()
    endif()
endif()

# A source tree passed in for an offline build, such as a distribution's, skips
# the patch step: check that it carries the series by undoing it in a copy.
# (`git apply --check` tests each patch against the files as they are, which
# fails when later patches build on earlier ones.) The ceiling keeps git from
# taking the copy for part of the repository the build tree is in.
if(FETCHCONTENT_SOURCE_DIR_GOOGLEBENCHMARK)
    set(_reversed ${MEW_BENCHMARK_PATCHES})
    list(REVERSE _reversed)
    set(_check_dir "${CMAKE_BINARY_DIR}/mew-patch-check")
    file(REMOVE_RECURSE "${_check_dir}")
    file(COPY "${FETCHCONTENT_SOURCE_DIR_GOOGLEBENCHMARK}/"
        DESTINATION "${_check_dir}" PATTERN ".git" EXCLUDE)
    execute_process(
        COMMAND ${CMAKE_COMMAND} -E env "GIT_CEILING_DIRECTORIES=${CMAKE_BINARY_DIR}"
            "${GIT_EXECUTABLE}" apply --reverse --ignore-whitespace ${_reversed}
        WORKING_DIRECTORY "${_check_dir}"
        RESULT_VARIABLE _unpatched
        OUTPUT_QUIET ERROR_QUIET)
    file(REMOVE_RECURSE "${_check_dir}")
    if(_unpatched)
        message(FATAL_ERROR
            "FETCHCONTENT_SOURCE_DIR_GOOGLEBENCHMARK lacks mew's patches. Apply "
            "${CMAKE_CURRENT_SOURCE_DIR}/patches/*.patch to it in order first.")
    endif()
endif()

string(JOIN "|" _mew_patches_arg ${MEW_BENCHMARK_PATCHES})
FetchContent_Declare(
    googlebenchmark
    GIT_REPOSITORY https://github.com/google/benchmark.git
    GIT_TAG ${MEW_BENCHMARK_COMMIT}
    # The patches are LF (.gitattributes); a global core.autocrlf=true would
    # check out CRLF, and no hunk would apply.
    GIT_CONFIG core.autocrlf=false core.eol=lf
    # PATCH_COMMAND runs without a shell and would split a ;-list into separate
    # arguments, hence the |-joined list.
    PATCH_COMMAND ${CMAKE_COMMAND}
        "-DGIT=${GIT_EXECUTABLE}"
        "-DSRC=<SOURCE_DIR>"
        "-DPATCHES=${_mew_patches_arg}"
        "-DPATCHES_SHA256=${_mew_patches_hash}"
        -P "${CMAKE_CURRENT_SOURCE_DIR}/cmake/apply_patches.cmake"
    # Otherwise a reconfigure re-runs the update step, which resets the tree
    # and drops the patches without re-running PATCH_COMMAND.
    UPDATE_DISCONNECTED TRUE)
FetchContent_MakeAvailable(googlebenchmark)

# The upstream commit actually built, which differs from the pin for a source
# tree passed in; the pin for one without git metadata, such as an sdist's.
set(MEW_BENCHMARK_BUILT_COMMIT "${MEW_BENCHMARK_COMMIT}")
if(IS_DIRECTORY "${googlebenchmark_SOURCE_DIR}/.git")
    execute_process(
        COMMAND "${GIT_EXECUTABLE}" -C "${googlebenchmark_SOURCE_DIR}" rev-parse HEAD
        OUTPUT_VARIABLE _head OUTPUT_STRIP_TRAILING_WHITESPACE
        RESULT_VARIABLE _failed ERROR_QUIET)
    if(NOT _failed)
        set(MEW_BENCHMARK_BUILT_COMMIT "${_head}")
    endif()
endif()
message(STATUS "Google Benchmark commit: ${MEW_BENCHMARK_BUILT_COMMIT}")

# Google Benchmark versions itself with `git describe --dirty`, which the patches
# always trigger; mark them as semver build metadata instead.
get_directory_property(MEW_BENCHMARK_VERSION
    DIRECTORY "${googlebenchmark_SOURCE_DIR}" DEFINITION VERSION)
string(REGEX REPLACE "-dirty$" "" MEW_BENCHMARK_VERSION "${MEW_BENCHMARK_VERSION}")
string(APPEND MEW_BENCHMARK_VERSION "+mew")

# --- _core extension ----------------------------------------------------------
# Let nanobind select the ABI supported by the target interpreter.
nanobind_add_module(_core STABLE_ABI FREE_THREADED NB_STATIC NB_DOMAIN mew
    src/_mew/abort.cpp
    src/_mew/managers.cpp
    src/_mew/module.cpp
    src/_mew/registry.cpp
    src/_mew/reporter.cpp
    src/_mew/state.cpp
    src/_mew/timeout.cpp)
# No -Werror: a newer compiler or nanobind must not break the build.
if(MSVC)
    target_compile_options(_core PRIVATE /W4)
else()
    target_compile_options(_core PRIVATE -Wall -Wextra)
endif()
target_link_libraries(_core PRIVATE benchmark::benchmark)
target_compile_definitions(_core PRIVATE
    MEW_BENCHMARK_COMMIT="${MEW_BENCHMARK_BUILT_COMMIT}"
    MEW_BENCHMARK_VERSION="${MEW_BENCHMARK_VERSION}")
install(TARGETS _core LIBRARY DESTINATION mew)

# --- _core.pyi ----------------------------------------------------------------
# The checked-in, formatted stub ships, so a build needs neither ruff nor write
# access to the source tree. The generated one stays in the build tree.
install(FILES src/mew/_core.pyi DESTINATION mew)

set(_mew_stub "${CMAKE_CURRENT_BINARY_DIR}/_core.pyi")
set(_mew_checked_in_stub "${CMAKE_CURRENT_SOURCE_DIR}/src/mew/_core.pyi")
nanobind_add_stub(mew_core_stub
    VERBOSE
    MODULE _core
    OUTPUT ${_mew_stub}
    PATTERN_FILE ${CMAKE_CURRENT_SOURCE_DIR}/src/_mew/stubgen.pat
    PYTHON_PATH $<TARGET_FILE_DIR:_core>
    DEPENDS _core)

# nanobind adds the target to ALL. Only maintainers need to import the
# extension and run Ruff, and both steps require a host interpreter.
set_property(TARGET mew_core_stub PROPERTY EXCLUDE_FROM_ALL TRUE)
set(_mew_ruff "${Python_EXECUTABLE}" -m ruff)
set(_mew_ruff_config "${CMAKE_CURRENT_SOURCE_DIR}/pyproject.toml")
add_custom_command(TARGET mew_core_stub POST_BUILD
    COMMAND ${_mew_ruff} check --config "${_mew_ruff_config}" --fix-only "${_mew_stub}"
    COMMAND ${_mew_ruff} format --config "${_mew_ruff_config}" --quiet "${_mew_stub}"
    COMMAND ${_mew_ruff} check --config "${_mew_ruff_config}" --quiet "${_mew_stub}"
    VERBATIM)

add_custom_target(update_mew_core_stub
    COMMAND ${CMAKE_COMMAND} -E copy_if_different ${_mew_stub} ${_mew_checked_in_stub}
    DEPENDS mew_core_stub
    VERBATIM)
add_custom_target(check_mew_core_stub
    COMMAND ${CMAKE_COMMAND} -E compare_files ${_mew_stub} ${_mew_checked_in_stub}
    DEPENDS mew_core_stub
    VERBATIM)
